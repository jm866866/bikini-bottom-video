import os
import re
import sys
import json
import shutil
import hashlib
import tempfile
import subprocess
import argparse
from concurrent.futures import ThreadPoolExecutor

# 强制 UTF-8 输出。HF_ENDPOINT 不再无条件覆盖：如需国内镜像加速，请自行在环境中
# 设置 HF_ENDPOINT（例如 https://hf-mirror.com）；未设置则使用 HuggingFace 官方默认。
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8")
_CUR_DIR = os.path.dirname(os.path.abspath(__file__))
if _CUR_DIR not in sys.path:
    sys.path.insert(0, _CUR_DIR)
try:
    from _env_loader import load_repo_env  # noqa: E402
    load_repo_env()
except Exception:
    pass
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")


def _sanitize_proxy_env():
    """
    修复本机全局 NO_PROXY 中 `[::1]` 导致的 httpx 崩溃。

    实测：系统环境变量 NO_PROXY 含方括号形式 IPv6 字面量 `[::1]` 时，
    httpx/_urlparse.py::normalize_port 会抛出 `httpx.InvalidURL: Invalid port: ':1]'`，
    连 faster-whisper 的模型加载都会失败，进而**静默降级为按字数均分**——
    表面看产线照常跑通，实际时间码全是估算值，声画对不齐。

    这里只改本进程的环境变量（不写注册表、不影响其他程序），
    把 NO_PROXY / no_proxy 重写为不含方括号的等价集合，并保留原有其余条目。

    2026-11-10 补：Antigravity 会往 NO_PROXY 注入带 CIDR 掩码的 `::1/128`，
    httpx 同样按 `host:port` 解析而抛 `InvalidURL: Invalid port: ':1'`。
    故先去 CIDR 掩码（`::1/128` -> `::1`），再剥外层方括号。
    """
    raw = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
    entries = []
    for item in raw.split(","):
        token = item.strip()
        if not token:
            continue
        # 去掉 IPv6 / 主机名的 CIDR 掩码：`::1/128` -> `::1`
        if ":" in token and "/" in token:
            token = token.split("/", 1)[0]
        # 去掉 IPv6 字面量外侧的方括号：`[::1]` -> `::1`
        if token.startswith("[") and token.endswith("]"):
            token = token[1:-1]
        if not token:
            continue
        entries.append(token)
    for required in ("localhost", "127.0.0.1", "::1"):
        if required not in entries:
            entries.append(required)
    normalized = ",".join(entries)
    os.environ["NO_PROXY"] = normalized
    os.environ["no_proxy"] = normalized


_sanitize_proxy_env()

def get_audio_duration_ffprobe(audio_path: str):
    """ffprobe 读取音频总时长；失败返回 None（2026-10-31：不再返回 0.0 哨兵）。

    旧行为：ffprobe 缺失/文件损坏时静默返回 0.0，下游以 0 时长继续跑，
    最终以 ffmpeg CalledProcessError 的形式延迟爆出且 stderr 被吞，根因难定位。
    现返回 None，由 align_and_slice 在入口处 Fail-Fast。
    """
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        audio_path
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        value = float(res.stdout.strip())
    except ValueError:
        detail = (res.stderr or "").strip().splitlines()
        sys.stderr.write(
            "⚠️ ffprobe 无法读取音频时长 (%s): %s\n"
            % (audio_path, detail[-1][:200] if detail else f"退出码 {res.returncode}")
        )
        return None
    return value

DEFAULT_WHISPER_MODEL = "small"
WHISPER_MODEL_CHOICES = ("tiny", "base", "small", "medium")
DEFAULT_BEAM_SIZE = 1
DEFAULT_VAD_FILTER = True
DEFAULT_ALIGN_CACHE_DIR = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "output", "_cache", "align_cache")
)
MAX_ALIGN_CACHE_ENTRIES = 20
DEFAULT_INITIAL_PROMPT = (
    "以下是关于Web3、区块链、比特币BTC、以太坊ETH、代币Token、OpenAI、"
    "MiCA法规、SEC监管、马斯克与前沿科技商业的中文口播逐字稿，请使用规范简体中文输出："
)

_WHISPER_MODEL_CACHE = {}


def _default_cpu_threads(device: str) -> int:
    """CPU int8 推理绑定物理核上限（实测 4 核机器 cpu_threads=4 显著快于 0 默认全抢核）。"""
    if device != "cpu":
        return 0
    return min(4, os.cpu_count() or 4)


def get_whisper_model(
    model_size: str = DEFAULT_WHISPER_MODEL,
    device: str = "cpu",
    compute_type: str = "int8",
    cpu_threads: "int | None" = None,
    local_files_only: "bool | None" = None,
):
    """进程内复用 WhisperModel 单例，并默认优先离线命中本地模型缓存。

    实测（2026-11-16）：
      1. 未传 local_files_only=True 时，每次进程冷加载都要探查 HF Hub 耗时 7~18s；
         优先 local_files_only=True（仅本地未命中时才联网）可把加载压到 0.7~1.6s。
      2. 同一进程内的预检与 align_and_slice 共享缓存键，避免二次加载。
    """
    resolved_size = model_size or DEFAULT_WHISPER_MODEL
    resolved_threads = _default_cpu_threads(device) if cpu_threads is None else int(cpu_threads)
    key = (resolved_size, device, compute_type, resolved_threads)
    model = _WHISPER_MODEL_CACHE.get(key)
    if model is None:
        from faster_whisper import WhisperModel
        if local_files_only is not None:
            model = WhisperModel(
                resolved_size,
                device=device,
                compute_type=compute_type,
                cpu_threads=resolved_threads,
                local_files_only=local_files_only,
            )
        else:
            try:
                model = WhisperModel(
                    resolved_size,
                    device=device,
                    compute_type=compute_type,
                    cpu_threads=resolved_threads,
                    local_files_only=True,
                )
            except Exception as local_exc:
                # CUDA 缺 cublas DLL 这类环境故障直接抛出，不必伪装成需要联网下载模型
                if device == "cuda" and "cublas" in str(local_exc).lower():
                    raise
                model = WhisperModel(
                    resolved_size,
                    device=device,
                    compute_type=compute_type,
                    cpu_threads=resolved_threads,
                    local_files_only=False,
                )
        _WHISPER_MODEL_CACHE[key] = model
    return model


def slice_audio_ffmpeg(src_audio: str, start_sec: float, duration_sec: float, out_path: str):
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    # 尾部 30ms 微淡出消除切片硬切爆音；loudnorm 把每段拉到 -14 LUFS / -1.5 dBTP，
    # 避免逐句拼接后音量忽大忽小（渲染层不再逐段兜底增益）。
    fade = 0.03
    fade_start = max(0.0, float(duration_sec) - fade)
    audio_filter = (
        f"afade=t=out:st={fade_start:.3f}:d={fade:.2f},"
        "loudnorm=I=-14:TP=-1.5:LRA=11"
    )
    base_cmd = [
        "ffmpeg", "-y",
        "-ss", str(max(0, start_sec)),
        "-t", str(duration_sec),
        "-i", src_audio,
        "-c:a", "libmp3lame",
        "-q:a", "2",
    ]
    res = subprocess.run(base_cmd + ["-af", audio_filter, out_path],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if res.returncode != 0:
        # 极短音频上 loudnorm 会因样本不足报错，此时自动退回无滤镜直切
        res = subprocess.run(base_cmd + [out_path],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if res.returncode != 0:
        # 2026-10-31：此前 check=True 抛 CalledProcessError 但 stderr 被管道吞掉，
        # 排障只能靠猜。现把 ffmpeg 原始报错尾部带进异常消息。
        err_tail = (res.stderr or "").strip().splitlines()
        raise RuntimeError(
            f"ffmpeg 切片失败 ({os.path.basename(out_path)}, ss={start_sec:.2f}s t={duration_sec:.2f}s): "
            + (err_tail[-1][:300] if err_tail else f"退出码 {res.returncode}")
        )

def _calc_rel_audio_path(file_path: str) -> str:
    norm = os.path.abspath(file_path).replace("\\", "/")
    if "/public/" in norm:
        return norm.split("/public/", 1)[1]
    return f"output/current/audio/{os.path.basename(file_path)}"


# 中文/英文常见断句标点（与视频字幕切分口径保持一致）
_CLAUSE_SPLIT_RE = r"[，,。！？；…：:、\n]+"


def _visible_char_count(text: str) -> int:
    """统计「会被念出来」的字数：去掉标点与空白，中英文数字都算。

    2026-10-31 修：旧写法 `_CLAUSE_SPLIT_RE + r"\\s"` 拼出的是
    「标点后紧跟一个空白」的二连模式——中文标点后没有空格时标点根本删不掉，
    「你好，世界」被数成 5 字（逗号混入），与子句原子权重（split 后无标点）
    口径错位，造成 Whisper 分支按字归并的系统性漂移。
    现改为单个字符类同时吞掉标点与空白。
    """
    return len(re.sub(r"[，,。！？；…：:、\s]+", "", text or ""))


def _expand_segments_to_atoms(segments_info: list) -> list:
    """
    把 Whisper 的「整段」时间戳细化为「子句原子」时间戳。

    背景（实测）：faster-whisper base 模型对本项目 14 句文案只返回 11 个片段，
    其中多个片段内部含 2~3 个完整句子（见 2026-10-21 实测日志）。
    旧逻辑要求 `片段数 >= 文案行数` 才按 Whisper 切片，于是必然降级为「按字数均分」，
    声画对齐全靠估算。这里改为：先把每个片段按标点拆成子句，
    再按子句字数把该片段的物理时长按比例分摊到各子句，
    从而得到覆盖全文、且仍以真实语音边界为锚点的原子时间轴。
    """
    atoms = []
    for seg in segments_info:
        seg_start = float(seg.start)
        seg_end = float(seg.end)
        text = (seg.text or "").strip()
        clauses = [c.strip() for c in re.split(_CLAUSE_SPLIT_RE, text) if c.strip()]
        if not clauses:
            continue
        weights = [_visible_char_count(c) for c in clauses]
        total_weight = sum(weights)
        if total_weight <= 0:
            continue
        span = max(0.01, seg_end - seg_start)
        cursor = seg_start
        for clause, weight in zip(clauses, weights):
            share = span * (weight / total_weight)
            atoms.append({
                "start": round(cursor, 3),
                "end": round(min(seg_end, cursor + share), 3),
                "chars": weight,
            })
            cursor += share
    return atoms


def _assign_lines_by_atoms(lines: list, atoms: list, total_audio_duration: float) -> list:
    """
    把「子句原子」按字数贪心归并成文案行，返回每行的 (start, end)。

    归并规则与旧逻辑保持同一契约：累计字数达到该行字数的 80% 即收口，
    保证一行台词对应一段连续语音；行数多于原子数时，剩余行等分尾段。
    """
    plan = []
    atom_idx = 0
    cursor = 0.0
    for i, line in enumerate(lines):
        need = max(1, _visible_char_count(line))
        if atom_idx >= len(atoms):
            # 原子用尽：从当前游标开始，把剩余时长均分给剩余行
            remaining_lines = max(1, len(lines) - i)
            remaining_time = max(1.2, total_audio_duration - cursor)
            plan.append((cursor, cursor + remaining_time / remaining_lines))
            cursor = cursor + remaining_time / remaining_lines
            continue

        start_t = atoms[atom_idx]["start"]
        accum = 0
        end_t = atoms[atom_idx]["end"]
        while atom_idx < len(atoms):
            accum += atoms[atom_idx]["chars"]
            end_t = atoms[atom_idx]["end"]
            atom_idx += 1
            if accum >= need * 0.8:
                break
        if i == len(lines) - 1:
            end_t = max(end_t, total_audio_duration)
        cursor = end_t
        plan.append((start_t, end_t))
    return plan

def _file_sha256(file_path: str) -> str:
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _build_align_cache_key(
    audio_path: str,
    lines: list,
    model_size: str,
    initial_prompt: str,
    beam_size: int,
    vad_filter: bool,
) -> str:
    payload = {
        "schema": 1,
        "audio_sha256": _file_sha256(audio_path),
        "lines": lines,
        "model_size": model_size,
        "initial_prompt": initial_prompt,
        "beam_size": beam_size,
        "vad_filter": vad_filter,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _try_restore_align_cache(cache_entry_dir: str, output_audio_dir: str, expected_lines: int):
    meta_path = os.path.join(cache_entry_dir, "meta.json")
    if not os.path.isfile(meta_path):
        return None
    try:
        with open(meta_path, "r", encoding="utf-8") as f:
            meta = json.load(f)
        cached_scenes = meta.get("scenes") or []
        if len(cached_scenes) != expected_lines or expected_lines == 0:
            return None
        for sc in cached_scenes:
            src_mp3 = os.path.join(cache_entry_dir, sc.get("file", ""))
            if not os.path.isfile(src_mp3) or os.path.getsize(src_mp3) <= 0:
                return None

        scenes_out = []
        for sc in cached_scenes:
            fname = sc["file"]
            dst = os.path.join(output_audio_dir, fname)
            shutil.copy2(os.path.join(cache_entry_dir, fname), dst)
            scenes_out.append({
                "index": sc["index"],
                "id": sc["id"],
                "narration": sc["narration"],
                "startSec": sc["startSec"],
                "durationSec": sc["durationSec"],
                "audioPath": _calc_rel_audio_path(dst),
                "timingSource": sc.get("timingSource", "whisper"),
            })
        # 刷新 mtime 供 LRU 清理识别最近命中
        os.utime(cache_entry_dir, None)
        return scenes_out
    except Exception:
        return None


def _save_align_cache(cache_dir: str, digest: str, scenes_out: list, output_audio_dir: str):
    target_dir = os.path.join(cache_dir, digest)
    if os.path.exists(target_dir):
        return
    os.makedirs(cache_dir, exist_ok=True)
    stage_dir = tempfile.mkdtemp(prefix=f".align-{digest[:8]}-", dir=cache_dir)
    try:
        meta_scenes = []
        for sc in scenes_out:
            fname = f"scene_{sc['index']:03d}.mp3"
            src_mp3 = os.path.join(output_audio_dir, fname)
            if not os.path.isfile(src_mp3):
                raise FileNotFoundError(src_mp3)
            shutil.copy2(src_mp3, os.path.join(stage_dir, fname))
            meta_scenes.append({
                "index": sc["index"],
                "id": sc["id"],
                "narration": sc["narration"],
                "startSec": sc["startSec"],
                "durationSec": sc["durationSec"],
                "file": fname,
                "timingSource": sc.get("timingSource", "whisper"),
            })
        with open(os.path.join(stage_dir, "meta.json"), "w", encoding="utf-8") as f:
            json.dump({"scenes": meta_scenes}, f, ensure_ascii=False, indent=2)
        os.replace(stage_dir, target_dir)
    except Exception:
        shutil.rmtree(stage_dir, ignore_errors=True)
        return

    # 仅保留最近 MAX_ALIGN_CACHE_ENTRIES 组缓存，避免线性堆积
    try:
        entries = [
            os.path.join(cache_dir, name)
            for name in os.listdir(cache_dir)
            if not name.startswith(".") and os.path.isdir(os.path.join(cache_dir, name))
        ]
        if len(entries) > MAX_ALIGN_CACHE_ENTRIES:
            entries.sort(key=lambda p: os.path.getmtime(p), reverse=True)
            for stale in entries[MAX_ALIGN_CACHE_ENTRIES:]:
                shutil.rmtree(stale, ignore_errors=True)
    except OSError:  # [silent-ok] 缓存淘汰为尽力而为，不影响本次音频对齐主结果
        pass


def _parse_srt_atoms(srt_path: str) -> list:
    """解析句级 .srt 字幕文件为与 Whisper 同结构的原子时间轴列表。"""
    ts_re = re.compile(
        r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})"
    )

    def _to_sec(h: str, m: str, s: str, ms: str) -> float:
        return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0

    with open(srt_path, "r", encoding="utf-8-sig", errors="replace") as f:
        raw = f.read().strip()

    atoms = []
    for block in re.split(r"\r?\n\s*\r?\n", raw):
        block_lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        match = None
        text_idx = 0
        for idx, ln in enumerate(block_lines):
            m = ts_re.search(ln)
            if m:
                match = m
                text_idx = idx + 1
                break
        if not match or text_idx >= len(block_lines):
            continue
        start_s = _to_sec(*match.groups()[:4])
        end_s = _to_sec(*match.groups()[4:])
        text = "".join(block_lines[text_idx:]).strip()
        chars = _visible_char_count(text)
        if chars <= 0:
            continue
        atoms.append({
            "start": round(start_s, 3),
            "end": round(max(start_s + 0.05, end_s), 3),
            "chars": chars,
        })
    return atoms


def align_and_slice(
    audio_path: str,
    text_path_or_str: str,
    output_audio_dir: str,
    model_size: str = DEFAULT_WHISPER_MODEL,
    initial_prompt: str = DEFAULT_INITIAL_PROMPT,
    beam_size: int = DEFAULT_BEAM_SIZE,
    vad_filter: bool = DEFAULT_VAD_FILTER,
    use_cache: bool = True,
    cache_dir: str = DEFAULT_ALIGN_CACHE_DIR,
    srt_path: "str | None" = None,
    srt_timing_source: str = "qwen3-colab-srt",
):
    """
    通过 faster-whisper 识别整段音频并结合输入文本进行黄金切片
    """
    if os.path.exists(output_audio_dir):
        shutil.rmtree(output_audio_dir, ignore_errors=True)
    os.makedirs(output_audio_dir, exist_ok=True)
    
    # 1. 获取输入文案行
    if os.path.exists(text_path_or_str):
        with open(text_path_or_str, "r", encoding="utf-8-sig") as f:
            lines = [l.strip() for l in f.readlines() if l.strip() and not l.strip().startswith("#")]
    else:
        lines = [l.strip() for l in text_path_or_str.split("\n") if l.strip() and not l.strip().startswith("#")]

    total_audio_duration = get_audio_duration_ffprobe(audio_path)
    if total_audio_duration is None or total_audio_duration <= 0:
        # 2026-10-31 Fail-Fast：ffprobe 测不到时长（命令缺失/文件损坏/0 字节）
        # 时旧实现以 0.0 继续跑，最终在切片环节以难懂的 ffmpeg 报错延迟爆炸。
        raise RuntimeError(
            f"无法读取音频时长（ffprobe 失败或音频无效），已中止切片: {audio_path}。"
            "请确认 ffmpeg/ffprobe 在 PATH 中且音频文件可解码。"
        )
    print(f"🎵 输入音频总时长: {total_audio_duration:.2f}s | 预期文案分句: {len(lines)} 句")

    resolved_model = model_size or DEFAULT_WHISPER_MODEL
    srt_atoms = _parse_srt_atoms(srt_path) if (srt_path and os.path.isfile(srt_path)) else []
    if srt_atoms:
        atoms = srt_atoms
        whisper_error = None
        timing_source_override = srt_timing_source or "qwen3-colab-srt"
        print(f"⏱️ 已挂载精确句级字幕时间轴 ({os.path.basename(srt_path)}): {len(atoms)} 条，跳过 Whisper 识别")
        use_whisper_branch = True
        timing_source = timing_source_override
    else:
        cache_digest = None
        if use_cache and lines:
            cache_digest = _build_align_cache_key(
                audio_path, lines, resolved_model, initial_prompt, beam_size, vad_filter
            )
            cached = _try_restore_align_cache(os.path.join(cache_dir, cache_digest), output_audio_dir, len(lines))
            if cached is not None:
                print(f"⚡ 命中音频对齐缓存 ({cache_digest[:10]}): 直接复用 {len(cached)} 个规范化切片")
                return cached

        # 2. 尝试使用 faster-whisper 提取时间戳
        segments_info = []
        atoms = []
        whisper_error = None
        try:
            print(f"🧠 正在使用 Faster-Whisper ({resolved_model}, vad={vad_filter}, beam={beam_size}) 进行文本时间戳对齐...")
            model = get_whisper_model(resolved_model, device="cpu", compute_type="int8")

            def _transcribe_atoms(b_size: int, use_vad: bool):
                segs, _info = model.transcribe(
                    audio_path,
                    beam_size=b_size,
                    language="zh",
                    vad_filter=use_vad,
                    initial_prompt=initial_prompt,
                )
                seg_list = list(segs)
                return seg_list, (_expand_segments_to_atoms(seg_list) if seg_list else [])

            try:
                segments_info, atoms = _transcribe_atoms(beam_size, vad_filter)
            except Exception:
                if beam_size != 5 or vad_filter:
                    segments_info, atoms = _transcribe_atoms(5, False)
                else:
                    raise

            # 退化防线：若当前参数吐出原子过少（如标点丢失导致 atoms=2），回退 beam=5/vad=False 复核取优
            min_expected_atoms = max(2, len(lines) // 2)
            if len(atoms) < min_expected_atoms and (beam_size != 5 or vad_filter):
                fb_segs, fb_atoms = _transcribe_atoms(5, False)
                if len(fb_atoms) > len(atoms):
                    segments_info, atoms = fb_segs, fb_atoms
            print(f"✅ Whisper 识别完成，共获取 {len(segments_info)} 个语音片段（{len(atoms)} 个子句原子）")
        except Exception as e:
            whisper_error = e
            print(f"⚠️ Faster-Whisper 转录跳过或降级 ({e})，采用字数权重均匀对齐算法")

        # 2.5 降级必须显式可见：把降级事实写进每个场景的 timingSource。
        #     注意：Whisper 有结果、但没有任何可用子句原子时才会退回字数权重分支，
        #     因此 timingSource 必须按**实际走的分支**判定，不能只看 segments_info 是否为空。
        # 3. 时间轴编排：优先使用 Whisper 真实语音边界（细化为子句原子后按字归并），
        #    只有 Whisper 完全不可用时才退回「按字数均分」。
        use_whisper_branch = bool(atoms) and len(lines) > 0
        timing_source = "whisper" if use_whisper_branch else "char-weight-fallback"
        if timing_source != "whisper":
            detail = f"；Whisper 异常: {whisper_error}" if whisper_error else ""
            print(f"⚠️ 【时序降级告警】本次切片未使用语音识别时间戳，声画对齐精度会下降"
                  f"（可用原子数 {len(atoms)} / 文案行数 {len(lines)}）{detail}；"
                  "若需严格对齐，请修复 faster-whisper 环境后重跑。")

    scenes_out = []
    slice_tasks = []   # [(out_file, start_t, dur)]

    if use_whisper_branch:
        plan = _assign_lines_by_atoms(lines, atoms, total_audio_duration)
        prev_end = 0.0
        for i, (line, (start_t, end_t)) in enumerate(zip(lines, plan)):
            num = f"{i+1:03d}"
            out_file = os.path.join(output_audio_dir, f"scene_{num}.mp3")

            # 相邻行不允许回退：起点不得早于上一行终点，避免音画重叠加字
            start_t = max(start_t, prev_end)
            end_t = max(end_t, start_t + 0.3)
            if i == len(lines) - 1:
                end_t = max(end_t, total_audio_duration)

            dur = max(1.2, end_t - start_t + 0.15)
            # 最后一行的切片不得越过音频末尾
            if start_t + dur > total_audio_duration:
                dur = max(1.2, total_audio_duration - start_t)
            slice_tasks.append((out_file, start_t, dur))
            prev_end = start_t + dur

            scenes_out.append({
                "index": i + 1,
                "id": f"scene_{i+1:02d}",
                "narration": line,
                "startSec": round(start_t, 2),
                "durationSec": round(dur, 2),
                "audioPath": _calc_rel_audio_path(out_file),
                "timingSource": timing_source,
            })
    else:
        total_chars = sum(len(l) for l in lines)
        # 归一化时长分配，防止 max() 膨胀导致累积时间超出音频总长
        raw_durs = [max(1.2, total_audio_duration * (len(l) / max(1, total_chars))) for l in lines]
        scale = total_audio_duration / max(0.1, sum(raw_durs))
        adjusted_durs = [d * scale for d in raw_durs]
        
        cur_t = 0.0
        for i, (line, target_dur) in enumerate(zip(lines, adjusted_durs)):
            num = f"{i+1:03d}"
            out_file = os.path.join(output_audio_dir, f"scene_{num}.mp3")
            
            remaining_audio = max(0.5, total_audio_duration - cur_t)
            if i == len(lines) - 1:
                dur = remaining_audio
            else:
                dur = min(target_dur, remaining_audio)
            
            slice_tasks.append((out_file, cur_t, dur))
            scenes_out.append({
                "index": i + 1,
                "id": f"scene_{i+1:02d}",
                "narration": line,
                "startSec": round(cur_t, 2),
                "durationSec": round(dur, 2),
                "audioPath": _calc_rel_audio_path(out_file),
                "timingSource": timing_source,
            })
            cur_t += dur

    # 2026-11-10：切片改为并行。每段 ffmpeg 都是一次独立进程启动（约 0.1~0.3s），
    # 14 句串行光进程启动就吃掉数秒。任务列表已按行序生成，并行只影响执行顺序，
    # 输出文件名 scene_NNN.mp3 由序号决定，因此产物顺序严格不变。
    if slice_tasks:
        max_workers = min(8, os.cpu_count() or 4)
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = [
                pool.submit(slice_audio_ffmpeg, audio_path, start_t, dur, out_file)
                for out_file, start_t, dur in slice_tasks
            ]
            for future in futures:
                future.result()   # 任一失败即向上抛，与串行行为一致

    if not srt_atoms and use_cache and cache_digest and timing_source == "whisper" and scenes_out:
        _save_align_cache(cache_dir, cache_digest, scenes_out, output_audio_dir)

    print(f"🎉 成功切分 {len(scenes_out)} 个场景音频切片！(时序来源: {timing_source})")
    return scenes_out

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="音频智能文本对齐切片器")
    parser.add_argument("--audio", required=True, help="输入的整段配音音频文件")
    parser.add_argument("--text", required=True, help="纯口播文本文档或字符串")
    parser.add_argument("--out-dir", default="output/_audio_slices", help="切片输出目录")
    parser.add_argument("--timeline-out", default=None, help="可选：将标准 timeline.json 落盘供 HyperFrames 消费")
    parser.add_argument(
        "--whisper-model",
        default=DEFAULT_WHISPER_MODEL,
        choices=WHISPER_MODEL_CHOICES,
        help=f"faster-whisper 模型规格（默认 {DEFAULT_WHISPER_MODEL}）",
    )
    parser.add_argument("--srt", default=None, help="可选：传入精确句级 .srt（如 Colab Qwen3-TTS 输出），跳过 Whisper 直切")
    parser.add_argument("--timing-source", default="qwen3-colab-srt", help="使用 --srt 时写入 timeline.json 的 timingSource 标识")
    parser.add_argument("--no-cache", action="store_true", help="忽略并跳过对齐结果磁盘缓存")
    args = parser.parse_args()

    res = align_and_slice(
        args.audio,
        args.text,
        args.out_dir,
        model_size=args.whisper_model,
        use_cache=not args.no_cache,
        srt_path=args.srt,
        srt_timing_source=args.timing_source,
    )
    if args.timeline_out:
        os.makedirs(os.path.dirname(os.path.abspath(args.timeline_out)), exist_ok=True)
        with open(args.timeline_out, "w", encoding="utf-8", newline="\n") as tf:
            json.dump(res, tf, ensure_ascii=False, indent=2)
            tf.write("\n")
    print(json.dumps(res, ensure_ascii=False, indent=2))

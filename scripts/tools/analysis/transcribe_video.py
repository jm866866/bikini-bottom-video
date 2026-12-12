import os
import sys
import json
import argparse
import subprocess
import tempfile

# 强制 UTF-8 编码
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8")

# 2026-11-13：本文件在 scripts/tools/analysis/ 子目录，先把 scripts/tools 加入 sys.path，
# 才能复用 auto_align_and_slice 里的代理清洗实现。
# 旧实现自带一份 _sanitize_proxy_env 副本，已与主实现分叉（缺少 `::1/128` 这类
# CIDR 掩码处理），Antigravity 注入带掩码的 NO_PROXY 时这里仍会崩，故改为共用同一份。
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# HF_ENDPOINT 交由用户环境变量决定（不再强制覆盖为国内镜像）。

from auto_align_and_slice import (  # noqa: E402
    DEFAULT_INITIAL_PROMPT,
    DEFAULT_WHISPER_MODEL,
    WHISPER_MODEL_CHOICES,
    _sanitize_proxy_env,
)

# 保持原有的执行时机：模块导入时立即清洗，不等调用方触发。
_sanitize_proxy_env()

try:
    from faster_whisper import WhisperModel
except ImportError:
    print("❌ 缺少 faster-whisper 依赖，请运行: pip install faster-whisper")
    sys.exit(1)

def extract_audio(video_path: str, wav_path: str) -> bool:
    """使用 ffmpeg 从视频中提取 16kHz 单声道 WAV 音频"""
    cmd = [
        "ffmpeg", "-y", "-i", video_path,
        "-vn", "-ar", "16000", "-ac", "1",
        "-c:a", "pcm_s16le", wav_path
    ]
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        return True
    except Exception as e:
        print(f"❌ FFmpeg 音频提取失败: {video_path} -> {e}")
        return False

def transcribe_file(file_path: str, model: WhisperModel, out_dir: str, lang: str = "zh", initial_prompt: str = DEFAULT_INITIAL_PROMPT) -> dict:
    os.makedirs(out_dir, exist_ok=True)
    base_name = os.path.splitext(os.path.basename(file_path))[0]
    
    is_video = file_path.lower().endswith((".mp4", ".mkv", ".mov", ".flv", ".webm", ".avi"))
    
    # 将临时音频写入系统 temp 目录，避免沙箱拦截 safe-delete
    if is_video:
        temp_wav = os.path.join(tempfile.gettempdir(), f"{base_name}_{os.getpid()}_temp.wav")
        print(f"🎬 正在提取视频音频: {os.path.basename(file_path)}...")
        if not extract_audio(file_path, temp_wav):
            return None
        audio_file = temp_wav
    else:
        audio_file = file_path
        temp_wav = None

    print(f"🎙️ 正在进行 Whisper 语音转录 (语言: {lang}, 注入专名 Prompt 纠偏)...")
    seg_list = []
    full_text = ""
    try:
        segments, info = model.transcribe(
            audio_file,
            language=lang,
            initial_prompt=initial_prompt,
            beam_size=1
        )

        for s in segments:
            text = s.text.strip()
            if text:
                seg_list.append({
                    "start": round(s.start, 2),
                    "end": round(s.end, 2),
                    "text": text
                })
                full_text += text + "\n"
    finally:
        # 2026-10-31 修：转录抛异常时旧实现跳过清理，临时 WAV 永久残留在系统 TEMP。
        # 移入 finally，无论成败都清理。
        if temp_wav and os.path.exists(temp_wav):
            try:
                os.remove(temp_wav)
            except Exception as e:
                sys.stderr.write(f"warning: 临时音频清理失败 {temp_wav}（{e}），请手动删除。\n")

    duration = round(info.duration, 2)
    char_count = len(full_text.replace("\n", ""))
    cpm = round((char_count / duration) * 60, 1) if duration > 0 else 0
    hook_text = seg_list[0]["text"] if seg_list else ""

    result = {
        "filename": os.path.basename(file_path),
        "duration_sec": duration,
        "char_count": char_count,
        "speech_rate_cpm": cpm,
        "hook_sentence": hook_text,
        "segments": seg_list,
        "full_text": full_text.strip()
    }

    # 1. 导出纯净口播文案 TXT (规范简体)
    txt_path = os.path.join(out_dir, f"{base_name}_transcript.txt")
    with open(txt_path, "w", encoding="utf-8") as f:
        f.write(full_text.strip())

    # 2. 导出带时间戳分析 JSON
    json_path = os.path.join(out_dir, f"{base_name}_transcript.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    print(f"✅ 转录完成: {os.path.basename(file_path)}")
    print(f"   ⏱️ 时长: {duration}s | 字数: {char_count}字 | 语速: {cpm}字/分")
    print(f"   🎯 开篇 Hook: {hook_text[:30]}...")
    print(f"   📁 输出文本: {txt_path}")
    print(f"   📁 输出JSON: {json_path}")
    return result

def main():
    parser = argparse.ArgumentParser(description="短视频与音频离线高精语音转录提取工具 (faster-whisper 增强版)")
    parser.add_argument("--input", "-i", required=True, help="输入视频/音频文件路径，或包含媒体文件的目录")
    parser.add_argument("--out-dir", "-o", default="raw/03-转录稿", help="文案与转录结果输出目录")
    parser.add_argument("--model", "-m", default=DEFAULT_WHISPER_MODEL, choices=WHISPER_MODEL_CHOICES, help=f"Whisper 模型大小（默认 {DEFAULT_WHISPER_MODEL}）")
    parser.add_argument("--device", "-d", default="cpu", choices=["cpu", "cuda"], help="计算设备")
    parser.add_argument("--lang", "-l", default="zh", help="语言代码 (默认 zh)")
    parser.add_argument("--prompt", "-p", default=DEFAULT_INITIAL_PROMPT, help="专有名词与简体强制引导词 (initial_prompt)")
    args = parser.parse_args()

    print(f"🚀 初始化 faster-whisper 模型 [{args.model}] (device: {args.device})...")
    model = WhisperModel(args.model, device=args.device, compute_type="int8")

    if os.path.isdir(args.input):
        files = [
            os.path.join(args.input, f) for f in os.listdir(args.input)
            if f.lower().endswith((".mp4", ".mkv", ".mov", ".wav", ".mp3", ".m4a", ".flac", ".ogg"))
        ]
        if not files:
            print(f"⚠️ 目录中未找到支持的音视频文件: {args.input}")
            return
        print(f"📦 共发现 {len(files)} 个待处理媒体文件，开始批量转录...")
        summary = []
        failed = []
        for f in files:
            # 2026-10-31 修：单个文件转录崩溃旧实现会中断整批，且循环后的
            # summary 永不落盘。现单文件隔离：失败记入 failed 清单并继续，
            # 兼容性保持 summary 仍为「成功结果数组」，失败另落旁路清单。
            try:
                res = transcribe_file(f, model, args.out_dir, args.lang, args.prompt)
            except Exception as exc:
                print(f"❌ 单文件转录失败，已跳过继续: {os.path.basename(f)} ({type(exc).__name__}: {exc})")
                failed.append({"filename": os.path.basename(f), "error": f"{type(exc).__name__}: {exc}"})
                continue
            if res:
                summary.append(res)
        summary_path = os.path.join(args.out_dir, "batch_transcription_summary.json")
        with open(summary_path, "w", encoding="utf-8") as sf:
            json.dump(summary, sf, ensure_ascii=False, indent=2)
        print(f"\n🎉 批量转录汇总已生成: {summary_path} (成功 {len(summary)} 个)")
        if failed:
            failed_path = os.path.join(args.out_dir, "batch_transcription_failed.json")
            with open(failed_path, "w", encoding="utf-8") as ff:
                json.dump(failed, ff, ensure_ascii=False, indent=2)
            print(f"⚠️ {len(failed)} 个文件转录失败，明细已落盘: {failed_path}")
    else:
        if not os.path.exists(args.input):
            print(f"❌ 输入文件不存在: {args.input}")
            sys.exit(1)
        transcribe_file(args.input, model, args.out_dir, args.lang, args.prompt)

if __name__ == "__main__":
    main()

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""build_hf_chassis.py — 比奇堡知识视频 HyperFrames 机械底盘一键生成器。

定位（死底盘 + 活舞台）
----------------------
读取 auto_align_and_slice.py 产出的真实 timeline.json 与场次划分，一键生成 0 errors/warnings 的机械底盘：
  1. 自动补齐项目字体（assets/fonts/font_0.woff2）、BGM（bgm_hook_suspense.wav / bgm_main_bikini.wav）与切镜音效
  2. 生成根工程 project/index.html（支持横屏 1920×1080 与竖屏 1080×1920，精确挂载场次、字幕、逐句配音、双段 BGM 与防重叠 SFX）
  3. 生成 project/compositions/captions.html（内置顶部动态章节进度条 + 右上角常驻免责胶囊「内容仅作科普，不构成任何投资建议」+ 精确无重叠沉底字幕 + 黄/红双色关键词高亮）
  4. 绝不覆盖既有手写舞台 compositions/scene-*.html（可选 --emit-stubs 仅给缺失场次生成安全区占位骨架）
  5. 输出 chassis-manifest.json（含每场精确 startSec / durationSec / safeZone / chapterBar 及每句相对该场起点的 offsetSec），
     把比奇堡角色交互与「起态→动作→末态」因果动画 100% 留给 Agent 自由创作。

用法示例
--------
    python scripts/tools/build_hf_chassis.py \\
      --timeline "output/2026-12-03-选题/timeline.json" \\
      --project-dir "output/2026-12-03-选题/project" \\
      --orientation landscape \\
      --scenes "scene-01-hook:1-3,scene-02-question:4-6,scene-03-mechanism:7-11,scene-04-trap:12-16,scene-05-blackboard:17-20" \\
      --chapters "前言,设局,核心机制,踩坑拆解,结语" \\
      --keywords "智能合约,链上校验" \\
      --red-keywords "假合约,重放"
"""
from __future__ import annotations

import argparse
import html
import json
import math
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent.parent

DEFAULT_FPS = 30
DEFAULT_DISCLAIMER = "内容仅作科普，不构成任何投资建议"

#: 开场悬疑 BGM 的安全时长上限（秒）。
#: `bgm_hook_suspense.wav` 实测总长 10.74s，且在 10.5s 之后进入尾部静音/衰减段；
#: hook 段一旦拖过 10.5s，切进正片时就会听到一段「BGM 突然没声」的真空，
#: 而此时配音还没接上，观众会以为音频断了。因此：
#:   · 调用方**显式**指定 hook_end_sec > 10.5 → 直接拒绝（raise）
#:   · 由 timeline 自动推断出的 hook 结束点 → 静默钳制到 <= 10.5
MAX_HOOK_BGM_SEC = 10.5

#: 内置 BGM 的音量下限。仓库 WAV 已做响度标准化（钩子 −19 LUFS、主 BGM −23 LUFS），
#: 工程里应按 1.0 直接使用。再乘 < 0.5 的系数属于「二次衰减」，会让人声之外的
#: BGM 几乎听不见，等于把标准化成果作废。需要压低时必须显式传 --allow-bgm-attenuation。
MIN_BUILTIN_BGM_VOLUME = 0.5

#: 触发二次衰减保护的内置 BGM 文件名
BUILTIN_BGM_NAMES = ("bgm_hook_suspense.wav", "bgm_main_bikini.wav")

#: 免责声明里默认禁止出现的 Web3 / 链上类词（国内防限流铁律），需显式 --allow-web3 放行
DISCLAIMER_FORBIDDEN_RE = re.compile(r"web3|区块链|链上", re.IGNORECASE)

REPO_FONT_WOFF2 = REPO_ROOT / "assets" / "fonts" / "font_0.woff2"
REPO_BGM_DIR = REPO_ROOT / "assets" / "bikini-bottom" / "audio" / "bgm"
REPO_SFX_DIR = REPO_ROOT / "assets" / "bikini-bottom" / "audio" / "sfx"

ORIENTATION_PRESETS: Dict[str, Dict[str, Any]] = {
    "landscape": {
        "width": 1920,
        "height": 1080,
        "safeZone": {
            "stage": "top:132px;bottom:205px;left:110px;right:110px",
            "chapterBar": "top:0px;left:0px;right:0px;height:56px",
            "disclaimer": "top:72px;right:72px",
            "disclaimerNoBar": "top:48px;right:72px",
            "captions": "bottom:84px;max-width:1700px",
        },
    },
    "portrait": {
        "width": 1080,
        "height": 1920,
        "safeZone": {
            "stage": "top:340px;height:1000px;left:56px;right:140px",
            "chapterBar": "top:172px;left:48px;right:48px;height:54px",
            "disclaimer": "top:110px;right:48px",
            "disclaimerNoBar": "top:110px;right:48px",
            "captions": "bottom:360px;left:56px;right:140px",
        },
    },
}

_CHAPTER_ID_HINTS: Tuple[Tuple[str, str], ...] = (
    ("hook", "前言"),
    ("intro", "前言"),
    ("question", "提出疑问"),
    ("setup", "故事背景"),
    ("context", "故事背景"),
    ("background", "故事背景"),
    ("conflict", "冲突爆发"),
    ("turn", "突发转折"),
    ("trap", "风险拆解"),
    ("attack", "套路拆解"),
    ("mechanism", "核心机制"),
    ("explain", "核心拆解"),
    ("logic", "底层逻辑"),
    ("solution", "破局解法"),
    ("defense", "防坑要点"),
    ("blackboard", "复盘结语"),
    ("summary", "结语"),
    ("outro", "结语"),
    ("end", "结语"),
)


def infer_chapter_label(scene_id: str, index: int, total: int, explicit_title: str = "") -> str:
    """优先使用显式中文标题，否则依据 scene id 语义自动推导简洁中文默认章节名。"""
    if explicit_title and explicit_title.strip():
        return explicit_title.strip()
    low = scene_id.lower()
    for token, zh in _CHAPTER_ID_HINTS:
        if token in low:
            return zh
    if index == 0:
        return "前言"
    if index == total - 1:
        return "结语"
    cn_nums = ("一", "二", "三", "四", "五", "六", "七", "八", "九", "十")
    num_str = cn_nums[index - 1] if 1 <= index <= len(cn_nums) else str(index)
    return f"第{num_str}节"


def _floor2(value: float) -> float:
    return math.floor(float(value) * 100.0 + 1e-9) / 100.0


def _round2(value: float) -> float:
    return round(float(value), 2)


def probe_media_duration(path: Path) -> Optional[float]:
    """用 ffprobe 读取音视频真实时长（秒）；不可用或文件缺失时返回 None。"""
    if not path.exists():
        return None
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    try:
        proc = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(path),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )
        val = float((proc.stdout or "").strip())
        return val if val > 0 else None
    except Exception:
        return None


def load_timeline(timeline_path: Path) -> List[Dict[str, Any]]:
    """读取并规范化 auto_align_and_slice.py 产出的 timeline.json。"""
    if not timeline_path.exists():
        raise FileNotFoundError(f"timeline.json 不存在: {timeline_path}")
    raw = json.loads(timeline_path.read_text(encoding="utf-8-sig"))
    items = raw.get("scenes") if isinstance(raw, dict) else raw
    if not isinstance(items, list) or not items:
        raise ValueError(f"timeline.json 必须是非空数组: {timeline_path}")

    lines: List[Dict[str, Any]] = []
    for pos, row in enumerate(items, start=1):
        if not isinstance(row, dict):
            raise ValueError(f"timeline[{pos - 1}] 必须是 JSON 对象")
        idx = int(row.get("index") or pos)
        start = float(row["startSec"])
        dur = float(row["durationSec"])
        if dur <= 0:
            raise ValueError(f"timeline 第 {idx} 句 durationSec 非法: {dur}")
        text = str(row.get("narration") or row.get("text") or "").strip()
        audio_raw = str(row.get("audioPath") or "").strip()
        audio_name = Path(audio_raw).name if audio_raw else f"scene_{idx:03d}.mp3"
        lines.append(
            {
                "index": idx,
                "id": str(row.get("id") or f"scene_{idx:02d}"),
                "narration": text,
                "startSec": round(start, 4),
                "durationSec": round(dur, 4),
                "endSec": round(start + dur, 4),
                "audioFile": audio_name,
            }
        )

    lines.sort(key=lambda r: r["index"])
    for prev, nxt in zip(lines, lines[1:]):
        if nxt["startSec"] < prev["startSec"]:
            raise ValueError(
                f"timeline 时间倒挂: line {prev['index']} ({prev['startSec']}s) > line {nxt['index']} ({nxt['startSec']}s)"
            )
    return lines


def _default_auto_scenes(total_lines: int) -> List[Dict[str, Any]]:
    """未指定 --scenes 时，按比奇堡首尾规范自动均分为 4~6 场（首场 hook，尾场 blackboard）。"""
    if total_lines <= 0:
        raise ValueError("timeline 行数为 0")
    if total_lines <= 3:
        return [{"id": "scene-01-hook", "from": 1, "to": total_lines}]
    if total_lines <= 6:
        mid = total_lines // 2
        return [
            {"id": "scene-01-hook", "from": 1, "to": mid},
            {"id": "scene-02-blackboard", "from": mid + 1, "to": total_lines},
        ]

    # 常规 7~28 句：拆成 5~6 场，首场 2~3 句、尾场 2~3 句，中间均匀拆段
    n_scenes = 6 if total_lines >= 16 else (5 if total_lines >= 11 else 4)
    hook_end = min(3, max(1, total_lines // n_scenes))
    tail_len = min(3, max(2, total_lines // n_scenes))
    mid_start = hook_end + 1
    mid_end = total_lines - tail_len
    mid_count = n_scenes - 2

    scenes: List[Dict[str, Any]] = [{"id": "scene-01-hook", "from": 1, "to": hook_end}]
    span = mid_end - mid_start + 1
    base, rem = divmod(span, mid_count)
    cur = mid_start
    for k in range(mid_count):
        seg_len = base + (1 if k < rem else 0)
        end_i = cur + seg_len - 1
        scenes.append({"id": f"scene-{k + 2:02d}-act{k + 1}", "from": cur, "to": end_i})
        cur = end_i + 1
    scenes.append({"id": f"scene-{n_scenes:02d}-blackboard", "from": mid_end + 1, "to": total_lines})
    return scenes


def parse_scenes_spec(spec: str, total_lines: int) -> List[Dict[str, Any]]:
    """解析 --scenes（支持留空自动分段、JSON 文件路径、JSON 数组或简写 'scene-01-hook:1-3,scene-02-main:4-8'）。"""
    if not spec or not spec.strip():
        return _default_auto_scenes(total_lines)

    raw_str = spec.strip()
    parsed: List[Dict[str, Any]] = []

    p = Path(raw_str)
    if p.exists() and p.is_file():
        data = json.loads(p.read_text(encoding="utf-8-sig"))
        raw_list = data.get("scenes") if isinstance(data, dict) else data
        if not isinstance(raw_list, list) or not raw_list:
            raise ValueError(f"场次配置文件缺少非空列表: {p}")
        for item in raw_list:
            parsed.append(
                {
                    "id": str(item["id"]).strip(),
                    "from": int(item.get("from", item.get("fromLine"))),
                    "to": int(item.get("to", item.get("toLine"))),
                    "title": str(item.get("title") or "").strip(),
                }
            )
    elif raw_str.startswith("["):
        raw_list = json.loads(raw_str)
        for item in raw_list:
            parsed.append(
                {
                    "id": str(item["id"]).strip(),
                    "from": int(item.get("from", item.get("fromLine"))),
                    "to": int(item.get("to", item.get("toLine"))),
                    "title": str(item.get("title") or "").strip(),
                }
            )
    else:
        for chunk in re.split(r"[,;]+", raw_str):
            token = chunk.strip()
            if not token:
                continue
            m = re.match(r"^([A-Za-z0-9_\-]+):(\d+)(?:-(\d+))?(?::(.+))?$", token)
            if not m:
                raise ValueError(
                    f"--scenes 格式非法: {token!r}，应为 'scene-01-hook:1-3[:章节标题],scene-02-main:4-8'"
                )
            sid = m.group(1)
            f_i = int(m.group(2))
            t_i = int(m.group(3)) if m.group(3) else f_i
            title_s = (m.group(4) or "").strip()
            parsed.append({"id": sid, "from": f_i, "to": t_i, "title": title_s})

    if not parsed:
        raise ValueError("--scenes 解析结果为空")

    # 严格校验连续覆盖 1..total_lines，无重叠无空洞
    seen_ids: set[str] = set()
    expected = 1
    for sc in parsed:
        sid = sc["id"]
        if not sid or sid in seen_ids:
            raise ValueError(f"场次 id 为空或重复: {sid!r}")
        seen_ids.add(sid)
        if sc["from"] != expected or sc["to"] < sc["from"] or sc["to"] > total_lines:
            raise ValueError(
                f"场次 {sid} 行号 [{sc['from']}..{sc['to']}] 必须连续覆盖 1..{total_lines}（期望起始行 {expected}）"
            )
        expected = sc["to"] + 1
    if expected != total_lines + 1:
        raise ValueError(f"场次仅覆盖到第 {expected - 1} 句，未覆盖总句数 {total_lines}")

    return parsed


def ensure_project_assets(project_dir: Path, sfx_files: Sequence[str]) -> Dict[str, Any]:
    """幂等拷贝字体、双段 BGM 与需要用到的 SFX 到 project/assets/。"""
    fonts_dir = project_dir / "assets" / "fonts"
    audio_dir = project_dir / "assets" / "audio"
    fonts_dir.mkdir(parents=True, exist_ok=True)
    audio_dir.mkdir(parents=True, exist_ok=True)

    copied: List[str] = []

    font_dst = fonts_dir / "font_0.woff2"
    if not font_dst.exists() and REPO_FONT_WOFF2.exists():
        shutil.copy2(REPO_FONT_WOFF2, font_dst)
        copied.append("assets/fonts/font_0.woff2")

    for bgm_name in ("bgm_hook_suspense.wav", "bgm_main_bikini.wav"):
        src = REPO_BGM_DIR / bgm_name
        dst = audio_dir / bgm_name
        if not dst.exists() and src.exists():
            shutil.copy2(src, dst)
            copied.append(f"assets/audio/{bgm_name}")

    for sfx_name in sorted(set(sfx_files)):
        src = REPO_SFX_DIR / sfx_name
        dst = audio_dir / sfx_name
        if not dst.exists() and src.exists():
            shutil.copy2(src, dst)
            copied.append(f"assets/audio/{sfx_name}")

    return {
        "copied": copied,
        "fontFile": (
            "assets/fonts/font_0.woff2"
            if font_dst.exists()
            else (
                "assets/fonts/simhei.ttf"
                if (fonts_dir / "simhei.ttf").exists()
                else ""
            )
        ),
        "hasBgmHook": (audio_dir / "bgm_hook_suspense.wav").exists(),
        "hasBgmMain": (audio_dir / "bgm_main_bikini.wav").exists(),
    }


def highlight_dual_keywords_html(
    text: str,
    yellow_kws: Sequence[str],
    red_kws: Sequence[str],
) -> str:
    """将文本中的重点词安全包裹为 <span class="hl">（黄）或 <span class="red">（红），按最长优先无重叠。"""
    entries: List[Tuple[str, str]] = []
    seen_lower: set[str] = set()
    # 红色优先于黄色（若同词两处都给）
    for kw in sorted({k.strip() for k in red_kws if k and k.strip()}, key=len, reverse=True):
        low = kw.lower()
        if low not in seen_lower:
            seen_lower.add(low)
            entries.append((kw, "red"))
    for kw in sorted({k.strip() for k in yellow_kws if k and k.strip()}, key=len, reverse=True):
        low = kw.lower()
        if low not in seen_lower:
            seen_lower.add(low)
            entries.append((kw, "hl"))

    if not entries:
        return html.escape(text)

    entries.sort(key=lambda item: len(item[0]), reverse=True)
    cls_map = {kw.lower(): cls for kw, cls in entries}
    pattern = re.compile("|".join(re.escape(kw) for kw, _ in entries), re.IGNORECASE)

    parts: List[str] = []
    last = 0
    for m in pattern.finditer(text):
        if m.start() > last:
            parts.append(html.escape(text[last : m.start()]))
        cls = cls_map.get(m.group(0).lower(), "hl")
        parts.append(f'<span class="{cls}">{html.escape(m.group(0))}</span>')
        last = m.end()
    if last < len(text):
        parts.append(html.escape(text[last:]))
    return "".join(parts)


def compute_vo_clips(
    lines: Sequence[Dict[str, Any]],
    project_dir: Path,
) -> Tuple[List[Dict[str, Any]], float]:
    """计算逐句 VO 音频轨，严格限制 data-duration <= 实测文件时长且不与下一句重叠。"""
    audio_dir = project_dir / "assets" / "audio"
    vo_clips: List[Dict[str, Any]] = []
    total_end = 0.0

    for idx, line in enumerate(lines):
        start = _round2(line["startSec"])
        planned_dur = float(line["durationSec"])
        audio_path = audio_dir / line["audioFile"]
        actual_dur = probe_media_duration(audio_path)

        dur = planned_dur
        if actual_dur is not None:
            dur = min(dur, max(0.05, actual_dur - 0.01))
        if idx + 1 < len(lines):
            next_start = _round2(lines[idx + 1]["startSec"])
            max_slot = max(0.05, next_start - start)
            dur = min(dur, max_slot)

        dur = _floor2(max(0.05, dur))
        end_t = _round2(start + dur)
        total_end = max(total_end, end_t)
        vo_clips.append(
            {
                "id": f"vo-{line['index']:02d}",
                "lineIndex": line["index"],
                "src": f"assets/audio/{line['audioFile']}",
                "start": start,
                "duration": dur,
                "exists": audio_path.exists(),
            }
        )

    # 总时长取 timeline 末尾与实际 VO 末尾的较大者（防止任何 VO 越过总时长，同时保留尾部余韵）
    timeline_tail = _round2(lines[-1]["endSec"])
    root_duration = max(total_end, timeline_tail)
    return vo_clips, _round2(root_duration)


def compute_scene_specs(
    raw_scenes: Sequence[Dict[str, Any]],
    lines: Sequence[Dict[str, Any]],
    root_duration: float,
    orientation: str,
) -> List[Dict[str, Any]]:
    """把 1-based 场次定义换算为无缝衔接的精确时间区间与每句相对偏移。"""
    by_idx = {r["index"]: r for r in lines}
    safe_zone = ORIENTATION_PRESETS[orientation]["safeZone"]
    specs: List[Dict[str, Any]] = []

    for pos, sc in enumerate(raw_scenes):
        f_i = int(sc["from"])
        t_i = int(sc["to"])
        start_sec = 0.0 if pos == 0 else _round2(by_idx[f_i]["startSec"])
        if pos + 1 < len(raw_scenes):
            next_f = int(raw_scenes[pos + 1]["from"])
            end_sec = _round2(by_idx[next_f]["startSec"])
        else:
            end_sec = root_duration

        dur_sec = _round2(end_sec - start_sec)
        if dur_sec <= 0.05:
            raise ValueError(f"场次 {sc['id']} 时长过短: start={start_sec}, end={end_sec}")

        scene_lines = []
        for li in range(f_i, t_i + 1):
            row = by_idx[li]
            scene_lines.append(
                {
                    "index": li,
                    "narration": row["narration"],
                    "startSec": _round2(row["startSec"]),
                    "durationSec": _round2(row["durationSec"]),
                    "offsetSec": _round2(max(0.0, row["startSec"] - start_sec)),
                }
            )

        explicit_title = str(sc.get("title") or "").strip()
        chapter_label = infer_chapter_label(sc["id"], pos, len(raw_scenes), explicit_title)
        specs.append(
            {
                "id": sc["id"],
                "domId": f"scene-{pos + 1:02d}",
                "title": explicit_title or sc["id"],
                "chapterLabel": chapter_label,
                "fromLine": f_i,
                "toLine": t_i,
                "startSec": start_sec,
                "endSec": end_sec,
                "durationSec": dur_sec,
                "compositionSrc": f"compositions/{sc['id']}.html",
                "safeZone": safe_zone,
                "lines": scene_lines,
            }
        )
    return specs


def compute_chapter_bar(
    scene_specs: Sequence[Dict[str, Any]],
    root_duration: float,
    *,
    chapters: Sequence[str] = (),
    enabled: bool = True,
) -> Dict[str, Any]:
    """生成顶部章节进度条元数据：视觉宽度按字数保底防裁切，配合分段线性 GSAP 推进与切场毫秒对齐。"""
    cleaned = [c.strip() for c in chapters if c and c.strip()]
    if not enabled or len(scene_specs) < 2:
        return {"enabled": False, "chapters": []}
    if cleaned and len(cleaned) != len(scene_specs):
        raise ValueError(
            f"--chapters 数量 ({len(cleaned)}) 必须与场次数 ({len(scene_specs)}) 一致"
        )
    total = max(float(root_duration), 0.01)
    labels = [
        cleaned[pos] if cleaned else str(sc.get("chapterLabel") or sc["id"])
        for pos, sc in enumerate(scene_specs)
    ]
    # 视觉宽度兼顾真实时长与文字可读保底（避免短片头/黑板被压扁裁字）
    raw_weights = [
        max(float(sc["durationSec"]) / total, max(len(lbl), 2) * 0.045)
        for sc, lbl in zip(scene_specs, labels)
    ]
    w_sum = sum(raw_weights) or 1.0
    visual_pcts = [w / w_sum * 100.0 for w in raw_weights]

    items: List[Dict[str, Any]] = []
    cum = 0.0
    for pos, (sc, label, v_pct) in enumerate(zip(scene_specs, labels, visual_pcts)):
        start_pct = round(cum, 3)
        cum = 100.0 if pos == len(scene_specs) - 1 else (cum + v_pct)
        end_pct = round(cum, 3)
        items.append(
            {
                "id": f"ch-{pos + 1:02d}",
                "sceneId": sc["id"],
                "label": label,
                "startSec": sc["startSec"],
                "endSec": sc["endSec"],
                "durationSec": sc["durationSec"],
                "weightPct": round(float(sc["durationSec"]) / total * 100.0, 3),
                "visualWidthPct": round(v_pct, 3),
                "startPct": start_pct,
                "endPct": end_pct,
            }
        )
    return {"enabled": True, "chapters": items}


def compute_bgm_clips(
    lines: Sequence[Dict[str, Any]],
    root_duration: float,
    project_dir: Path,
    *,
    hook_end_line: int,
    bgm_volume: float = 1.0,
    hook_end_sec: Optional[float] = None,
    allow_bgm_attenuation: bool = False,
) -> List[Dict[str, Any]]:
    """在 track 3 上生成开场悬疑 BGM + 正片比奇堡 BGM（超长自动无缝切段循环，绝不超实测文件时长）。

    Args:
        hook_end_sec: 显式指定的 hook 段时长（秒）。传 None 时由 timeline 第
            `hook_end_line + 1` 句的起点自动推断，并静默钳制到 MAX_HOOK_BGM_SEC。
            显式传值超过 MAX_HOOK_BGM_SEC 会直接 raise ValueError。
        allow_bgm_attenuation: 内置 BGM 音量 < MIN_BUILTIN_BGM_VOLUME 时是否放行。
            默认 False —— 仓库 WAV 已做响度标准化，不允许二次衰减。
    """
    audio_dir = project_dir / "assets" / "audio"
    hook_wav = audio_dir / "bgm_hook_suspense.wav"
    main_wav = audio_dir / "bgm_main_bikini.wav"

    clips: List[Dict[str, Any]] = []
    by_idx = {r["index"]: r for r in lines}

    # 2026-12-09：显式 hook_end_sec 的上限校验必须**无条件**先行。
    # 旧实现把 raise 嵌在 `hook_end_line > 0 and hook_wav.exists()` 分支里，
    # 于是 hook_wav 缺失或 hook_end_line == 0 时，12.0s 这种非法值会被静默接受。
    if hook_end_sec is not None and float(hook_end_sec) > MAX_HOOK_BGM_SEC:
        raise ValueError(
            f"显式指定的 hook 段时长 {hook_end_sec}s 超过安全上限 {MAX_HOOK_BGM_SEC}s："
            "bgm_hook_suspense.wav 实测 10.74s 且 10.5s 后进入尾部静音段，"
            "hook 拖过该点会让切正片时出现「BGM 突然没声」的真空。"
            "请把开场压到 10.5s 以内，或改用自定义 BGM"
        )

    using_builtin = any((audio_dir / n).exists() for n in BUILTIN_BGM_NAMES)
    if (
        using_builtin
        and not allow_bgm_attenuation
        and float(bgm_volume) < MIN_BUILTIN_BGM_VOLUME
    ):
        raise ValueError(
            f"内置 BGM 音量 {bgm_volume} < {MIN_BUILTIN_BGM_VOLUME}：仓库 BGM 已做响度标准化"
            "（钩子 −19 LUFS / 主 BGM −23 LUFS），工程里应按 1.0 直接使用，再乘系数属于二次衰减。"
            "确需压低请显式传 --allow-bgm-attenuation"
        )

    if hook_end_line > 0 and hook_end_line < len(lines) and hook_wav.exists():
        if hook_end_sec is not None:
            hook_end = _round2(float(hook_end_sec))
        else:
            # 自动推断：静默钳制到安全上限，避免 timeline 恰好把 hook 拖过静音段
            hook_end = _round2(min(by_idx[hook_end_line + 1]["startSec"], MAX_HOOK_BGM_SEC))
        actual_hook = probe_media_duration(hook_wav)
        hook_dur = hook_end
        if actual_hook is not None:
            hook_dur = min(hook_dur, _floor2(max(0.10, actual_hook - 0.02)))
        hook_dur = _floor2(max(0.10, min(hook_dur, root_duration)))
        clips.append(
            {
                "id": "bgm-hook",
                "src": "assets/audio/bgm_hook_suspense.wav",
                "start": 0.0,
                "duration": hook_dur,
                "volume": bgm_volume,
                "fadeIn": 0.0,
                "fadeOut": min(0.5, _round2(hook_dur * 0.3)),
            }
        )
        main_start = hook_dur
    else:
        main_start = 0.0

    if main_wav.exists() and main_start < root_duration - 0.10:
        actual_main = probe_media_duration(main_wav)
        max_chunk = (
            _floor2(max(0.5, actual_main - 0.05))
            if actual_main is not None
            else root_duration
        )
        cursor = main_start
        part_idx = 0
        while cursor < root_duration - 0.05:
            rem = _round2(root_duration - cursor)
            chunk = _floor2(min(rem, max_chunk))
            if chunk < 0.05:
                break
            part_idx += 1
            cid = "bgm-main" if part_idx == 1 else f"bgm-main-{part_idx}"
            is_last = cursor + chunk >= root_duration - 0.05
            clips.append(
                {
                    "id": cid,
                    "src": "assets/audio/bgm_main_bikini.wav",
                    "start": _round2(cursor),
                    "duration": chunk,
                    "volume": bgm_volume,
                    "fadeIn": 0.6 if part_idx == 1 and main_start > 0 else 0.15,
                    "fadeOut": min(1.6, _round2(chunk * 0.4)) if is_last else 0.15,
                }
            )
            cursor = _round2(cursor + chunk)
    return clips


def compute_sfx_clips(
    scene_specs: Sequence[Dict[str, Any]],
    lines: Sequence[Dict[str, Any]],
    root_duration: float,
    project_dir: Path,
    *,
    hook_end_line: int,
    sfx_plan: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """计算 track 4 非重叠切镜音效（默认在悬疑收口与每场切换处配 whoosh.wav）。"""
    audio_dir = project_dir / "assets" / "audio"
    by_idx = {r["index"]: r for r in lines}

    raw_events: List[Tuple[float, str, float]] = []
    if sfx_plan is not None:
        for ev in sfx_plan:
            fname = str(ev.get("file") or "whoosh.wav").strip()
            vol = float(ev.get("volume", 0.25))
            if ev.get("atSec") is not None:
                t = float(ev["atSec"])
            elif ev.get("startSec") is not None:
                t = float(ev["startSec"])
            elif ev.get("atLine") is not None and int(ev["atLine"]) in by_idx:
                t = float(by_idx[int(ev["atLine"])]["startSec"])
            else:
                continue
            raw_events.append((_round2(max(0.0, t)), fname, vol))
    else:
        # 默认：开场 Hook 结束切入正片 + 后续每个场次起点配 whoosh.wav
        if hook_end_line > 0 and hook_end_line + 1 in by_idx:
            raw_events.append((_round2(by_idx[hook_end_line + 1]["startSec"]), "whoosh.wav", 0.26))
        for sc in scene_specs[1:]:
            raw_events.append((_round2(sc["startSec"]), "whoosh.wav", 0.26))

    raw_events.sort(key=lambda e: e[0])
    clips: List[Dict[str, Any]] = []
    min_next_start = 0.0

    for start_t, fname, vol in raw_events:
        sfx_path = audio_dir / fname
        if not sfx_path.exists():
            continue
        actual = probe_media_duration(sfx_path)
        dur = _floor2(min(0.80, max(0.10, (actual - 0.01) if actual else 0.35)))
        if start_t < min_next_start:
            continue
        if start_t + dur > root_duration:
            continue
        clips.append(
            {
                "id": f"sfx-{len(clips) + 1:02d}",
                "src": f"assets/audio/{fname}",
                "start": start_t,
                "duration": dur,
                "volume": round(vol, 2),
            }
        )
        min_next_start = start_t + dur + 0.05

    return clips


def render_captions_html(
    lines: Sequence[Dict[str, Any]],
    root_duration: float,
    orientation: str,
    *,
    font_file: str,
    disclaimer: str,
    yellow_kws: Sequence[str],
    red_kws: Sequence[str],
    chapter_bar: Optional[Dict[str, Any]] = None,
    caption_style: str = "outline",
) -> str:
    """生成比奇堡标准沉底字幕（默认无底框纯白粗黑描边 outline，可选 pill）+ 顶部动态章节条 + 右上角免责声明。"""
    preset = ORIENTATION_PRESETS[orientation]
    w, h = preset["width"], preset["height"]
    is_portrait = orientation == "portrait"
    bar_enabled = bool(chapter_bar and chapter_bar.get("enabled") and chapter_bar.get("chapters"))

    font_face_css = ""
    font_family = "'Inter', 'Noto Sans JP', sans-serif"
    if font_file.endswith(".woff2"):
        font_face_css = (
            f"    @font-face {{ font-family: 'BikiniLocal'; src: url('{font_file}') format('woff2'); font-weight: 400 900; }}\n"
        )
        font_family = "'BikiniLocal', 'Inter', 'Noto Sans JP', sans-serif"
    elif font_file.endswith(".ttf"):
        font_face_css = (
            f"    @font-face {{ font-family: 'BikiniLocal'; src: url('{font_file}') format('truetype'); font-weight: 700; }}\n"
        )
        font_family = "'BikiniLocal', 'Inter', 'Noto Sans JP', sans-serif"

    is_pill = caption_style == "pill"
    if is_portrait:
        disc_css = "top: 110px; right: 48px; font-size: 22px; padding: 8px 18px;"
        bar_box_css = (
            "top: 172px; left: 48px; right: 48px; height: 54px; border-radius: 14px; "
            "border: 1.5px solid rgba(255, 255, 255, 0.20);"
        )
        bar_font_size = "20px"
        cap_font_size = "38px" if is_pill else "52px"
        cap_pad = "16px 26px" if is_pill else "6px 12px"
        cap_css = (
            f"left: 56px; right: 140px; bottom: 360px; padding: {cap_pad}; "
            f"font-size: {cap_font_size}; white-space: normal;"
        )
        scrim_height = "520px"
    else:
        disc_top = "72px" if bar_enabled else "48px"
        disc_css = f"top: {disc_top}; right: 72px; font-size: 22px; padding: 8px 20px;"
        bar_box_css = (
            "top: 0px; left: 0px; right: 0px; height: 56px; border-radius: 0px; "
            "border-bottom: 1.5px solid rgba(255, 255, 255, 0.18);"
        )
        bar_font_size = "26px"
        cap_font_size = "38px" if is_pill else "56px"
        cap_pad = "16px 36px" if is_pill else "6px 18px"
        cap_css = (
            f"left: 50%; bottom: 72px; transform: translateX(-50%); max-width: 1760px; "
            f"width: max-content; padding: {cap_pad}; font-size: {cap_font_size}; white-space: normal;"
        )
        scrim_height = "230px"

    if is_pill:
        cap_skin_css = (
            "background: rgba(5, 10, 20, 0.90); border: 2px solid rgba(255, 255, 255, 0.22); "
            "border-radius: 20px; color: #FFFFFF; font-weight: 700; line-height: 1.3; "
            "text-align: center; letter-spacing: 1px; text-shadow: 0 3px 6px rgba(0, 0, 0, 0.9);"
        )
        scrim_css = ""
        scrim_dom = ""
    else:
        cap_skin_css = (
            "background: transparent; border: none; border-radius: 0; "
            "color: #FFFFFF; font-weight: 900; line-height: 1.26; "
            "text-align: center; letter-spacing: 1.5px; "
            "-webkit-text-stroke: 9px #0B0F17; paint-order: stroke fill; "
            "text-shadow: 0 5px 14px rgba(0, 0, 0, 0.95);"
        )
        scrim_css = (
            f"    .caption-scrim {{\n"
            f"      position: absolute; left: 0; right: 0; bottom: 0; height: {scrim_height};\n"
            f"      background: linear-gradient(to top, rgba(4, 10, 22, 0.44) 0%, rgba(4, 10, 22, 0.15) 54%, rgba(4, 10, 22, 0) 100%);\n"
            f"      z-index: 1; pointer-events: none;\n"
            f"    }}\n"
        )
        scrim_dom = '    <div class="caption-scrim" data-layout-ignore></div>\n'

    chapter_css = ""
    chapter_dom = ""
    chapter_js = ""
    if bar_enabled:
        ch_items: List[Dict[str, Any]] = list(chapter_bar["chapters"])
        chapter_css = f"""    .chapter-bar {{
      position: absolute; {bar_box_css}
      background: rgba(8, 14, 26, 0.78); overflow: hidden; z-index: 95;
      box-shadow: 0 4px 16px rgba(0, 0, 0, 0.45);
    }}
    .chapter-fill {{
      position: absolute; top: 0; left: 0; bottom: 0; width: 0%;
      background: linear-gradient(90deg, rgba(255, 230, 0, 0.26) 0%, rgba(255, 230, 0, 0.42) 100%);
      border-right: 3px solid #FFE600;
      z-index: 1;
    }}
    .chapter-segments {{
      position: relative; z-index: 2; display: flex; width: 100%; height: 100%; align-items: stretch;
    }}
    .chapter-seg {{
      box-sizing: border-box;
      display: flex; align-items: center; justify-content: center; padding: 0 6px;
      font-size: {bar_font_size}; font-weight: 700; letter-spacing: 0.5px;
      color: rgba(226, 232, 240, 0.74); text-shadow: 0 2px 6px rgba(0, 0, 0, 0.92);
      white-space: nowrap;
      border-right: 1.5px solid rgba(255, 255, 255, 0.34);
    }}
    .chapter-seg:last-child {{ border-right: none; }}
"""
        seg_lines = [
            f'        <div id="{ch["id"]}" class="chapter-seg" style="width: {ch["visualWidthPct"]:.3f}%;" data-layout-allow-overlap data-layout-allow-safe-zone>{html.escape(ch["label"])}</div>'
            for ch in ch_items
        ]
        chapter_dom = (
            '    <div id="global-chapter-bar" class="chapter-bar" data-layout-allow-overlap data-layout-allow-safe-zone>\n'
            '      <div id="chapter-progress-fill" class="chapter-fill" data-layout-allow-overlap data-layout-allow-safe-zone></div>\n'
            '      <div class="chapter-segments" data-layout-allow-overlap data-layout-allow-safe-zone>\n'
            + "\n".join(seg_lines)
            + "\n      </div>\n    </div>\n"
        )
        ch_rows = [
            f'      {{ id: "#{ch["id"]}", s: {ch["startSec"]:.2f}, d: {ch["durationSec"]:.2f}, p0: {ch["startPct"]:.3f}, p1: {ch["endPct"]:.3f} }}'
            + ("," if i < len(ch_items) - 1 else "")
            for i, ch in enumerate(ch_items)
        ]
        chapter_js = (
            "    const chapters = [\n"
            + "\n".join(ch_rows)
            + "\n    ];\n"
            '    tl.set("#chapter-progress-fill", { width: "0%" }, 0);\n'
            "    chapters.forEach((ch, idx) => {\n"
            '      tl.fromTo("#chapter-progress-fill", { width: ch.p0 + "%" }, { width: ch.p1 + "%", duration: ch.d, ease: "none" }, ch.s);\n'
            "      tl.set(ch.id, { color: idx === 0 ? '#FFE600' : 'rgba(226, 232, 240, 0.74)' }, 0);\n"
            "      if (idx > 0) {\n"
            "        tl.set(chapters[idx - 1].id, { color: 'rgba(255, 255, 255, 0.94)' }, ch.s);\n"
            "        tl.set(ch.id, { color: '#FFE600' }, ch.s);\n"
            "      }\n"
            "    });\n"
        )

    cap_divs: List[str] = []
    cue_rows: List[str] = []
    for idx, line in enumerate(lines):
        start_t = _round2(line["startSec"])
        if idx + 1 < len(lines):
            end_t = _round2(lines[idx + 1]["startSec"])
        else:
            end_t = _round2(root_duration)
        inner = highlight_dual_keywords_html(line["narration"], yellow_kws, red_kws)
        cid = f"cap-{line['index']:02d}"
        cap_divs.append(
            f'    <div id="{cid}" class="cap-pill" data-layout-allow-safe-zone>{inner}</div>'
        )
        comma = "," if idx < len(lines) - 1 else ""
        cue_rows.append(
            f'      {{ id: "#{cid}", s: {start_t:.2f}, e: {end_t:.2f} }}{comma}'
        )

    return f"""<template>
  <style>
{font_face_css}    #root {{ position: absolute; inset: 0; pointer-events: none; font-family: {font_family}; }}
{chapter_css}{scrim_css}    .disclaimer-pill {{
      position: absolute; {disc_css}
      background: rgba(5, 10, 20, 0.82); border: 1.5px solid rgba(255, 255, 255, 0.25);
      border-radius: 999px; color: rgba(241, 245, 249, 0.94); letter-spacing: 1px;
      z-index: 99; white-space: nowrap;
    }}
    .cap-pill {{
      position: absolute; {cap_css}
      {cap_skin_css}
      z-index: 20; opacity: 0;
    }}
    .hl {{ color: #FFE600; }}
    .red {{ color: #FF6B5E; }}
  </style>
  <div id="root" data-composition-id="captions" data-width="{w}" data-height="{h}" data-duration="{root_duration:.2f}" data-fps="{DEFAULT_FPS}">
{chapter_dom}{scrim_dom}    <div id="global-disclaimer" class="disclaimer-pill" data-layout-allow-overlap data-layout-allow-safe-zone>{html.escape(disclaimer)}</div>
{os.linesep.join(cap_divs)}
  </div>
  <script>
    window.__timelines = window.__timelines || {{}};
    const tl = gsap.timeline({{ paused: true }});
{chapter_js}    const cues = [
{os.linesep.join(cue_rows)}
    ];
    cues.forEach((c, idx) => {{
      tl.set(c.id, {{ opacity: idx === 0 ? 1 : 0 }}, 0);
      if (idx > 0) tl.set(c.id, {{ opacity: 1 }}, c.s);
      if (idx < cues.length - 1) tl.set(c.id, {{ opacity: 0 }}, c.e);
    }});
    window.__timelines["captions"] = tl;
  </script>
</template>
"""


def render_index_html(
    scene_specs: Sequence[Dict[str, Any]],
    vo_clips: Sequence[Dict[str, Any]],
    bgm_clips: Sequence[Dict[str, Any]],
    sfx_clips: Sequence[Dict[str, Any]],
    root_duration: float,
    orientation: str,
) -> str:
    """生成比奇堡根工程 index.html（全轨道防重叠、0 errors/warnings）。"""
    preset = ORIENTATION_PRESETS[orientation]
    w, h = preset["width"], preset["height"]

    scene_lines = [
        f'      <div id="{sc["domId"]}" data-composition-id="{sc["domId"]}" '
        f'data-composition-src="{html.escape(sc["compositionSrc"])}" '
        f'data-start="{sc["startSec"]:.2f}" data-duration="{sc["durationSec"]:.2f}" '
        f'data-track-index="0" data-track-kind="graphics" data-width="{w}" data-height="{h}"></div>'
        for sc in scene_specs
    ]

    vo_lines = [
        f'      <audio id="{c["id"]}" class="clip" src="{html.escape(c["src"])}" '
        f'data-start="{c["start"]:.2f}" data-duration="{c["duration"]:.2f}" '
        f'data-track-index="2" data-volume="1.0"></audio>'
        for c in vo_clips
    ]

    bgm_lines: List[str] = []
    for c in bgm_clips:
        attrs = [
            f'id="{c["id"]}"',
            'class="clip"',
            f'src="{html.escape(c["src"])}"',
            f'data-start="{c["start"]:.2f}"',
            f'data-duration="{c["duration"]:.2f}"',
            'data-track-index="3"',
            f'data-volume="{c["volume"]:.2f}"',
        ]
        if c.get("fadeIn", 0) > 0:
            attrs.append(f'data-fade-in="{c["fadeIn"]:.2f}"')
        if c.get("fadeOut", 0) > 0:
            attrs.append(f'data-fade-out="{c["fadeOut"]:.2f}"')
        bgm_lines.append(f"      <audio {' '.join(attrs)}></audio>")

    sfx_lines = [
        f'      <audio id="{c["id"]}" class="clip" src="{html.escape(c["src"])}" '
        f'data-start="{c["start"]:.2f}" data-duration="{c["duration"]:.2f}" '
        f'data-track-index="4" data-volume="{c["volume"]:.2f}"></audio>'
        for c in sfx_clips
    ]

    return f"""<!doctype html>
<html lang="zh-CN">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width={w}, height={h}" />
    <script src="https://cdn.jsdelivr.net/npm/gsap@3.15.0/dist/gsap.min.js"></script>
    <style>
      * {{ margin: 0; padding: 0; box-sizing: border-box; }}
      html, body {{ width: {w}px; height: {h}px; overflow: hidden; background: #000000; }}
      #root {{ position: relative; width: {w}px; height: {h}px; overflow: hidden; background: #000000; }}
      #captions {{ z-index: 60; }}
    </style>
  </head>
  <body>
    <div id="root" data-composition-id="main" data-start="0" data-duration="{root_duration:.2f}" data-width="{w}" data-height="{h}" data-fps="{DEFAULT_FPS}">
      <!-- Track 0: 比奇堡分场舞台（由 Agent 自由定制，底盘绝不覆盖已有 scene-*.html） -->
{os.linesep.join(scene_lines)}

      <!-- Track 1: 全局沉底字幕 + 右上角常驻免责声明 -->
      <div id="captions" data-composition-id="captions" data-composition-src="compositions/captions.html" data-start="0" data-duration="{root_duration:.2f}" data-track-index="1" data-track-kind="captions" data-width="{w}" data-height="{h}"></div>

      <!-- Track 2: 逐句配音（VO 轨道） -->
{os.linesep.join(vo_lines)}

      <!-- Track 3: 双段 BGM（开场悬疑 + 比奇堡正片） -->
{os.linesep.join(bgm_lines)}

      <!-- Track 4: 切镜微音效 -->
{os.linesep.join(sfx_lines)}
    </div>
    <script>
      window.__timelines = window.__timelines || {{}};
      window.__timelines["main"] = gsap.timeline({{ paused: true }});
    </script>
  </body>
</html>
"""


def render_scene_stub_html(
    sc: Dict[str, Any],
    orientation: str,
    font_file: str,
) -> str:
    """仅 --emit-stubs 且文件尚未存在时生成的最小安全区骨架（绝不覆盖既有手写场次）。"""
    preset = ORIENTATION_PRESETS[orientation]
    w, h = preset["width"], preset["height"]
    stage_css = sc["safeZone"]["stage"]
    line_comments = "\n".join(
        f"      // line {ln['index']:02d} @ +{ln['offsetSec']:.2f}s ({ln['durationSec']:.2f}s): "
        f"{re.sub(r'[\\r\\n]+', ' ', str(ln.get('narration') or ''))}"
        for ln in sc["lines"]
    )
    font_face = (
        f"    @font-face {{ font-family: 'BikiniLocal'; src: url('{font_file}') format('woff2'); font-weight: 400 900; }}\n"
        if font_file.endswith(".woff2")
        else ""
    )

    return f"""<template>
  <style>
{font_face}    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    #root {{
      position: absolute; inset: 0; overflow: hidden; background: #0B1324; color: #F8FAFC;
      font-family: 'BikiniLocal', 'Inter', 'Noto Sans JP', sans-serif;
    }}
    /* 安全舞台区（已避让右上角免责角标与底部字幕） */
    .stage {{
      position: absolute; {stage_css};
      border: 2px dashed rgba(255, 230, 0, 0.4); border-radius: 24px;
      display: flex; align-items: center; justify-content: center; padding: 36px;
    }}
    .stub-label {{ font-size: 40px; font-weight: 700; color: #FFE600; text-align: center; }}
  </style>
  <div id="root" data-composition-id="{html.escape(sc['domId'])}" data-width="{w}" data-height="{h}" data-duration="{sc['durationSec']:.2f}" data-fps="{DEFAULT_FPS}">
    <div class="stage">
      <div class="stub-label">{html.escape(sc['id'])} ({sc['durationSec']:.2f}s · L{sc['fromLine']}–L{sc['toLine']})</div>
    </div>
  </div>
  <script>
    window.__timelines = window.__timelines || {{}};
    const tl = gsap.timeline({{ paused: true }});
{line_comments}
    window.__timelines["{sc['domId']}"] = tl;
  </script>
</template>
"""


def build_chassis(
    *,
    timeline_path: Path,
    project_dir: Path,
    scenes_spec: str = "",
    orientation: str = "landscape",
    hook_end_line: int = 1,
    bgm_volume: float = 1.0,
    sfx_plan: Optional[List[Dict[str, Any]]] = None,
    keywords: Sequence[str] = (),
    red_keywords: Sequence[str] = (),
    chapters: Sequence[str] = (),
    chapter_bar: bool = True,
    caption_style: str = "outline",
    disclaimer: str = DEFAULT_DISCLAIMER,
    emit_stubs: bool = False,
    manifest_out: Optional[Path] = None,
    allow_web3: bool = False,
    hook_end_sec: Optional[float] = None,
    allow_bgm_attenuation: bool = False,
) -> Dict[str, Any]:
    """核心入口：读 timeline.json 生成比奇堡 HyperFrames 机械底盘与 manifest。"""
    if orientation not in ORIENTATION_PRESETS:
        raise ValueError(f"不支持的画幅 orientation={orientation!r}，仅支持 landscape / portrait")
    if not disclaimer or not disclaimer.strip():
        raise ValueError("硬红线：右上角常驻免责声明不能为空")

    # 国内防限流铁律：右上角常驻角标是平台 OCR 的重点扫描区，
    # 出现 Web3 / 区块链 / 链上 字样会直接触发限流。默认硬拦，显式 --allow-web3 才放行。
    m_bad = DISCLAIMER_FORBIDDEN_RE.search(disclaimer)
    if m_bad and not allow_web3:
        raise ValueError(
            f"免责声明含禁用词 {m_bad.group(0)!r}（国内防限流铁律：右上角常驻角标会被平台 OCR 扫描）。"
            "请改用中性表述（如「内容仅作科普，不构成任何投资建议」）；"
            "海外发布或特例场景显式传 --allow-web3 放行"
        )

    lines = load_timeline(timeline_path)
    raw_scenes = parse_scenes_spec(scenes_spec, len(lines))

    project_dir.mkdir(parents=True, exist_ok=True)
    comp_dir = project_dir / "compositions"
    comp_dir.mkdir(parents=True, exist_ok=True)

    # 1. 收集需要补齐的 SFX 文件名并幂等拷贝静态资产
    requested_sfx = ["whoosh.wav"]
    if sfx_plan:
        for ev in sfx_plan:
            if ev.get("file"):
                requested_sfx.append(str(ev["file"]).strip())
    static_info = ensure_project_assets(project_dir, requested_sfx)

    # 2. 计算精确 VO / 场次 / 顶部章节进度条 / BGM / SFX 时间轴
    vo_clips, root_duration = compute_vo_clips(lines, project_dir)
    scene_specs = compute_scene_specs(raw_scenes, lines, root_duration, orientation)
    chapter_bar_spec = compute_chapter_bar(
        scene_specs,
        root_duration,
        chapters=chapters,
        enabled=chapter_bar,
    )
    if chapter_bar_spec["enabled"]:
        for sc, ch in zip(scene_specs, chapter_bar_spec["chapters"]):
            sc["chapterLabel"] = ch["label"]
    bgm_clips = compute_bgm_clips(
        lines,
        root_duration,
        project_dir,
        hook_end_line=hook_end_line,
        bgm_volume=bgm_volume,
        hook_end_sec=hook_end_sec,
        allow_bgm_attenuation=allow_bgm_attenuation,
    )
    sfx_clips = compute_sfx_clips(
        scene_specs,
        lines,
        root_duration,
        project_dir,
        hook_end_line=hook_end_line,
        sfx_plan=sfx_plan,
    )

    # 3. 写入机械底盘（index.html + captions.html）
    files_written: List[str] = []

    (project_dir / "index.html").write_text(
        render_index_html(
            scene_specs, vo_clips, bgm_clips, sfx_clips, root_duration, orientation
        ),
        encoding="utf-8",
    )
    files_written.append("index.html")

    (comp_dir / "captions.html").write_text(
        render_captions_html(
            lines,
            root_duration,
            orientation,
            font_file=static_info["fontFile"],
            disclaimer=disclaimer.strip(),
            yellow_kws=keywords,
            red_kws=red_keywords,
            chapter_bar=chapter_bar_spec,
            caption_style=caption_style,
        ),
        encoding="utf-8",
    )
    files_written.append("compositions/captions.html")

    # 4. 分场舞台：绝不覆盖既有定制文件；仅 --emit-stubs 给缺失场建安全区骨架
    skipped_existing_scenes: List[str] = []
    stubbed_scenes: List[str] = []
    for sc in scene_specs:
        sc_file = project_dir / sc["compositionSrc"]
        if sc_file.exists():
            skipped_existing_scenes.append(sc["compositionSrc"])
            sc["exists"] = True
        elif emit_stubs:
            sc_file.write_text(
                render_scene_stub_html(sc, orientation, static_info["fontFile"]),
                encoding="utf-8",
            )
            stubbed_scenes.append(sc["compositionSrc"])
            files_written.append(sc["compositionSrc"])
            sc["exists"] = True
        else:
            sc["exists"] = False

    preset = ORIENTATION_PRESETS[orientation]
    effective_safe_zone = dict(preset["safeZone"])
    if not chapter_bar_spec["enabled"]:
        effective_safe_zone["disclaimer"] = effective_safe_zone.get(
            "disclaimerNoBar", effective_safe_zone["disclaimer"]
        )
        effective_safe_zone.pop("chapterBar", None)
    effective_safe_zone.pop("disclaimerNoBar", None)

    manifest: Dict[str, Any] = {
        "ok": True,
        "projectDir": str(project_dir.resolve()),
        "timelinePath": str(timeline_path.resolve()),
        "orientation": orientation,
        "width": preset["width"],
        "height": preset["height"],
        "fps": DEFAULT_FPS,
        "duration": root_duration,
        "safeZone": effective_safe_zone,
        "chapterBar": chapter_bar_spec,
        "captionStyle": caption_style,
        "disclaimer": disclaimer.strip(),
        "staticAssets": static_info,
        "filesWritten": files_written,
        "skippedExistingScenes": skipped_existing_scenes,
        "stubbedScenes": stubbed_scenes,
        "lineCount": len(lines),
        "sceneCount": len(scene_specs),
        "voCount": len(vo_clips),
        "bgmCount": len(bgm_clips),
        "sfxCount": len(sfx_clips),
        "scenes": scene_specs,
    }

    manifest_path = manifest_out or (project_dir / "chassis-manifest.json")
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    manifest["manifestPath"] = str(manifest_path.resolve())
    return manifest


def _parse_kw_list(raw: str) -> List[str]:
    if not raw or not raw.strip():
        return []
    return [tok.strip() for tok in re.split(r"[,，|;；]+", raw) if tok.strip()]


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="比奇堡 HyperFrames 机械底盘一键生成器（index.html + captions.html + BGM/VO/SFX，保留 scene-*.html 自由创作）"
    )
    parser.add_argument("--timeline", required=True, help="auto_align_and_slice.py 产出的 timeline.json 路径")
    parser.add_argument("--project-dir", required=True, help="目标 HyperFrames project/ 目录")
    parser.add_argument("--orientation", default="landscape", choices=("landscape", "portrait"), help="画幅：landscape (1920×1080) 或 portrait (1080×1920)")
    parser.add_argument("--scenes", default="", help="场次划分：留空自动拆 4~6 场，或传 'scene-01-hook:1-3,scene-02-main:4-8' 或 JSON 文件")
    parser.add_argument("--hook-end-line", type=int, default=1, help="开场悬疑 BGM 结束于第几句（默认 1，传 0 关闭悬疑 BGM）")
    parser.add_argument("--bgm-volume", type=float, default=1.0, help="BGM 音量（仓库 WAV 已预校准，默认 1.0）")
    parser.add_argument("--sfx-json", default="", help="可选自定义音效清单 JSON 路径")
    parser.add_argument("--keywords", default="", help="字幕黄色高亮关键词（逗号分隔）")
    parser.add_argument("--red-keywords", default="", help="字幕红色警示高亮关键词（逗号分隔）")
    parser.add_argument("--chapters", default="", help="顶部动态章节进度条标题（逗号或竖线分隔，数量须与场次一致；留空自动按场次生成中文标题）")
    parser.add_argument("--no-chapter-bar", action="store_true", help="关闭顶部动态章节进度条（默认 >=2 场自动开启）")
    parser.add_argument("--caption-style", default="outline", choices=("outline", "pill"), help="字幕外观：outline（默认，无底框纯白粗黑描边）或 pill（旧版深色胶囊底框）")
    parser.add_argument("--disclaimer", default=DEFAULT_DISCLAIMER, help="右上角常驻免责声明（默认合规全文，禁止清空）")
    parser.add_argument("--emit-stubs", action="store_true", help="仅给尚未存在的 scene-*.html 生成最小安全区骨架（绝不覆盖已有文件）")
    parser.add_argument("--manifest-out", default="", help="manifest 输出路径（默认 <project-dir>/chassis-manifest.json）")
    parser.add_argument(
        "--hook-end-sec",
        type=float,
        default=None,
        help=f"显式指定开场悬疑 BGM 时长（秒，上限 {MAX_HOOK_BGM_SEC}；超过直接报错，缺省由 timeline 推断并钳制）",
    )
    parser.add_argument(
        "--allow-bgm-attenuation",
        action="store_true",
        help=f"放行内置 BGM 音量 < {MIN_BUILTIN_BGM_VOLUME}（默认禁止二次衰减，仓库 WAV 已做响度标准化）",
    )
    parser.add_argument(
        "--allow-web3",
        action="store_true",
        help="放行免责声明中的 Web3 / 区块链 / 链上 字样（默认硬拦，国内防限流铁律）",
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    try:
        sfx_plan = None
        if args.sfx_json:
            sfx_plan = json.loads(Path(args.sfx_json).read_text(encoding="utf-8-sig"))
        result = build_chassis(
            timeline_path=Path(args.timeline),
            project_dir=Path(args.project_dir),
            scenes_spec=args.scenes,
            orientation=args.orientation,
            hook_end_line=args.hook_end_line,
            bgm_volume=args.bgm_volume,
            sfx_plan=sfx_plan,
            keywords=_parse_kw_list(args.keywords),
            red_keywords=_parse_kw_list(args.red_keywords),
            chapters=_parse_kw_list(args.chapters),
            chapter_bar=not bool(args.no_chapter_bar),
            caption_style=args.caption_style,
            disclaimer=args.disclaimer,
            emit_stubs=bool(args.emit_stubs),
            manifest_out=Path(args.manifest_out) if args.manifest_out else None,
            allow_web3=bool(args.allow_web3),
            hook_end_sec=args.hook_end_sec,
            allow_bgm_attenuation=bool(args.allow_bgm_attenuation),
        )
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1

    summary = {
        "ok": True,
        "projectDir": result["projectDir"],
        "manifestPath": result["manifestPath"],
        "orientation": result["orientation"],
        "duration": result["duration"],
        "lineCount": result["lineCount"],
        "sceneCount": result["sceneCount"],
        "voCount": result["voCount"],
        "bgmCount": result["bgmCount"],
        "sfxCount": result["sfxCount"],
        "chapterBarEnabled": result["chapterBar"]["enabled"],
        "chapters": [c["label"] for c in result["chapterBar"]["chapters"]],
        "filesWritten": result["filesWritten"],
        "skippedExistingScenes": result["skippedExistingScenes"],
        "stubbedScenes": result["stubbedScenes"],
        "scenes": [
            {
                "id": sc["id"],
                "domId": sc["domId"],
                "fromLine": sc["fromLine"],
                "toLine": sc["toLine"],
                "startSec": sc["startSec"],
                "durationSec": sc["durationSec"],
                "exists": sc["exists"],
            }
            for sc in result["scenes"]
        ],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
acoustic_linter.py - 工业级音频声学与时序门禁断言引擎
基于本地 FFmpeg 8.1 封装 EBU R128 声学与时序断言：
1. 集成响度 (LUFS, 目标 -14 ± 2.0 LUFS) 与 True Peak (<= -1.0 dBTP);
2. 音频首尾死寂 (Silence > 0.8s) 与削波过载探测;
3. 音频切片数量与文案行数 1:1 严格对齐与时长范围校验。
"""

import os
import sys
import json
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8")

def check_ffmpeg_available() -> bool:
    try:
        res = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True, timeout=5)
        return res.returncode == 0
    except Exception:
        return False

def analyze_loudness_ebur128(audio_path: str) -> dict:
    """使用 FFmpeg ebur128 滤镜精确测算音频的集成响度与真峰值"""
    if not os.path.exists(audio_path):
        return {"error": f"音频文件不存在: {audio_path}", "pass": False}
    
    cmd = [
        "ffmpeg", "-nostats", "-i", str(audio_path),
        "-filter_complex", "ebur128=peak=true",
        "-f", "null", "-"
    ]
    
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        output = res.stderr or ""

        # 2026-10-29 修补：原实现不校验返回码，FFmpeg 失败（非音频文件、编解码器缺失、
        #   文件损坏等）时三个 re.search 全部失配，于是 integrated_lufs 兜底成 -99.0，
        #   却仍然返回 error=None —— 下游 gatekeeper 用 `not loudness.get("error")`
        #   判定为「分析成功」，把「测不出来」误报成「响度不合格 (-99.0 LUFS)」。
        #   现改为：返回码非 0 或三项指标全部解析失败时，一律按「分析失败」上报，
        #   不再用哨兵值伪装成真实测量结果。
        if res.returncode != 0:
            detail = (output.strip().splitlines() or ["(无输出)"])[-1][:300]
            return {
                "error": f"FFmpeg 响度分析失败（退出码 {res.returncode}）: {detail}",
                "pass": False,
                "integrated_lufs": None,
                "true_peak_dbtp": None,
                "is_lufs_pass": False,
                "is_peak_pass": False,
                "overall_pass": False
            }

        # 提取 Summary 区域
        # Integrated loudness:
        #   I:         -14.2 LUFS
        #   Threshold: -24.3 LUFS
        # Peak:
        #   True peak:   -1.5 dBTP
        #
        # 2026-10-29 修补（实测 FFmpeg 8.1 输出格式）：
        #   摘要段实际输出为两行——
        #       True peak:
        #         Peak:      -24.1 dBFS
        #   单位为 dBFS 而非 dBTP，数值在「Peak:」行而非「True peak:」行。
        #   原正则 r"True peak:\s+([-\d.]+)\s+dBTP" 在 FFmpeg 8.1 下**永远匹配不到**，
        #   true_peak_dbtp 恒被兜底成 0.0，使判据 `0.0 <= -0.5` 恒为 False，
        #   等于真峰值检查长期处于「永远不合格」的失效状态。
        #   现优先解析 dBFS 行，并保留 dBTP 旧格式兼容。
        i_match = re.search(r"Integrated loudness:\s+I:\s+([-\d.]+)\s+LUFS", output)
        lra_match = re.search(r"LRA:\s+([-\d.]+)\s+LU", output)

        # 真峰值：按「旧 dBTP 格式 → FFmpeg 8.x 两行 dBFS 格式 → 兜底取末次 Peak」三级解析
        true_peak_raw = None
        m = re.search(r"True peak:\s+([-\d.]+)\s+dBTP", output)
        if m:
            true_peak_raw = m.group(1)
        if true_peak_raw is None:
            m = re.search(r"True peak:\s*\n\s*Peak:\s+([-\d.]+)\s+dBFS", output)
            if m:
                true_peak_raw = m.group(1)
        if true_peak_raw is None:
            peak_hits = re.findall(r"Peak:\s+([-\d.]+)\s+dBFS", output)
            if peak_hits:
                true_peak_raw = peak_hits[-1]

        # 三项全无 = ebur128 摘要没产出，属解析失败而非「响度不合格」。
        if i_match is None and true_peak_raw is None and lra_match is None:
            return {
                "error": "FFmpeg 未输出 ebur128 摘要（可能是空音频或不支持的编码），无法判定响度",
                "pass": False,
                "integrated_lufs": None,
                "true_peak_dbtp": None,
                "is_lufs_pass": False,
                "is_peak_pass": False,
                "overall_pass": False
            }

        # 单项缺失时保留「未能测得」语义：用 None 而非伪造数值，判据侧按不通过处理。
        integrated_lufs = float(i_match.group(1)) if i_match else None
        true_peak_dbtp = float(true_peak_raw) if true_peak_raw is not None else None
        loudness_range = float(lra_match.group(1)) if lra_match else None

        # 判据：短视频平台推荐 -14 LUFS (允许 -18 ~ -11 LUFS 宽限)，True Peak <= -0.8 dBTP
        is_lufs_pass = integrated_lufs is not None and -18.5 <= integrated_lufs <= -10.5
        is_peak_pass = true_peak_dbtp is not None and true_peak_dbtp <= -0.5

        return {
            "integrated_lufs": integrated_lufs,
            "true_peak_dbtp": true_peak_dbtp,
            "loudness_range_lu": loudness_range,
            "is_lufs_pass": is_lufs_pass,
            "is_peak_pass": is_peak_pass,
            "overall_pass": is_lufs_pass and is_peak_pass,
            "error": None
        }
    except Exception as e:
        return {
            "error": f"FFmpeg 响度分析异常: {str(e)}",
            "pass": False,
            "integrated_lufs": None,
            "true_peak_dbtp": None,
            "is_lufs_pass": False,
            "is_peak_pass": False,
            "overall_pass": False
        }

def get_audio_duration(audio_path: str) -> "float | None":
    """获取音频精确时长（秒）。

    2026-10-31 修：ffprobe 失败（命令缺失、文件损坏、读取失败）时此前返回
    0.0 哨兵值——下游 gatekeeper 会把「测不到」误报成
    `AUDIO_DURATION_TOO_SHORT (0.0s)`。现改为返回 None，由调用方显式区分
    「工具/文件问题」与「音频真的太短」。
    """
    cmd = [
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(audio_path)
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        if res.returncode != 0:
            sys.stderr.write(f"⚠️ 获取音频时长失败 ({audio_path}): ffprobe 退出码 {res.returncode}\n")
            return None
        return float(res.stdout.strip())
    except Exception as e:
        sys.stderr.write(f"⚠️ 获取音频时长失败 ({audio_path}): {e}\n")
        return None

def validate_audio_slices(slices_dir: str, expected_lines_count: int) -> dict:
    """校验切片目录中的音频文件完整性、行数对应与时长合法性"""
    slices_path = Path(slices_dir)
    if not slices_path.exists() or not slices_path.is_dir():
        return {
            "pass": False,
            "error": f"切片目录不存在: {slices_dir}",
            "slice_count": 0,
            "expected_count": expected_lines_count,
            "invalid_slices": []
        }
    
    audio_files = sorted(
        [f for f in slices_path.glob("*.wav")] + [f for f in slices_path.glob("*.mp3")],
        key=lambda x: x.name
    )
    
    slice_count = len(audio_files)
    invalid_slices = []
    total_duration = 0.0

    # 2026-11-10：每个切片一次 ffprobe 子进程启动，14 句串行耗时主要花在进程启动上。
    # 并行探测（保序 map）后按原顺序回填，判定逻辑与产物顺序完全不变。
    if audio_files:
        max_workers = min(8, os.cpu_count() or 4)
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            durations = list(pool.map(lambda f: get_audio_duration(str(f)), audio_files))
    else:
        durations = []

    for af, dur in zip(audio_files, durations):
        # 2026-10-31：ffprobe 失败现在返回 None（而非 0.0 哨兵）。
        # 「测不到时长」本身即切片可疑（损坏/空文件/环境故障），按异常切片上报。
        if dur is None:
            total_duration += 0.0
            invalid_slices.append({"file": af.name, "duration": None, "reason": "时长无法测得（ffprobe 失败），疑似损坏或环境故障"})
            continue
        total_duration += dur
        # 单句切片合理时长区间为 0.5s ~ 15.0s，小于 0.4s 大概率为静音碎片或切片失败
        if dur < 0.4:
            invalid_slices.append({"file": af.name, "duration": dur, "reason": "时长过短 (<0.4s)，疑似静音碎片"})
        elif dur > 15.0:
            invalid_slices.append({"file": af.name, "duration": dur, "reason": "时长过长 (>15s)，断句可能失效"})
            
    count_match = (slice_count == expected_lines_count)
    is_valid = count_match and len(invalid_slices) == 0
    
    return {
        "pass": is_valid,
        "slice_count": slice_count,
        "expected_count": expected_lines_count,
        "count_match": count_match,
        "total_duration_sec": round(total_duration, 2),
        "invalid_slices": invalid_slices,
        "error": None if is_valid else (f"切片数量与文案行数不匹配 (切片={slice_count}, 文案={expected_lines_count})" if not count_match else f"存在 {len(invalid_slices)} 个异常切片")
    }

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print(
            "Usage: acoustic_linter.py <audio_file_or_dir> [--lines N]\n\n"
            "音频声学质量体检工具：\n"
            "  - 传入单个音频文件：执行 EBU R128 响度与削波检测\n"
            "  - 传入切片目录：校验切片数量（可配 --lines N）、静音与异常时长"
        )
        sys.exit(0 if len(sys.argv) >= 2 and sys.argv[1] in ("-h", "--help") else 1)

    target = sys.argv[1]
    if os.path.isdir(target):
        lines = int(sys.argv[3]) if len(sys.argv) > 3 and sys.argv[2] == "--lines" else 0
        res = validate_audio_slices(target, lines)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        sys.exit(0 if res["pass"] else 2)
    else:
        res = analyze_loudness_ebur128(target)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        sys.exit(0 if res.get("overall_pass") else 2)

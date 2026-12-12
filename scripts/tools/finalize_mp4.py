#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""finalize_mp4.py — 成片交付封装清理与码率质检工具。

功能：
  1. 无损清除 MP4 容器中的渲染器与编码器元数据（`hyperframes_renderer`、`hyperframes_version`、`encoder` 等）并开启 `+faststart`；
  2. 用 ffprobe 实测成片码率与分辨率，当 1080P 码率过低（默认 < 2500 kbps）时给出明确告警，
     若指定 `--ensure-bitrate` 则自动以目标高清码率（默认 5000k，优先 h264_nvenc、失败回退 libx264）重编码保底。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

DEFAULT_MIN_KBPS = 2500
DEFAULT_TARGET_KBPS = 5000


def probe_mp4(path: Path) -> Dict[str, Any]:
    """用 ffprobe 读取 MP4 基础流参数、总码率与容器标签。"""
    if not path.exists():
        raise FileNotFoundError(f"输入视频不存在: {path}")
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise RuntimeError("未找到 ffprobe，请确认 FFmpeg 已加入 PATH")
    proc = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration,size,bit_rate:format_tags:stream=codec_type,codec_name,width,height,pix_fmt",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe 失败: {(proc.stderr or proc.stdout).strip()}")
    data = json.loads(proc.stdout or "{}")
    fmt = data.get("format") or {}
    streams = data.get("streams") or []
    v_stream = next((s for s in streams if s.get("codec_type") == "video"), {})
    bit_rate = int(float(fmt.get("bit_rate") or 0))
    return {
        "duration": round(float(fmt.get("duration") or 0.0), 3),
        "sizeBytes": int(fmt.get("size") or 0),
        "bitrateKbps": round(bit_rate / 1000.0, 1),
        "width": int(v_stream.get("width") or 0),
        "height": int(v_stream.get("height") or 0),
        "videoCodec": str(v_stream.get("codec_name") or ""),
        "pixFmt": str(v_stream.get("pix_fmt") or ""),
        "formatTags": dict(fmt.get("tags") or {}),
    }


def _run_ffmpeg(cmd: Sequence[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        list(cmd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
    )


def finalize_mp4(
    input_path: Path,
    output_path: Optional[Path] = None,
    *,
    in_place: bool = False,
    min_kbps: int = DEFAULT_MIN_KBPS,
    target_kbps: int = DEFAULT_TARGET_KBPS,
    ensure_bitrate: bool = False,
    use_gpu: bool = True,
) -> Dict[str, Any]:
    """清理 MP4 渲染器元数据并检查/保底码率。"""
    src = Path(input_path).resolve()
    if not src.exists():
        raise FileNotFoundError(f"输入视频不存在: {src}")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("未找到 ffmpeg，请确认 FFmpeg 已加入 PATH")

    if in_place:
        dst = src
        tmp_dst = src.with_name(f".{src.stem}.finalizing.mp4")
    else:
        if output_path is None:
            raise ValueError("非 --in-place 模式必须指定 --output")
        dst = Path(output_path).resolve()
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp_dst = dst

    before = probe_mp4(src)
    need_reencode = bool(ensure_bitrate and before["bitrateKbps"] < float(min_kbps))
    mode = "remux-clean"

    try:
        if need_reencode:
            mode = "reencode-nvenc" if use_gpu else "reencode-x264"
            base_common = [
                ffmpeg,
                "-y",
                "-i",
                str(src),
                "-map",
                "0:v:0",
                "-map",
                "0:a?",
                "-map_metadata",
                "-1",
                "-fflags",
                "+bitexact",
                "-flags:v",
                "+bitexact",
                "-flags:a",
                "+bitexact",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "copy",
                "-movflags",
                "+faststart",
            ]
            if use_gpu:
                cmd = [
                    *base_common[:-2],
                    "-c:v",
                    "h264_nvenc",
                    "-rc",
                    "vbr",
                    "-b:v",
                    f"{target_kbps}k",
                    "-maxrate",
                    f"{int(target_kbps * 1.5)}k",
                    "-bufsize",
                    f"{int(target_kbps * 2)}k",
                    "-movflags",
                    "+faststart",
                    str(tmp_dst),
                ]
                proc = _run_ffmpeg(cmd)
                if proc.returncode != 0:
                    mode = "reencode-x264-fallback"
                    proc = _run_ffmpeg(
                        [
                            *base_common[:-2],
                            "-c:v",
                            "libx264",
                            "-preset",
                            "medium",
                            "-b:v",
                            f"{target_kbps}k",
                            "-minrate",
                            f"{min_kbps}k",
                            "-maxrate",
                            f"{int(target_kbps * 1.5)}k",
                            "-bufsize",
                            f"{int(target_kbps * 2)}k",
                            "-movflags",
                            "+faststart",
                            str(tmp_dst),
                        ]
                    )
            else:
                proc = _run_ffmpeg(
                    [
                        *base_common[:-2],
                        "-c:v",
                        "libx264",
                        "-preset",
                        "medium",
                        "-b:v",
                        f"{target_kbps}k",
                        "-minrate",
                        f"{min_kbps}k",
                        "-maxrate",
                        f"{int(target_kbps * 1.5)}k",
                        "-bufsize",
                        f"{int(target_kbps * 2)}k",
                        "-movflags",
                        "+faststart",
                        str(tmp_dst),
                    ]
                )
        else:
            cmd = [
                ffmpeg,
                "-y",
                "-i",
                str(src),
                "-map",
                "0",
                "-c",
                "copy",
                "-map_metadata",
                "-1",
                "-fflags",
                "+bitexact",
                "-movflags",
                "+faststart",
                str(tmp_dst),
            ]
            proc = _run_ffmpeg(cmd)

        if proc.returncode != 0 or not tmp_dst.exists() or tmp_dst.stat().st_size == 0:
            raise RuntimeError(f"ffmpeg 封装失败 ({mode}): {(proc.stderr or proc.stdout).strip()}")

        if in_place:
            os.replace(tmp_dst, dst)
    finally:
        if in_place and tmp_dst.exists() and tmp_dst != dst:
            try:
                tmp_dst.unlink()
            except OSError:
                pass

    after = probe_mp4(dst)
    removed_tags = sorted(set(before["formatTags"].keys()) - set(after["formatTags"].keys()))
    low_bitrate_warning = after["bitrateKbps"] < float(min_kbps)
    return {
        "ok": True,
        "output": str(dst),
        "mode": mode,
        "removedTags": removed_tags,
        "remainingTags": after["formatTags"],
        "beforeBitrateKbps": before["bitrateKbps"],
        "afterBitrateKbps": after["bitrateKbps"],
        "width": after["width"],
        "height": after["height"],
        "duration": after["duration"],
        "lowBitrateWarning": low_bitrate_warning,
    }


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="成片交付封装清理（去渲染器元数据 + faststart + 码率质检）")
    ap.add_argument("--input", required=True, help="输入 MP4 路径")
    ap.add_argument("--output", default="", help="输出 MP4 路径（与 --in-place 二选一）")
    ap.add_argument("--in-place", action="store_true", help="原地原子替换输出文件")
    ap.add_argument("--min-kbps", type=int, default=DEFAULT_MIN_KBPS, help="1080P 最低建议码率阈值（默认 2500）")
    ap.add_argument("--target-kbps", type=int, default=DEFAULT_TARGET_KBPS, help="--ensure-bitrate 触发时的目标码率（默认 5000）")
    ap.add_argument("--ensure-bitrate", action="store_true", help="码率低于 --min-kbps 时自动按目标码率重编码保底")
    ap.add_argument("--no-gpu", action="store_true", help="重编码时禁用 NVENC，改用 libx264")
    return ap.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    try:
        res = finalize_mp4(
            Path(args.input),
            Path(args.output) if args.output else None,
            in_place=bool(args.in_place),
            min_kbps=args.min_kbps,
            target_kbps=args.target_kbps,
            ensure_bitrate=bool(args.ensure_bitrate),
            use_gpu=not bool(args.no_gpu),
        )
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

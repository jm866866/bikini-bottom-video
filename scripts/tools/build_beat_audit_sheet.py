#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""build_beat_audit_sheet.py — 全句图文对照审片拼版生成器（100% 逐句覆盖，堵死 11 帧漏审盲区）

支持双模式：
  1. --mode preflight（压片前秒级预审，<1s 无需起浏览器）：
     读取 storyboard.json + timeline.json，把每一句旁白原文印在上方，下方直接贴出该句选中的真实贴纸/背景/模式与新旧资产标牌
     （[SCENE-HD] / [LEGACY] / [LEGACY-RISK] / [TEXT]），在花 2 分钟 GPU 渲染前一眼查出跑题、换装与错配表情。
  2. --mode video（压片后成片全量验收）：
     读取 video.mp4 + timeline.json，严格按每一句的中心时刻（startSec + durationSec * 0.55）100% 抽帧，
     并把该句旁白原文直接印在每一格上方，彻底杜绝等距 11 帧漏掉 2~4 秒快切镜头的盲区。

用法示例：
  # 压片前预审
  python scripts/tools/build_beat_audit_sheet.py --mode preflight \
    --storyboard "output/2026-12-07-选题/storyboard.json" \
    --timeline "output/2026-12-07-选题/timeline.json" \
    --out "output/2026-12-07-选题/verify/preflight_audit_sheet.jpg"

  # 压片后成片逐句核验
  python scripts/tools/build_beat_audit_sheet.py --mode video \
    --video "output/2026-12-07-选题/video.mp4" \
    --timeline "output/2026-12-07-选题/timeline.json" \
    --out "output/2026-12-07-选题/verify/beat_audit_sheet.jpg"
"""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw, ImageFont

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

TOOLS_DIR = Path(__file__).resolve().parent
ROOT_DIR = TOOLS_DIR.parent.parent

LEGACY_COSTUME_RISK_FILES = {
    "sandy_cheeks_explaining_discovery.png",
}


def _load_cjk_font(size: int = 16) -> ImageFont.FreeTypeFont:
    for p in (
        str(ROOT_DIR / "assets" / "fonts" / "font_0.woff2"),
        str(ROOT_DIR / "assets" / "fonts" / "NotoSansCJK-Bold.ttc"),
        r"C:\Windows\Fonts\msyhbd.ttc",
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/System/Library/Fonts/PingFang.ttc",
        "/Library/Fonts/Songti.ttc",
    ):
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except OSError:
                continue
    return ImageFont.load_default()


def _wrap_text(text: str, max_chars: int = 24, max_lines: int = 2) -> List[str]:
    clean = " ".join(str(text or "").split())
    if not clean:
        return [""]
    lines: List[str] = []
    cur = clean
    while cur and len(lines) < max_lines:
        if len(cur) <= max_chars or len(lines) == max_lines - 1:
            if len(cur) > max_chars:
                lines.append(cur[: max_chars - 1] + "…")
            else:
                lines.append(cur)
            break
        lines.append(cur[:max_chars])
        cur = cur[max_chars:]
    return lines


def _load_timeline(timeline_path: Path) -> List[Dict[str, Any]]:
    raw = json.loads(timeline_path.read_text(encoding="utf-8-sig"))
    rows = raw.get("scenes") if isinstance(raw, dict) else raw
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"timeline.json 为空或格式非法: {timeline_path}")
    out: List[Dict[str, Any]] = []
    for pos, r in enumerate(rows, start=1):
        out.append({
            "index": int(r.get("index") or pos),
            "narration": str(r.get("narration") or r.get("text") or "").strip(),
            "startSec": float(r["startSec"]),
            "durationSec": float(r["durationSec"]),
        })
    out.sort(key=lambda x: x["index"])
    return out


def _resolve_asset(ref: str, root_dir: Path = ROOT_DIR) -> Optional[Path]:
    if not ref:
        return None
    p = Path(ref)
    cands = [p] if p.is_absolute() else [root_dir / ref, root_dir / "assets" / "bikini-bottom" / ref]
    for c in cands:
        if c.exists() and c.is_file():
            return c
    return None


def _classify_asset_tier(ref: str) -> Tuple[str, Tuple[int, int, int]]:
    norm = ref.replace("\\", "/").lower()
    if not norm:
        return "TEXT", (148, 163, 184)
    if any(norm.endswith(f) for f in LEGACY_COSTUME_RISK_FILES):
        return "LEGACY-RISK", (239, 68, 68)
    if "props/scene_stickers/" in norm:
        return "SCENE-HD", (34, 197, 94)
    return "LEGACY", (245, 158, 11)


def _paste_contain(canvas: Image.Image, img_path: Path, box: Tuple[int, int, int, int]) -> None:
    x0, y0, x1, y1 = box
    bw, bh = max(1, x1 - x0), max(1, y1 - y0)
    try:
        im = Image.open(img_path).convert("RGBA")
        ratio = min(bw / max(1, im.width), bh / max(1, im.height))
        nw, nh = max(1, int(round(im.width * ratio))), max(1, int(round(im.height * ratio)))
        resized = im.resize((nw, nh), Image.LANCZOS)
        ox = x0 + (bw - nw) // 2
        oy = y0 + (bh - nh) // 2
        canvas.paste(resized, (ox, oy), resized)
    except Exception:
        pass


def _paste_cover(canvas: Image.Image, img_path: Path, box: Tuple[int, int, int, int]) -> None:
    x0, y0, x1, y1 = box
    bw, bh = max(1, x1 - x0), max(1, y1 - y0)
    try:
        im = Image.open(img_path).convert("RGB")
        ratio = max(bw / max(1, im.width), bh / max(1, im.height))
        nw, nh = max(1, int(round(im.width * ratio))), max(1, int(round(im.height * ratio)))
        resized = im.resize((nw, nh), Image.LANCZOS)
        cx, cy = (nw - bw) // 2, (nh - bh) // 2
        cropped = resized.crop((cx, cy, cx + bw, cy + bh))
        canvas.paste(cropped, (x0, y0))
    except Exception:
        pass


def _map_lines_to_beats(sb: Dict[str, Any]) -> Dict[int, Tuple[Dict[str, Any], Dict[str, Any]]]:
    mapping: Dict[int, Tuple[Dict[str, Any], Dict[str, Any]]] = {}
    for sc in sb.get("scenes") or []:
        for beat in sc.get("beats") or []:
            f_i = beat.get("fromLine", beat.get("line"))
            t_i = beat.get("toLine", f_i)
            if f_i is None:
                continue
            for idx in range(int(f_i), int(t_i) + 1):
                mapping[idx] = (sc, beat)
    return mapping


def build_preflight_audit_sheet(
    *,
    storyboard_path: Path,
    timeline_path: Path,
    out_path: Path,
    cols: int = 4,
    root_dir: Path = ROOT_DIR,
) -> Dict[str, Any]:
    """压片前秒级全句图文对照预审拼版：每句 1 格，上方台词 + 下方真实素材/模式预览。"""
    sb = json.loads(storyboard_path.read_text(encoding="utf-8-sig"))
    lines = _load_timeline(timeline_path)
    by_line = _map_lines_to_beats(sb)

    tile_w = 480
    header_h = 74
    img_h = 250
    cell_h = header_h + img_h
    pad = 8
    rows = max(1, math.ceil(len(lines) / cols))
    sheet_w = pad + cols * (tile_w + pad)
    sheet_h = pad + rows * (cell_h + pad)

    sheet = Image.new("RGB", (sheet_w, sheet_h), (15, 23, 42))
    draw = ImageDraw.Draw(sheet)
    badge_font = _load_cjk_font(14)
    text_font = _load_cjk_font(16)
    big_font = _load_cjk_font(20)

    missing_lines: List[int] = []
    tier_counts: Dict[str, int] = {}

    for pos, ln in enumerate(lines):
        idx = ln["index"]
        r_i, c_i = divmod(pos, cols)
        x0 = pad + c_i * (tile_w + pad)
        y0 = pad + r_i * (cell_h + pad)

        sc, beat = by_line.get(idx, ({}, {}))
        if not beat:
            missing_lines.append(idx)
        mode = str(beat.get("mode") or "UNMAPPED")
        bg_ref = str(sc.get("background") or "").strip()

        # 主资产与等级标签
        assets_used: List[str] = []
        if beat.get("asset"):
            assets_used.append(str(beat["asset"]))
        if beat.get("glowAsset"):
            assets_used.append(str(beat["glowAsset"]))
        for side in ("left", "right"):
            sub = beat.get(side)
            if isinstance(sub, dict) and sub.get("asset"):
                assets_used.append(str(sub["asset"]))
        cprop = beat.get("centerProp") if beat.get("centerProp") is not None else beat.get("center")
        if isinstance(cprop, str) and cprop.strip():
            assets_used.append(cprop.strip())
        elif isinstance(cprop, dict) and cprop.get("asset"):
            assets_used.append(str(cprop["asset"]))
        if mode == "stage_group" and isinstance(beat.get("items"), list):
            for it in beat["items"]:
                if isinstance(it, dict) and it.get("asset"):
                    assets_used.append(str(it["asset"]))

        primary_tier, tier_color = _classify_asset_tier(assets_used[0] if assets_used else "")
        if any(_classify_asset_tier(a)[0] == "LEGACY-RISK" for a in assets_used):
            primary_tier, tier_color = "LEGACY-RISK", (239, 68, 68)
        tier_counts[primary_tier] = tier_counts.get(primary_tier, 0) + 1

        # 顶部台词栏
        draw.rectangle([x0, y0, x0 + tile_w, y0 + header_h], fill=(22, 32, 50), outline=(51, 65, 85), width=1)
        draw.rectangle([x0 + 6, y0 + 6, x0 + 60, y0 + 26], fill=(255, 230, 0))
        draw.text((x0 + 12, y0 + 8), f"L{idx:02d}", fill=(15, 23, 42), font=badge_font)

        mode_box_w = min(130, max(78, len(mode) * 9 + 14))
        draw.rectangle([x0 + 66, y0 + 6, x0 + 66 + mode_box_w, y0 + 26], fill=(30, 41, 59), outline=(100, 116, 139))
        draw.text((x0 + 72, y0 + 8), mode, fill=(226, 232, 240), font=badge_font)

        tier_x = x0 + 66 + mode_box_w + 6
        tier_w = len(primary_tier) * 9 + 16
        draw.rectangle([tier_x, y0 + 6, tier_x + tier_w, y0 + 26], fill=tier_color)
        draw.text((tier_x + 7, y0 + 8), primary_tier, fill=(10, 15, 25), font=badge_font)

        wrapped = _wrap_text(ln["narration"], max_chars=27, max_lines=2)
        for li, wline in enumerate(wrapped):
            draw.text((x0 + 8, y0 + 30 + li * 20), wline, fill=(248, 250, 252), font=text_font)

        # 下方画面预览框
        img_y0 = y0 + header_h
        img_box = (x0, img_y0, x0 + tile_w, img_y0 + img_h)
        if mode in ("black_hook", "blackboard") or str(beat.get("backdrop") or "") == "black_glow":
            draw.rectangle(img_box, fill=(8, 10, 14))
        elif bg_ref and _resolve_asset(bg_ref, root_dir):
            _paste_cover(sheet, _resolve_asset(bg_ref, root_dir), img_box)
        else:
            draw.rectangle(img_box, fill=(110, 195, 224))

        if mode == "center_sticker" and assets_used:
            p = _resolve_asset(assets_used[0], root_dir)
            if p:
                _paste_contain(sheet, p, (x0 + 40, img_y0 + 14, x0 + tile_w - 40, img_y0 + img_h - 14))
            extra = str(beat.get("bubble") or beat.get("badge") or "").strip()
            if extra:
                draw.rectangle([x0 + tile_w - 170, img_y0 + 10, x0 + tile_w - 10, img_y0 + 38], fill=(255, 255, 255), outline=(15, 23, 42), width=2)
                draw.text((x0 + tile_w - 162, img_y0 + 14), extra[:10], fill=(15, 23, 42), font=badge_font)
        elif mode == "dual_interact":
            left_p = _resolve_asset(str((beat.get("left") or {}).get("asset") or ""), root_dir)
            right_p = _resolve_asset(str((beat.get("right") or {}).get("asset") or ""), root_dir)
            cprop_raw = beat.get("centerProp") if beat.get("centerProp") is not None else beat.get("center")
            cprop_ref = cprop_raw if isinstance(cprop_raw, str) else (cprop_raw.get("asset") if isinstance(cprop_raw, dict) else "")
            center_p = _resolve_asset(str(cprop_ref or ""), root_dir)
            if center_p:
                if left_p:
                    _paste_contain(sheet, left_p, (x0 + 8, img_y0 + 24, x0 + tile_w // 3, img_y0 + img_h - 12))
                _paste_contain(sheet, center_p, (x0 + tile_w // 3 + 4, img_y0 + 44, x0 + 2 * tile_w // 3 - 4, img_y0 + img_h - 24))
                if right_p:
                    _paste_contain(sheet, right_p, (x0 + 2 * tile_w // 3, img_y0 + 24, x0 + tile_w - 8, img_y0 + img_h - 12))
            else:
                if left_p:
                    _paste_contain(sheet, left_p, (x0 + 12, img_y0 + 28, x0 + tile_w // 2 - 22, img_y0 + img_h - 12))
                if right_p:
                    _paste_contain(sheet, right_p, (x0 + tile_w // 2 + 22, img_y0 + 28, x0 + tile_w - 12, img_y0 + img_h - 12))
                arr = str(beat.get("arrow") or "right")
                draw.rectangle([x0 + tile_w // 2 - 24, img_y0 + img_h // 2 - 14, x0 + tile_w // 2 + 24, img_y0 + img_h // 2 + 14], fill=(15, 23, 42))
                draw.text((x0 + tile_w // 2 - 18, img_y0 + img_h // 2 - 9), arr[:5].upper(), fill=(255, 230, 0), font=badge_font)
        elif mode == "stage_group":
            raw_items = beat.get("items") if isinstance(beat.get("items"), list) else []
            n_it = max(1, len(raw_items))
            slot_w = max(40, (tile_w - 16) // n_it)
            for s_i, it in enumerate(raw_items):
                it_p = _resolve_asset(str((it or {}).get("asset") or ""), root_dir) if isinstance(it, dict) else None
                if it_p:
                    sx0 = x0 + 8 + s_i * slot_w
                    _paste_contain(sheet, it_p, (sx0, img_y0 + 22, sx0 + slot_w - 4, img_y0 + img_h - 12))
        elif mode == "coin_rain":
            p = _resolve_asset(assets_used[0], root_dir) if assets_used else None
            if p:
                for k in range(5):
                    px = x0 + 30 + k * 85
                    py = img_y0 + 30 + (k % 2) * 70
                    _paste_contain(sheet, p, (px, py, px + 70, py + 70))
            draw.rectangle([x0 + 10, img_y0 + img_h - 32, x0 + 180, img_y0 + img_h - 6], fill=(180, 83, 9))
            draw.text((x0 + 16, img_y0 + img_h - 28), "COIN_RAIN 道具雨", fill=(255, 255, 255), font=badge_font)
        elif mode in ("blur_impact", "black_hook", "blackboard"):
            if beat.get("glowAsset"):
                gp = _resolve_asset(str(beat["glowAsset"]), root_dir)
                if gp:
                    _paste_contain(sheet, gp, (x0 + 140, img_y0 + 35, x0 + tile_w - 140, img_y0 + img_h - 35))
            lines_txt = beat.get("lines") or beat.get("quotes") or beat.get("points") or [beat.get("text") or ""]
            preview_s = " / ".join(str(x) for x in lines_txt if str(x).strip())[:16]
            draw.rectangle([x0 + 24, img_y0 + img_h // 2 - 24, x0 + tile_w - 24, img_y0 + img_h // 2 + 24], fill=(10, 14, 24))
            color = (255, 90, 80) if mode == "black_hook" else (255, 255, 255)
            draw.text((x0 + 34, img_y0 + img_h // 2 - 12), preview_s, fill=color, font=big_font)
        elif mode == "chart_line":
            draw.line([(x0 + 60, img_y0 + 200), (x0 + 190, img_y0 + 140), (x0 + 300, img_y0 + 160), (x0 + 420, img_y0 + 50)], fill=(255, 45, 32), width=8)

        draw.rectangle(img_box, outline=(71, 85, 105), width=1)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, format="JPEG", quality=88)
    return {
        "ok": len(missing_lines) == 0,
        "mode": "preflight",
        "lineCount": len(lines),
        "missingLines": missing_lines,
        "tierCounts": tier_counts,
        "sheetPath": str(out_path.resolve()),
        "dimensions": [sheet_w, sheet_h],
    }


def build_video_audit_sheet(
    *,
    video_path: Path,
    timeline_path: Path,
    out_path: Path,
    cols: int = 4,
    sample_ratio: float = 0.55,
) -> Dict[str, Any]:
    """压片后成片 100% 逐句抽帧对照拼版：每句中心点抽 1 帧 + 上方印完整中文旁白。"""
    if not video_path.exists():
        raise FileNotFoundError(f"视频文件不存在: {video_path}")
    lines = _load_timeline(timeline_path)

    tile_w = 480
    header_h = 68
    img_h = 270
    cell_h = header_h + img_h
    pad = 8
    rows = max(1, math.ceil(len(lines) / cols))
    sheet_w = pad + cols * (tile_w + pad)
    sheet_h = pad + rows * (cell_h + pad)

    sheet = Image.new("RGB", (sheet_w, sheet_h), (15, 23, 42))
    draw = ImageDraw.Draw(sheet)
    badge_font = _load_cjk_font(14)
    text_font = _load_cjk_font(16)

    samples: List[Dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as td:
        for pos, ln in enumerate(lines):
            idx = ln["index"]
            t = round(ln["startSec"] + ln["durationSec"] * sample_ratio, 2)
            fp = Path(td) / f"line_{idx:03d}.png"
            proc = subprocess.run(
                [
                    "ffmpeg", "-y", "-ss", f"{t:.2f}", "-i", str(video_path),
                    "-frames:v", "1", "-vf", f"scale={tile_w}:{img_h}:force_original_aspect_ratio=decrease,pad={tile_w}:{img_h}:(ow-iw)/2:(oh-ih)/2:black",
                    str(fp),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if proc.returncode != 0 or not fp.exists():
                raise RuntimeError(f"ffmpeg 抽取第 {idx} 句 ({t}s) 失败: {proc.stderr[-200:]}")

            r_i, c_i = divmod(pos, cols)
            x0 = pad + c_i * (tile_w + pad)
            y0 = pad + r_i * (cell_h + pad)

            draw.rectangle([x0, y0, x0 + tile_w, y0 + header_h], fill=(22, 32, 50), outline=(51, 65, 85), width=1)
            draw.rectangle([x0 + 6, y0 + 6, x0 + 118, y0 + 25], fill=(255, 230, 0))
            draw.text((x0 + 10, y0 + 7), f"L{idx:02d}  t={t:.1f}s", fill=(15, 23, 42), font=badge_font)

            wrapped = _wrap_text(ln["narration"], max_chars=27, max_lines=2)
            for li, wline in enumerate(wrapped):
                draw.text((x0 + 8, y0 + 28 + li * 19), wline, fill=(248, 250, 252), font=text_font)

            im = Image.open(fp).convert("RGB")
            sheet.paste(im, (x0, y0 + header_h))
            draw.rectangle([x0, y0 + header_h, x0 + tile_w, y0 + cell_h], outline=(71, 85, 105), width=1)
            samples.append({"line": idx, "t": t, "narration": ln["narration"]})

    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, format="JPEG", quality=88)
    return {
        "ok": True,
        "mode": "video",
        "lineCount": len(lines),
        "sheetPath": str(out_path.resolve()),
        "dimensions": [sheet_w, sheet_h],
        "samples": samples,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="全句图文对照审片拼版生成器（100% 覆盖每一句）")
    ap.add_argument("--mode", choices=("preflight", "video"), required=True, help="preflight=压片前秒级预审 | video=成片逐句抽帧核验")
    ap.add_argument("--timeline", required=True, help="timeline.json 路径")
    ap.add_argument("--storyboard", default="", help="preflight 模式必填：storyboard.json 路径")
    ap.add_argument("--video", default="", help="video 模式必填：video.mp4 路径")
    ap.add_argument("--out", required=True, help="输出审片拼版 JPG 路径")
    ap.add_argument("--cols", type=int, default=4, help="每行列数（默认 4）")
    args = ap.parse_args(argv)

    if args.mode == "preflight":
        if not args.storyboard:
            ap.error("--mode preflight 需要提供 --storyboard")
        res = build_preflight_audit_sheet(
            storyboard_path=Path(args.storyboard),
            timeline_path=Path(args.timeline),
            out_path=Path(args.out),
            cols=max(1, args.cols),
        )
    else:
        if not args.video:
            ap.error("--mode video 需要提供 --video")
        res = build_video_audit_sheet(
            video_path=Path(args.video),
            timeline_path=Path(args.timeline),
            out_path=Path(args.out),
            cols=max(1, args.cols),
        )

    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())

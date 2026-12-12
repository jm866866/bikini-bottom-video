#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sticker_ingest.py — 缺失道具贴纸的裁切、透明边缘质检与入库工具

借鉴 pixel-gif-sticker-pack 的「多物件透明贴纸板 + 浅/深底边缘复核 + 工程排字」规范：
  1. 扫描分镜 JSON / 画面方案.json 缺失道具清单（--scan-missing），并生成统一生图提示词；
  2. 接收单张 PNG 或贴纸板网格图（--grid 2x2 / 1x4 / 4x4），按格切分；
  3. 对每张贴纸执行「边缘连通域洪泛抠底 + 去白雾修边 + 主体居中留白」（保留内部高光与白色刀模边）；
  4. 自动校验透明通道有效性，并导出「奶油浅底 + 深海军蓝底」双底色边缘检查图；
  5. 落盘 RGBA PNG 至 props/generated/prop_<slug>.png 并注册到 assets_manifest.json 与语义目录。
"""

import argparse
import hashlib
import json
import os
import re
import sys
from collections import deque
from pathlib import Path
from typing import Optional

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8")

TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.abspath(os.path.join(TOOLS_DIR, "..", ".."))
sys.path.insert(0, TOOLS_DIR)

import numpy as np
from PIL import Image, ImageDraw, ImageFont

# 独立资产库路径（2026-11-19 迁移至工作区一级 assets/ 目录，彻底解耦旧 Remotion 工程）
PUBLIC_DIR = ROOT_DIR
ASSETS_DIR = os.path.join(ROOT_DIR, "assets", "bikini-bottom")
MANIFEST_PATH = os.path.join(ASSETS_DIR, "assets_manifest.json")
CATALOG_PATH = os.path.join(ROOT_DIR, "scripts", "config", "assets_semantic_catalog.json")
GENERATED_DIR = os.path.join(ASSETS_DIR, "props", "generated")
GENERATED_REL_PREFIX = "assets/bikini-bottom/props/generated/"
SCENE_STICKER_DIR = os.path.join(ASSETS_DIR, "props", "scene_stickers")
SCENE_STICKER_REL_PREFIX = "assets/bikini-bottom/props/scene_stickers/"
CANVAS = 512
SCENE_CANVAS = 1024


def keyword_to_slug(keyword: str) -> str:
    """中文关键词 -> 稳定的 ASCII slug。"""
    cleaned = re.sub(r"[^\w\u4e00-\u9fff]+", "", (keyword or "").strip())
    if not cleaned:
        return ""
    digest = hashlib.md5(cleaned.encode("utf-8")).hexdigest()[:8]
    ascii_part = re.sub(r"[^a-z0-9]+", "_", cleaned.lower()).strip("_")
    return f"{ascii_part}_{digest}" if ascii_part else digest


def existing_for_keyword(keyword: str, asset_type: str = "prop"):
    """若该关键词此前已入库，返回 (prop_id, rel_path)；否则 (None, None)。"""
    slug = keyword_to_slug(keyword)
    if not slug:
        return None, None
    if asset_type == "scene":
        prop_id = f"scene_sticker_{slug}"
        rel = f"{SCENE_STICKER_REL_PREFIX}scene_{slug}.png"
    else:
        prop_id = f"generated_prop_{slug}"
        rel = f"{GENERATED_REL_PREFIX}prop_{slug}.png"
    full = os.path.join(PUBLIC_DIR, rel.replace("/", os.sep))
    if os.path.exists(full):
        return prop_id, rel
    return None, None


def build_prop_prompt(keyword: str) -> str:
    """构造带比奇堡海底卡通视觉锚点的单物件贴纸生图提示词（无白刀模边，直接融入亮色海底舞台）。"""
    return (
        "SpongeBob Bikini Bottom underwater cartoon illustration style, single {kw} object "
        "reimagined as a whimsical nautical seabed cartoon prop, bright sea-teal, coral-orange, "
        "and sandy-yellow cel-shaded palette, playful nautical accents, thick hand-drawn black ink outline, "
        "no white die-cut border, centered, flat vivid 2D illustration, "
        "not realistic modern product, pure solid #FFFFFF white background, "
        "no drop shadow, no text, no numbers, no watermark, full object visible, 1:1"
    ).format(kw=keyword)


def build_scene_sticker_prompt(scene_desc: str) -> str:
    """构造比奇堡「完整剧情情景贴纸」生图提示词（居中演出级，1024px 无白边、无底影、无文字）。"""
    return (
        "SpongeBob Bikini Bottom 2D cartoon storybook scene vignette on pure solid #FFFFFF white background: "
        "{desc}. Vivid saturated classic Bikini Bottom cel-shaded colors, expressive cartoon acting, "
        "clean thick hand-drawn black ink outlines, NO white die-cut sticker border, NO background scenery, "
        "NO ground shadow, NO text, NO letters, NO numbers, NO speech bubbles, NO watermark. "
        "Full subject completely unclipped with generous pure white margin all around."
    ).format(desc=scene_desc)


def build_scene_sheet_prompt(scene_descs: list[str], grid: str = "auto") -> str:
    """构造 2×2（4 格 1:1 方图）或 2×3（6 格 3:2 横图，2 行×3 列）比奇堡情景贴纸板生图提示词。"""
    cleaned = [d.strip() for d in scene_descs if (d or "").strip()]
    if len(cleaned) == 1:
        return build_scene_sticker_prompt(cleaned[0])
    n = len(cleaned)
    numbered = "; ".join(f"({i + 1}) {d}" for i, d in enumerate(cleaned))

    g = (grid or "auto").strip().lower()
    if g in ("3x2", "3x2-landscape", "2x3", "2x3-landscape"):
        layout = "2-row by 3-column (6-cell) 3:2 landscape grid"
        aspect_hint = "3:2 landscape canvas"
    elif g == "2x2":
        layout = "2x2 (4-cell) 1:1 square grid"
        aspect_hint = "1:1 square canvas"
    else:
        if n <= 4:
            layout = "2x2 grid"
            aspect_hint = "1:1 square canvas"
        elif n <= 6:
            layout = "2-row by 3-column (6-cell) 3:2 landscape grid"
            aspect_hint = "3:2 landscape canvas"
        else:
            layout = f"clean non-overlapping {n}-panel grid"
            aspect_hint = "wide canvas"

    return (
        f"SpongeBob Bikini Bottom 2D cartoon scene sticker sheet on a {aspect_hint}, "
        f"arranged in a {layout} "
        f"with wide pure white margins between cells and NO grid lines or borders "
        f"(left-to-right, top-to-bottom): {numbered}. "
        f"Vivid saturated Bikini Bottom cel-shaded cartoon style, thick hand-drawn black ink outlines, "
        f"NO white die-cut sticker border, NO background scenery, NO shadows, NO checkerboard, "
        f"strictly NO text, NO numbers, NO speech bubbles, NO watermark. "
        f"Pure solid #FFFFFF white background, every scene 100% unclipped inside its own cell."
    )


def _atomic_json(path: str, obj: dict):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def _register(
    prop_id: str,
    rel_path: str,
    keyword: str,
    *,
    tags_zh: Optional[list] = None,
    placement: str = "right",
    scale: float = 0.85,
    category: str = "generated",
):
    """把新贴纸资产写进 assets_manifest.json 与 assets_semantic_catalog.json。"""
    if os.path.exists(MANIFEST_PATH):
        with open(MANIFEST_PATH, "r", encoding="utf-8") as f:
            manifest = json.load(f)
    else:
        manifest = {"characters": {}, "props": {}, "backgrounds": {}}
    manifest.setdefault("props", {})[prop_id] = rel_path
    _atomic_json(MANIFEST_PATH, manifest)

    if os.path.exists(CATALOG_PATH):
        with open(CATALOG_PATH, "r", encoding="utf-8") as f:
            catalog = json.load(f)
    else:
        return
    merged_tags = []
    for t in [keyword, *(tags_zh or [])]:
        t = (t or "").strip()
        if t and t not in merged_tags:
            merged_tags.append(t)

    props = catalog.setdefault("props", {})
    entry_key = keyword
    if entry_key in props:
        if prop_id not in props[entry_key]["ids"]:
            props[entry_key]["ids"].append(prop_id)
        existing_tags = props[entry_key].setdefault("tags_zh", [])
        for t in merged_tags:
            if t not in existing_tags:
                existing_tags.append(t)
        props[entry_key]["placement"] = placement
        props[entry_key]["scale"] = scale
    else:
        props[entry_key] = {
            "name_zh": keyword,
            "tags_zh": merged_tags,
            "ids": [prop_id],
            "placement": placement,
            "scale": scale,
            "tier": "exact",
            "category": category,
            "autoHealed": True,
        }
    catalog.setdefault("prop_index", {})[prop_id] = {
        "category": category,
        "assetPath": rel_path,
        "name_zh": keyword,
        "tags_zh": merged_tags,
        "placement": placement,
        "scale": scale,
        "tier": "exact",
        "blacklisted": False,
    }
    concrete = catalog.setdefault("concrete_index", {})
    for t in merged_tags:
        concrete.setdefault(t, [])
        if entry_key not in concrete[t]:
            concrete[t].append(entry_key)
    catalog["concrete_index"] = {
        k: concrete[k] for k in sorted(concrete, key=lambda t: (-len(t), t))
    }
    catalog.setdefault("counts", {})["props_semantic"] = len(props)
    catalog["counts"]["props_index"] = len(catalog["prop_index"])
    _atomic_json(CATALOG_PATH, catalog)

INSPECT_DEFAULT_DIR = os.path.join(ROOT_DIR, "output", "_sticker_inspect")
LIGHT_BG = (247, 241, 227, 255)   # #F7F1E3 奶油纸底
DARK_BG = (20, 26, 36, 255)       # #141A24 深海军蓝底


def parse_grid(grid_spec: str) -> tuple[int, int]:
    """解析 R×C 网格字符串（如 '2x2'、'1x4'）。"""
    m = re.fullmatch(r"\s*(\d+)\s*[xX×]\s*(\d+)\s*", grid_spec or "1x1")
    if not m:
        raise ValueError(f"非法网格格式 {grid_spec!r}，应为如 '2x2' 或 '1x4'")
    rows, cols = int(m.group(1)), int(m.group(2))
    if rows <= 0 or cols <= 0:
        raise ValueError(f"网格行列必须大于 0: {grid_spec!r}")
    return rows, cols


def slice_grid(im: Image.Image, rows: int, cols: int, inset_px: int = 2) -> list[Image.Image]:
    """把贴纸板按 R×C 均分裁切为单格图像列表（行优先）。"""
    w, h = im.size
    cell_w = w / cols
    cell_h = h / rows
    cells = []
    for r in range(rows):
        for c in range(cols):
            x0 = int(round(c * cell_w))
            y0 = int(round(r * cell_h))
            x1 = int(round((c + 1) * cell_w))
            y1 = int(round((r + 1) * cell_h))
            if rows > 1 or cols > 1:
                x0 = min(x1 - 1, x0 + inset_px)
                y0 = min(y1 - 1, y0 + inset_px)
                x1 = max(x0 + 1, x1 - inset_px)
                y1 = max(y0 + 1, y1 - inset_px)
            cells.append(im.crop((x0, y0, x1, y1)))
    return cells


def _border_pixels(arr: np.ndarray) -> np.ndarray:
    """提取四条外框边缘像素 (N, 4)。"""
    top = arr[0, :, :]
    bottom = arr[-1, :, :]
    left = arr[1:-1, 0, :] if arr.shape[0] > 2 else np.empty((0, 4), dtype=arr.dtype)
    right = arr[1:-1, -1, :] if arr.shape[0] > 2 else np.empty((0, 4), dtype=arr.dtype)
    return np.concatenate([top, bottom, left, right], axis=0)


def _flood_key_exterior(arr: np.ndarray, tolerance: int = 36) -> tuple[np.ndarray, str]:
    """从四边连通域洪泛去除纯色外部底，保留内部高光与白边轮廓。"""
    h, w, _ = arr.shape
    border = _border_pixels(arr)
    transparent_border_ratio = float(np.mean(border[:, 3] <= 12))
    if transparent_border_ratio >= 0.75:
        return arr, "native-alpha"

    opaque_border = border[border[:, 3] > 12]
    if len(opaque_border) == 0:
        return arr, "native-alpha"

    bg_rgb = np.median(opaque_border[:, :3], axis=0).astype(np.int16)
    rgb = arr[:, :, :3].astype(np.int16)
    alpha = arr[:, :, 3]

    # 使用最大通道差与欧氏距离联合判定近似背景色像素
    diff = np.abs(rgb - bg_rgb)
    is_bg_color = (np.max(diff, axis=2) <= tolerance) & (alpha > 0)

    visited = np.zeros((h, w), dtype=bool)
    q = deque()

    for x in range(w):
        for y in (0, h - 1):
            if is_bg_color[y, x] and not visited[y, x]:
                visited[y, x] = True
                q.append((y, x))
    for y in range(1, h - 1):
        for x in (0, w - 1):
            if is_bg_color[y, x] and not visited[y, x]:
                visited[y, x] = True
                q.append((y, x))

    while q:
        cy, cx = q.popleft()
        for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
            if 0 <= ny < h and 0 <= nx < w and not visited[ny, nx] and is_bg_color[ny, nx]:
                visited[ny, nx] = True
                q.append((ny, nx))

    out = arr.copy()
    out[visited, 3] = 0

    # 1px 外缘去雾：对紧邻透明背景且接近背景色的抗锯齿过渡像素降低 alpha
    padded = np.pad(visited, 1, mode="constant", constant_values=False)
    adj_bg = (
        padded[:-2, 1:-1] | padded[2:, 1:-1] | padded[1:-1, :-2] | padded[1:-1, 2:]
    ) & (~visited)
    max_diff = np.max(diff, axis=2)
    fringe_tol = int(tolerance * 1.6)
    fringe = adj_bg & (max_diff <= fringe_tol) & (out[:, :, 3] > 0)
    if np.any(fringe):
        ratio = np.clip((max_diff[fringe] - tolerance * 0.5) / max(1.0, fringe_tol - tolerance * 0.5), 0.15, 1.0)
        out[fringe, 3] = (out[fringe, 3].astype(np.float32) * ratio).astype(np.uint8)

    return out, "flood-keyed"


def _clean_enclosed_bg_holes(
    arr: np.ndarray,
    bg_rgb: np.ndarray,
    tolerance: int = 24,
    min_hole_pixels: int = 120,
    max_hole_ratio: float = 0.08,
) -> tuple[np.ndarray, int]:
    """清理人物腿间/臂弯/轮间等封闭纯背景色白洞（跳过细小眼睛/衬衫等小高光或超大主体块）。"""
    h, w, _ = arr.shape
    total_px = max(1, h * w)
    rgb = arr[:, :, :3].astype(np.int16)
    alpha = arr[:, :, 3]
    diff = np.abs(rgb - bg_rgb.astype(np.int16))
    # 仅针对高度贴近背景色且几乎无彩度（低饱和）的封闭白色背景洞
    spread = np.max(rgb, axis=2) - np.min(rgb, axis=2)
    cand = (alpha > 16) & (np.max(diff, axis=2) <= tolerance) & (spread <= 18)

    visited = np.zeros((h, w), dtype=bool)
    out = arr.copy()
    cleaned_count = 0

    ys, xs = np.where(cand)
    for sy, sx in zip(ys.tolist(), xs.tolist()):
        if visited[sy, sx]:
            continue
        q = deque([(sy, sx)])
        visited[sy, sx] = True
        comp = [(sy, sx)]
        touches_border = sy == 0 or sy == h - 1 or sx == 0 or sx == w - 1
        while q:
            cy, cx = q.popleft()
            for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                if 0 <= ny < h and 0 <= nx < w and not visited[ny, nx] and cand[ny, nx]:
                    visited[ny, nx] = True
                    if ny == 0 or ny == h - 1 or nx == 0 or nx == w - 1:
                        touches_border = True
                    q.append((ny, nx))
                    comp.append((ny, nx))
        n = len(comp)
        if not touches_border and min_hole_pixels <= n <= int(total_px * max_hole_ratio):
            # 确认紧邻边界主要是深色描边像素（而非高光亮色块）
            dark_edge = 0
            total_edge = 0
            comp_set = set(comp)
            for py, px in comp:
                for ny, nx in ((py - 1, px), (py + 1, px), (py, px - 1), (py, px + 1)):
                    if 0 <= ny < h and 0 <= nx < w and (ny, nx) not in comp_set and alpha[ny, nx] > 16:
                        total_edge += 1
                        if int(rgb[ny, nx, 0]) + int(rgb[ny, nx, 1]) + int(rgb[ny, nx, 2]) < 300:
                            dark_edge += 1
            if total_edge > 0 and (dark_edge / total_edge) >= 0.45:
                for py, px in comp:
                    out[py, px, 3] = 0
                cleaned_count += 1
    return out, cleaned_count


def extract_clean_sticker(
    cell: Image.Image,
    canvas_size: int = CANVAS,
    tolerance: int = 36,
    pad_ratio: float = 0.06,
    allow_full_bleed: bool = False,
    preserve_aspect: bool = False,
    clean_inner_holes: bool = False,
) -> tuple[Image.Image, dict]:
    """清理单格贴纸透明通道、做边缘质量门禁并居中落盘到标准画布（支持高清保比例输出）。"""
    rgba = cell.convert("RGBA")
    arr = np.array(rgba, dtype=np.uint8)
    keyed, alpha_source = _flood_key_exterior(arr, tolerance=tolerance)
    holes_cleaned = 0
    if clean_inner_holes and alpha_source == "flood-keyed":
        border = _border_pixels(arr)
        opaque_border = border[border[:, 3] > 12]
        if len(opaque_border) > 0:
            bg_rgb = np.median(opaque_border[:, :3], axis=0)
            keyed, holes_cleaned = _clean_enclosed_bg_holes(keyed, bg_rgb, tolerance=min(24, tolerance))

    fg_mask = keyed[:, :, 3] > 16
    fg_pixels = int(np.sum(fg_mask))
    total_pixels = keyed.shape[0] * keyed.shape[1]
    fg_ratio = fg_pixels / max(1, total_pixels)

    if fg_ratio < 0.005:
        raise ValueError("该格有效前景像素不足 0.5%，疑似空白格或背景容差过大")

    bg_ratio = 1.0 - fg_ratio
    if bg_ratio < 0.05 and not allow_full_bleed:
        raise ValueError(
            f"透明背景占比仅 {bg_ratio:.1%}（< 5%），疑似未抠除纯色底板；"
            "请检查底色均匀度、调高 --tolerance 或确认是否需要 --allow-full-bleed"
        )

    ys, xs = np.where(fg_mask)
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    cropped = Image.fromarray(keyed[y0:y1, x0:x1], mode="RGBA")

    cw, ch = cropped.size
    usable = max(1, int(round(canvas_size * (1.0 - 2 * pad_ratio))))
    scale = min(usable / cw, usable / ch)
    nw = max(1, int(round(cw * scale)))
    nh = max(1, int(round(ch * scale)))
    resized = cropped.resize((nw, nh), Image.LANCZOS)

    if preserve_aspect:
        pad_px = max(8, int(round(max(nw, nh) * pad_ratio)))
        out_w = nw + pad_px * 2
        out_h = nh + pad_px * 2
        canvas = Image.new("RGBA", (out_w, out_h), (0, 0, 0, 0))
        canvas.paste(resized, (pad_px, pad_px), resized)
    else:
        out_w = out_h = canvas_size
        canvas = Image.new("RGBA", (out_w, out_h), (0, 0, 0, 0))
        ox = (out_w - nw) // 2
        oy = (out_h - nh) // 2
        canvas.paste(resized, (ox, oy), resized)

    # 边角强制全透明，避免任何 1px 脏角
    final_arr = np.array(canvas, dtype=np.uint8)
    for cx, cy in ((0, 0), (out_w - 1, 0), (0, out_h - 1), (out_w - 1, out_h - 1)):
        final_arr[cy, cx, 3] = 0
    canvas = Image.fromarray(final_arr, mode="RGBA")

    metrics = {
        "alpha_source": alpha_source,
        "fg_ratio": round(fg_ratio, 4),
        "transparent_ratio": round(bg_ratio, 4),
        "bbox": [x0, y0, x1, y1],
        "canvas_size": canvas_size,
        "output_size": [out_w, out_h],
        "holes_cleaned": holes_cleaned,
    }
    return canvas, metrics


def _load_label_font(size: int = 20) -> ImageFont.FreeTypeFont:
    _repo_fonts = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "assets", "fonts"
    )
    for p in (
        os.path.join(_repo_fonts, "font_0.woff2"),
        os.path.join(_repo_fonts, "NotoSansCJK-Bold.ttc"),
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


def build_inspection_sheet(items: list[dict], out_path: str) -> str:
    """生成「浅奶油底 + 深海军蓝底」双底色边缘自检图（复核白边、毛刺与裁切完整性）。"""
    tile = 340
    header_h = 44
    footer_h = 40
    row_h = tile + footer_h
    width = tile * 2
    height = header_h + row_h * max(1, len(items))

    sheet = Image.new("RGBA", (width, height), (235, 232, 224, 255))
    draw = ImageDraw.Draw(sheet)
    header_font = _load_label_font(18)
    footer_font = _load_label_font(15)

    draw.rectangle([0, 0, tile, header_h], fill=LIGHT_BG)
    draw.rectangle([tile, 0, width, header_h], fill=DARK_BG)
    draw.text((16, 11), "浅底边缘检查 (#F7F1E3)", fill=(35, 40, 48, 255), font=header_font)
    draw.text((tile + 16, 11), "深底边缘检查 (#141A24)", fill=(240, 244, 248, 255), font=header_font)

    for idx, item in enumerate(items):
        y_top = header_h + idx * row_h
        draw.rectangle([0, y_top, tile, y_top + tile], fill=LIGHT_BG)
        draw.rectangle([tile, y_top, width, y_top + tile], fill=DARK_BG)

        src_im = item["image"]
        box = tile - 24
        sw, sh = src_im.size
        s_ratio = min(box / max(1, sw), box / max(1, sh))
        tw, th = max(1, int(round(sw * s_ratio))), max(1, int(round(sh * s_ratio)))
        thumb = src_im.resize((tw, th), Image.LANCZOS)
        ox = (tile - tw) // 2
        oy = (tile - th) // 2
        sheet.paste(thumb, (ox, y_top + oy), thumb)
        sheet.paste(thumb, (tile + ox, y_top + oy), thumb)

        draw.rectangle([0, y_top + tile, width, y_top + row_h], fill=(245, 245, 247, 255))
        m = item["metrics"]
        ratio_text = f" | 透明占比 {m['transparent_ratio']:.0%}" if m.get("transparent_ratio") else ""
        label = f"{item['keyword']} ({item['prop_id']}) | {m['alpha_source']}{ratio_text}"
        draw.text((12, y_top + tile + 11), label, fill=(25, 28, 35, 255), font=footer_font)

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    sheet.save(out_path, format="PNG", optimize=True)
    return out_path


def build_sticker_sheet_prompt(keywords: list[str]) -> str:
    """生成符合比奇堡海底卡通贴纸规范的单图或网格素材板生图提示词。"""
    cleaned = [k.strip() for k in keywords if (k or "").strip()]
    if len(cleaned) == 1:
        return build_prop_prompt(cleaned[0])
    n = len(cleaned)
    joined = ", ".join(cleaned)
    return (
        f"SpongeBob Bikini Bottom underwater cartoon sticker sheet, {n} separate props "
        f"arranged in a clean non-overlapping grid with generous spacing between cells "
        f"(left-to-right, top-to-bottom): {joined}. "
        f"Each object reimagined as a whimsical nautical seabed cartoon prop with "
        f"bright sea-teal, coral-orange, and sandy-yellow cel-shaded palette, sponge-like pores, "
        f"brass rivets or porthole accents, thick hand-drawn black ink outline, "
        f"NO white die-cut sticker border, not realistic modern products. "
        f"Every object 100% unclipped inside its grid cell, unified style, "
        f"strictly no text, no numbers, no prices, no watermark, pure solid white background "
        f"with no shadows and no checkerboard."
    )


def scan_missing_from_json(json_path: str) -> list[dict]:
    """从 composition-data.json 或 画面方案.json 中提取缺失具象道具列表。"""
    with open(json_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    missing = []
    seen_pairs = set()

    if isinstance(data.get("missingProps"), list):
        for item in data["missingProps"]:
            kw = (item.get("keyword") or "").strip()
            sid = item.get("sceneId") or ""
            if kw and (sid, kw) not in seen_pairs:
                seen_pairs.add((sid, kw))
                missing.append({"sceneId": sid, "keyword": kw, "narration": item.get("narration", "")})

    summary_missing = ((data.get("summary") or {}).get("missing_props") or [])
    for item in summary_missing:
        kw = (item.get("keyword") or "").strip()
        sid = item.get("sceneId") or ""
        if kw and (sid, kw) not in seen_pairs:
            seen_pairs.add((sid, kw))
            missing.append({"sceneId": sid, "keyword": kw, "narration": item.get("narration", "")})

    for sc in data.get("scenes") or []:
        if sc.get("propMatchTier") == "missing":
            kw = (sc.get("requiredPropKeyword") or "").strip()
            sid = sc.get("id") or ""
            if kw and (sid, kw) not in seen_pairs:
                seen_pairs.add((sid, kw))
                missing.append({"sceneId": sid, "keyword": kw, "narration": sc.get("narration", "")})

    return missing


def scan_fallback_from_json(json_path: str) -> list[dict]:
    """从 composition-data.json 或 画面方案.json 中提取正文中落入默认兜底 (fallback) 的镜头清单。"""
    with open(json_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    fallbacks = []
    seen_sids = set()

    for item in ((data.get("summary") or {}).get("fallback_props") or []):
        sid = item.get("sceneId") or ""
        if sid and sid not in seen_sids:
            seen_sids.add(sid)
            fallbacks.append({
                "sceneId": sid,
                "currentPropId": item.get("currentPropId") or "commercial_PNG1",
                "narration": item.get("narration", ""),
            })

    for sc in data.get("scenes") or []:
        if sc.get("propMatchTier") != "fallback":
            continue
        role = sc.get("role")
        ch = sc.get("chapterIndex")
        if role in ("hook", "blackboard") or (ch is not None and ch == 0) or sc.get("reviewBlackboard"):
            continue
        sid = sc.get("id") or ""
        if not sid or sid in seen_sids:
            continue
        props = sc.get("props") or []
        prop_id = sc.get("prop_id") or (props[0].get("id") if props else "commercial_PNG1")
        seen_sids.add(sid)
        fallbacks.append({
            "sceneId": sid,
            "currentPropId": prop_id or "commercial_PNG1",
            "narration": sc.get("narration", ""),
        })

    return fallbacks


def ingest_stickers(
    image_path: str,
    keywords: list[str],
    grid: str = "1x1",
    tags_map: Optional[dict[str, list[str]]] = None,
    placement: str = "handheld",
    scale: float = 0.40,
    tolerance: int = 36,
    allow_full_bleed: bool = False,
    force: bool = False,
    dry_run: bool = False,
    inspect_out: Optional[str] = None,
    asset_type: str = "prop",
    canvas_size: Optional[int] = None,
    preserve_aspect: Optional[bool] = None,
    clean_inner_holes: bool = False,
) -> dict:
    """裁切、抠透、质检并入库一组贴纸资产（支持普通道具 prop 与 1024px 情景大贴纸 scene）。"""
    if not os.path.exists(image_path):
        raise FileNotFoundError(f"输入图片不存在: {image_path}")

    is_scene = asset_type == "scene"
    eff_canvas = canvas_size if canvas_size is not None else (SCENE_CANVAS if is_scene else CANVAS)
    eff_preserve = preserve_aspect if preserve_aspect is not None else is_scene
    eff_category = "scene_sticker" if is_scene else "generated"

    rows, cols = parse_grid(grid)
    capacity = rows * cols
    if not keywords:
        raise ValueError("必须提供至少一个 --keyword / --keywords")
    if len(keywords) > capacity:
        raise ValueError(f"关键词数量 ({len(keywords)}) 超出网格容量 {rows}x{cols}={capacity}")

    src_img = Image.open(image_path)
    cells = slice_grid(src_img, rows, cols)

    processed = []
    skipped = []
    for idx, raw_kw in enumerate(keywords):
        kw = (raw_kw or "").strip()
        if not kw or kw == "_":
            skipped.append({"cellIndex": idx, "reason": "placeholder_skip"})
            continue

        slug = keyword_to_slug(kw)
        if not slug:
            raise ValueError(f"关键词无法生成合法 slug: {kw!r}")

        existing_id, existing_rel = existing_for_keyword(kw, asset_type=asset_type)
        if existing_id and not force and not dry_run:
            _register(
                existing_id,
                existing_rel,
                kw,
                tags_zh=(tags_map or {}).get(kw),
                placement=placement,
                scale=scale,
                category=eff_category,
            )
            skipped.append({"keyword": kw, "prop_id": existing_id, "assetPath": existing_rel, "reason": "already_exists"})
            continue

        sticker_img, metrics = extract_clean_sticker(
            cells[idx],
            canvas_size=eff_canvas,
            tolerance=tolerance,
            allow_full_bleed=allow_full_bleed,
            preserve_aspect=eff_preserve,
            clean_inner_holes=clean_inner_holes,
        )
        if is_scene:
            prop_id = f"scene_sticker_{slug}"
            rel_path = f"{SCENE_STICKER_REL_PREFIX}scene_{slug}.png"
        else:
            prop_id = f"generated_prop_{slug}"
            rel_path = f"{GENERATED_REL_PREFIX}prop_{slug}.png"
        full_path = os.path.join(PUBLIC_DIR, rel_path.replace("/", os.sep))

        processed.append({
            "cellIndex": idx,
            "keyword": kw,
            "prop_id": prop_id,
            "assetPath": rel_path,
            "fullPath": full_path,
            "image": sticker_img,
            "metrics": metrics,
        })

    if not inspect_out:
        stem = Path(image_path).stem
        inspect_out = os.path.join(INSPECT_DEFAULT_DIR, f"inspect_{stem}.png")

    inspect_path = None
    if processed:
        inspect_path = build_inspection_sheet(processed, inspect_out)

    if not dry_run:
        for item in processed:
            os.makedirs(os.path.dirname(item["fullPath"]), exist_ok=True)
            item["image"].save(item["fullPath"], format="PNG", optimize=True)
            _register(
                item["prop_id"],
                item["assetPath"],
                item["keyword"],
                tags_zh=(tags_map or {}).get(item["keyword"]),
                placement=placement,
                scale=scale,
                category=eff_category,
            )

    return {
        "ok": True,
        "dry_run": dry_run,
        "asset_type": asset_type,
        "inspect_path": inspect_path,
        "ingested": [
            {
                "keyword": p["keyword"],
                "prop_id": p["prop_id"],
                "assetPath": p["assetPath"],
                "metrics": p["metrics"],
            }
            for p in processed
        ],
        "skipped": skipped,
    }


def main():
    parser = argparse.ArgumentParser(
        description="缺失道具贴纸裁切、透明边缘质检与资产库注册工具"
    )
    parser.add_argument("--scan-missing", default=None, help="扫描 composition-data.json 或 画面方案.json 中的缺失道具并生成提示词")
    parser.add_argument("--include-fallback", action="store_true", help="配合 --scan-missing 同时列出使用默认兜底道具 (fallback) 的正文镜头")
    parser.add_argument("--image", default=None, help="待入库的单张 PNG 或贴纸板路径")
    parser.add_argument("--keyword", default=None, help="单个道具中文关键词")
    parser.add_argument("--keywords", default=None, help="网格贴纸板对应的逗号分隔关键词列表（可用 _ 跳过空格）")
    parser.add_argument("--grid", default="1x1", help="贴纸板网格规格，如 1x1、2x2、1x4（默认 1x1）")
    parser.add_argument("--tags", default=None, help="单道具模式下的额外中文别名（逗号分隔）")
    parser.add_argument("--placement", default="handheld", choices=["handheld", "ground", "float", "center"], help="默认空间锚点")
    parser.add_argument("--scale", type=float, default=0.40, help="默认缩放比例（默认 0.40；scene 模式建议 0.68）")
    parser.add_argument("--asset-type", default="prop", choices=["prop", "scene"], help="资产类型：prop（512方图）或 scene（1024保比例情景大贴纸）")
    parser.add_argument("--canvas-size", type=int, default=None, help="覆盖输出长边分辨率（prop 默认 512，scene 默认 1024）")
    parser.add_argument("--preserve-aspect", action="store_true", help="保留主体宽高比，不强制填充正方形画布")
    parser.add_argument("--clean-holes", action="store_true", help="尝试清理人物腿间/臂弯等被黑描边包围的封闭纯白背景洞")
    parser.add_argument("--scene-prompts", default=None, help="直接传入逗号分隔的情景描述，按 2x2 拼板输出无白边生图提示词 JSON")
    parser.add_argument("--tolerance", type=int, default=36, help="纯色背景洪泛抠底容差（默认 36）")
    parser.add_argument("--allow-full-bleed", action="store_true", help="允许透明背景占比低于 5%% 的图")
    parser.add_argument("--force", action="store_true", help="覆盖已存在的同关键词贴纸")
    parser.add_argument("--dry-run", action="store_true", help="只裁切与输出浅/深底自检图，不写入正式资产库")
    parser.add_argument("--inspect-out", default=None, help="指定双底色边缘自检图输出路径")
    parser.add_argument("--json", action="store_true", help="在 --scan-missing 模式下输出机器可读 JSON")
    args = parser.parse_args()

    if args.scene_prompts:
        descs = [d.strip() for d in re.split(r"[|;；\n]+", args.scene_prompts) if d.strip()]
        if len(descs) == 1 and "," in descs[0]:
            descs = [d.strip() for d in descs[0].split(",") if d.strip()]
        batches = []
        for i in range(0, len(descs), 4):
            chunk = descs[i : i + 4]
            grid_hint = "2x2" if len(chunk) > 1 else "1x1"
            batches.append({
                "batch": len(batches) + 1,
                "grid": grid_hint,
                "items": chunk,
                "prompt": build_scene_sheet_prompt(chunk),
            })
        print(json.dumps({"ok": True, "count": len(descs), "batches": batches}, ensure_ascii=False, indent=2))
        return 0

    if args.scan_missing:
        items = scan_missing_from_json(args.scan_missing)
        fallback_items = scan_fallback_from_json(args.scan_missing)
        kws = list(dict.fromkeys(it["keyword"] for it in items))
        grid_hint = "2x2" if 1 < len(kws) <= 4 else ("1x1" if len(kws) <= 1 else f"1x{len(kws)}")
        sheet_prompt = build_sticker_sheet_prompt(kws) if kws else ""
        single_prompts = {kw: build_prop_prompt(kw) for kw in kws}
        ingest_cmd = (
            f'python scripts/tools/sticker_ingest.py --image <生成的贴纸图.png> '
            f'--grid {grid_hint} --keywords "{",".join(kws)}"'
        ) if kws else ""
        fallback_hint = (
            "为需要视觉表现的 fallback 镜头挑选核心具象名词作为关键词，"
            "调用当前宿主生图工具/插件生成贴纸并用 sticker_ingest.py 入库（自动写入 Tier 1 语义索引）；"
            "纯情绪反应镜可在 画面方案.json 中设 no_prop: true。"
        ) if fallback_items else ""

        if args.json:
            payload = {
                "missing_count": len(items),
                "missing_items": items,
                "missing_keywords": kws,
                "grid_hint": grid_hint,
                "sheet_prompt": sheet_prompt,
                "single_prompts": single_prompts,
                "ingest_command": ingest_cmd,
                "fallback_count": len(fallback_items),
            }
            if args.include_fallback:
                payload["fallback_items"] = fallback_items
                payload["fallback_workflow_hint"] = fallback_hint
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0

        if not items and (not args.include_fallback or not fallback_items):
            print("✅ 未发现缺失具象道具。")
            if fallback_items:
                print(
                    f"ℹ️ 注意：检测到 {len(fallback_items)} 个正文镜头使用默认兜底道具 (fallback)；"
                    "可追加 --include-fallback 查看详情并用生图工具补齐。"
                )
            return 0
        if items:
            print(f"⚠️ 共发现 {len(items)} 处缺失具象道具（去重后 {len(kws)} 个物件）：")
            for it in items:
                print(f"  - [{it['sceneId']}] 「{it['keyword']}」 | {it['narration']}")
            print("\n🎨 推荐生图提示词（可直接交给当前环境任意可用生图工具/插件）：")
            print(sheet_prompt)
            print("\n📥 生图完成后执行入库命令：")
            print(ingest_cmd)
        if args.include_fallback and fallback_items:
            print(f"\n⚠️ 以下 {len(fallback_items)} 个正文镜头仍挂默认兜底道具 (fallback)：")
            for it in fallback_items:
                print(f"  - [{it['sceneId']}] 现挂 {it['currentPropId']} | {it['narration']}")
            print(f"\n💡 处理建议：{fallback_hint}")
        return 0

    if not args.image:
        parser.error("请提供 --image 或 --scan-missing")

    if args.keywords:
        kw_list = [k.strip() for k in args.keywords.split(",")]
    elif args.keyword:
        kw_list = [args.keyword.strip()]
    else:
        parser.error("请提供 --keyword 或 --keywords")

    tags_map = None
    if args.tags and len(kw_list) == 1:
        tags_map = {kw_list[0]: [t.strip() for t in args.tags.split(",") if t.strip()]}

    result = ingest_stickers(
        image_path=args.image,
        keywords=kw_list,
        grid=args.grid,
        tags_map=tags_map,
        placement=("center" if args.asset_type == "scene" and args.placement == "handheld" else args.placement),
        scale=(0.68 if args.asset_type == "scene" and args.scale == 0.40 else args.scale),
        tolerance=args.tolerance,
        allow_full_bleed=args.allow_full_bleed,
        force=args.force,
        dry_run=args.dry_run,
        inspect_out=args.inspect_out,
        asset_type=args.asset_type,
        canvas_size=args.canvas_size,
        preserve_aspect=(True if args.preserve_aspect else None),
        clean_inner_holes=bool(args.clean_holes),
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

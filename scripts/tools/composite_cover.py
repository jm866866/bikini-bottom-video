#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
composite_cover.py - 比奇堡短视频多风格双安全区封面图文合成引擎
支持三大预设视觉流派（均可导出 9:16 竖版居中兼容 3:4 / 16:9 横版居中兼容 4:3）：
1. 模式 A (rich_navy - 深蓝经管期刊风): 顶部超大白字【经济学/商业真相】 + 居中角色 + 底部超大【核心概念词+红色副标】;
2. 模式 B (dark_question - 黑黄警戒大字报风): 顶部超大亮黄设问【什么是.../为什么...】 + 居中角色 + 底部统一系列标;
3. 模式 C (cyan_classic - 青蓝卡通红字风): 顶部【比奇堡故事】 + 居中角色 + 底部超大红字黑边【爆款概念】。
"""

import json
import os
import sys
import math
import argparse
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

_TOOLS_DIR = Path(__file__).resolve().parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))
try:
    from _env_loader import load_repo_env  # noqa: E402
    load_repo_env(_TOOLS_DIR.parent.parent)
except Exception:
    pass

_COVER_CONTRACT_SCRIPTS = (
    Path(
        os.environ.get("BIQIAOBAO_COVER_GENERATOR_DIR")
        or str(Path.home() / ".agents" / "skills" / "biqiaobao-cover-generator")
    ).expanduser()
    / "scripts"
)
if _COVER_CONTRACT_SCRIPTS.is_dir() and str(_COVER_CONTRACT_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_COVER_CONTRACT_SCRIPTS))

try:
    from cover_contract import (  # noqa: E402
        DUAL_SAFE_ZONES,
        STYLE1_FIXED_SERIES_TAG,
        STYLE1_LOCKED_PRESET,
        assert_cover_text_compliant,
        check_cover_hook_warnings,
        check_cover_text_issues,
    )
except ImportError:
    from _cover_contract_fallback import (  # noqa: E402
        DUAL_SAFE_ZONES,
        STYLE1_FIXED_SERIES_TAG,
        STYLE1_LOCKED_PRESET,
        assert_cover_text_compliant,
        check_cover_hook_warnings,
        check_cover_text_issues,
    )


def detect_letterbox_bars(img: Image.Image) -> dict:
    """纯 Pillow 检测底图是否存在上下黑边/横幅夹心框带（letterbox），避免误压半幅黑边图。"""
    gray = img.convert("L")
    w0, h0 = gray.size
    w = 240
    h = max(120, int(round(h0 * (w / w0))))
    gray = gray.resize((w, h), Image.Resampling.BILINEAR)
    px = list(gray.tobytes())

    def get_row(y: int):
        return px[y * w : (y + 1) * w]

    row_mean, row_std = [], []
    for y in range(h):
        r = get_row(y)
        m = sum(r) / w
        row_mean.append(m)
        row_std.append(math.sqrt(sum((v - m) ** 2 for v in r) / w))

    top_flat = 0
    for y in range(int(h * 0.38)):
        if row_mean[y] <= 24.0 and row_std[y] <= 5.5:
            top_flat = y + 1
        else:
            break

    bot_flat = 0
    for y in range(h - 1, int(h * 0.62) - 1, -1):
        if row_mean[y] <= 24.0 and row_std[y] <= 5.5:
            bot_flat = h - y
        else:
            break

    def straight_seam(seam_y: int, direction: int):
        best_frac, best_dm = 0.0, 0.0
        for y in range(max(3, seam_y - 4), min(h - 4, seam_y + 6)):
            r_bar = get_row(y - 2 * direction)
            r_scn = get_row(y + 2 * direction)
            diffs = [r_scn[x] - r_bar[x] for x in range(w)]
            dm = sum(diffs) / w
            frac = sum(1 for d in diffs if d >= 8) / w
            if frac > best_frac:
                best_frac = frac
            if dm > best_dm:
                best_dm = dm
        return best_frac, best_dm

    top_ratio = top_flat / h
    bot_ratio = bot_flat / h
    top_mean = (sum(row_mean[:top_flat]) / top_flat) if top_flat > 0 else 255.0
    bot_mean = (sum(row_mean[h - bot_flat :]) / bot_flat) if bot_flat > 0 else 255.0
    tr, tdm = straight_seam(top_flat, +1) if top_ratio >= 0.08 else (0.0, 0.0)
    br, bdm = straight_seam(h - bot_flat, -1) if bot_ratio >= 0.08 else (0.0, 0.0)

    has_dual_bars = (
        top_ratio >= 0.12
        and bot_ratio >= 0.12
        and ((tr >= 0.55 and tdm >= 12.0) or (br >= 0.55 and bdm >= 12.0))
    )
    has_hard_single_bar = (
        (top_ratio >= 0.15 and top_mean <= 8.0 and tr >= 0.75 and tdm >= 20.0)
        or (bot_ratio >= 0.15 and bot_mean <= 8.0 and br >= 0.75 and bdm >= 20.0)
    )
    return {
        "has_letterbox": bool(has_dual_bars or has_hard_single_bar),
        "top_ratio": round(top_ratio, 3),
        "bot_ratio": round(bot_ratio, 3),
        "top_seam_frac": round(tr, 2),
        "top_seam_dm": round(tdm, 1),
        "bot_seam_frac": round(br, 2),
        "bot_seam_dm": round(bdm, 1),
    }


def assert_bg_no_letterbox(bg_image_path: str, allow_letterbox: bool = False) -> None:
    """校验底图是否为全幅通铺，默认拦截上下黑边/横幅夹心图；特例可传 allow_letterbox=True 放行。"""
    if not bg_image_path or not os.path.exists(bg_image_path):
        return
    with Image.open(bg_image_path) as im:
        info = detect_letterbox_bars(im)
    if not info["has_letterbox"]:
        return
    detail = (
        f"top_bar={info['top_ratio']*100:.1f}%(seam={info['top_seam_frac']},dm={info['top_seam_dm']}), "
        f"bot_bar={info['bot_ratio']*100:.1f}%(seam={info['bot_seam_frac']},dm={info['bot_seam_dm']})"
    )
    if allow_letterbox:
        sys.stderr.write(f"⚠️ 已通过 --allow-letterbox 放行带上下黑边底图 ({detail}): {bg_image_path}\n")
        return
    raise ValueError(
        f"底图检测到上下黑边/横幅夹心框带 ({detail})，严禁压制半幅黑边封面！\n"
        f"请按 content/模板/比奇堡爆款封面视觉设计标准与资产手册.md 重抽全幅通铺（full-bleed）底图；"
        f"如确为特殊场景需放行，请显式传入 --allow-letterbox: {bg_image_path}"
    )


if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8")

def get_font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont:
    _repo_fonts = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "assets", "fonts"
    )
    candidates = [
        # 仓库内自备字体（优先）
        os.path.join(_repo_fonts, "font_0.woff2"),
        os.path.join(_repo_fonts, "SourceHanSansCN-Heavy.otf"),
        os.path.join(_repo_fonts, "NotoSansCJK-Bold.ttc"),
        # Windows
        r"C:\Windows\Fonts\SourceHanSansCN-Heavy.otf",
        r"C:\Windows\Fonts\msyhbd.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\msyh.ttc",
        # Linux (Debian / Ubuntu / Docker)
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        # macOS
        "/System/Library/Fonts/PingFang.ttc",
        "/Library/Fonts/Songti.ttc",
    ]
    for c in candidates:
        if os.path.exists(c):
            try:
                return ImageFont.truetype(c, size)
            except Exception:
                continue
    sys.stderr.write("⚠️ 未找到系统预设中文字体，封面汉字可能回退为默认位图字体，建议在 assets/fonts/ 或系统字体目录配置中文字体\n")
    return ImageFont.load_default()

def draw_text_with_stroke_and_shadow(
    draw: ImageDraw.ImageDraw,
    pos: tuple,
    text: str,
    font: ImageFont.FreeTypeFont,
    fill_color: str,
    stroke_color: str = "#000000",
    stroke_width: int = 10,
    shadow_offset: tuple = (4, 8),
    shadow_color: str = "#000000"
):
    """绘制带超粗描边与多重立体阴影的大字报"""
    x, y = pos
    so_x, so_y = shadow_offset
    # 阴影层
    for ox, oy in [(so_x - 2, so_y), (so_x + 2, so_y), (so_x, so_y + 2), (so_x, so_y)]:
        draw.text((x + ox, y + oy), text, font=font, fill=shadow_color, stroke_width=stroke_width + 4, stroke_fill=shadow_color)
    # 主体描边与填色
    draw.text((x, y), text, font=font, fill=fill_color, stroke_width=stroke_width, stroke_fill=stroke_color)

def _resolve_safe_box(target_size: tuple) -> tuple[str | None, tuple[int, int, int, int]]:
    """根据 cover_contract.DUAL_SAFE_ZONES 解析画布居中安全区 (sx0, sy0, sx1, sy1)。"""
    tw, th = int(target_size[0]), int(target_size[1])
    for ratio_key, zone in DUAL_SAFE_ZONES.items():
        if tuple(zone["canvas"]) == (tw, th):
            return ratio_key, tuple(int(v) for v in zone["safe_box"])
    if tw < th and (tw / th) < 0.70:
        safe_h = min(th, int(round(tw * 4 / 3)))
        sy0 = (th - safe_h) // 2
        return None, (0, sy0, tw, sy0 + safe_h)
    if tw > th and (tw / th) > 1.50:
        safe_w = min(tw, int(round(th * 4 / 3)))
        sx0 = (tw - safe_w) // 2
        return None, (sx0, 0, sx0 + safe_w, th)
    return None, (0, 0, tw, th)


def _measure_text_run_width(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    stroke_width: int,
    letter_spacing: int,
    shadow_offset: tuple = (4, 8),
) -> tuple[int, int]:
    """返回 (基础文字宽度, 含超粗描边与多重阴影的总占位宽度)。"""
    extra_pad = (stroke_width + 4) * 2 + abs(shadow_offset[0]) + 4
    if not text:
        return 0, extra_pad
    if letter_spacing > 0:
        chars = list(text)
        char_bboxes = [draw.textbbox((0, 0), c, font=font) for c in chars]
        char_widths = [b[2] - b[0] for b in char_bboxes]
        base_w = sum(char_widths) + (len(chars) - 1) * letter_spacing
        return base_w, base_w + extra_pad
    bbox = draw.textbbox((0, 0), text, font=font)
    base_w = bbox[2] - bbox[0]
    return base_w, base_w + extra_pad


def _fit_safe_text_style(
    draw: ImageDraw.ImageDraw,
    text: str,
    base_size: int,
    min_size: int,
    safe_box: tuple,
    stroke_width: int,
    letter_spacing: int,
    side_margin: int = 36,
    shadow_offset: tuple = (4, 8),
) -> tuple[ImageFont.FreeTypeFont, int, int]:
    """宽度自适应缩字：确保文字与描边/阴影严守 safe_box 左右安全边距内，不冲出裁切边界。"""
    sx0, _sy0, sx1, _sy1 = safe_box
    max_safe_w = max(120, (sx1 - sx0) - 2 * side_margin)
    cur_size = max(min_size, int(base_size))
    while cur_size > min_size:
        font = get_font(cur_size, bold=True)
        scale = cur_size / max(1, base_size)
        adj_spacing = max(0, int(round(letter_spacing * scale))) if letter_spacing > 0 else 0
        adj_stroke = max(4, int(round(stroke_width * scale))) if stroke_width >= 8 else max(2, int(round(stroke_width * scale)))
        _base_w, total_w = _measure_text_run_width(
            draw, text, font, adj_stroke, adj_spacing, shadow_offset=shadow_offset
        )
        if total_w <= max_safe_w:
            return font, adj_stroke, adj_spacing
        cur_size = max(min_size, cur_size - 4)
    font = get_font(min_size, bold=True)
    scale = min_size / max(1, base_size)
    adj_spacing = max(0, int(round(letter_spacing * scale))) if letter_spacing > 0 else 0
    adj_stroke = max(4, int(round(stroke_width * scale))) if stroke_width >= 8 else max(2, int(round(stroke_width * scale)))
    return font, adj_stroke, adj_spacing


def draw_centered_text(
    draw: ImageDraw.ImageDraw,
    y: int,
    text: str,
    font: ImageFont.FreeTypeFont,
    canvas_width: int,
    fill_color: str,
    stroke_color: str = "#000000",
    stroke_width: int = 10,
    letter_spacing: int = 0,
    safe_box: tuple | None = None,
):
    """在 safe_box（或整幅画布）内水平居中绘制大字"""
    sx0, _sy0, sx1, _sy1 = safe_box if safe_box is not None else (0, 0, canvas_width, 0)
    safe_w = sx1 - sx0
    if letter_spacing > 0 and text:
        # 分字计算宽度并居中
        chars = list(text)
        char_bboxes = [draw.textbbox((0, 0), c, font=font) for c in chars]
        char_widths = [b[2] - b[0] for b in char_bboxes]
        total_w = sum(char_widths) + (len(chars) - 1) * letter_spacing
        start_x = sx0 + (safe_w - total_w) // 2

        curr_x = start_x
        for idx, c in enumerate(chars):
            draw_text_with_stroke_and_shadow(draw, (curr_x, y), c, font, fill_color, stroke_color, stroke_width)
            curr_x += char_widths[idx] + letter_spacing
        return total_w
    else:
        bbox = draw.textbbox((0, 0), text, font=font)
        w = bbox[2] - bbox[0]
        x = sx0 + (safe_w - w) // 2 - bbox[0]
        draw_text_with_stroke_and_shadow(draw, (x, y), text, font, fill_color, stroke_color, stroke_width)
        return w

def _fit_cover_image(img: Image.Image, target_size: tuple) -> Image.Image:
    """按 center-crop 铺满目标画布，避免 3:4 与 16:9 互相拉伸变形。"""
    tw, th = target_size
    iw, ih = img.size
    scale = max(tw / iw, th / ih)
    nw, nh = int(round(iw * scale)), int(round(ih * scale))
    resized = img.resize((nw, nh), Image.Resampling.LANCZOS)
    left = (nw - tw) // 2
    top = (nh - th) // 2
    return resized.crop((left, top, left + tw, top + th))


def render_rich_navy_cover(
    bg_image_path: str,
    output_path: str,
    top_title: str = "经济学",
    top_subtitle: str = "比奇堡里的商业真相",
    bottom_concept: str = "授权陷阱",
    bottom_subtext: str = "无限授权漏洞",
    target_size: tuple = (1080, 1920),
    allow_web3: bool = False,
    allow_letterbox: bool = False,
):
    """
    模式 A: 深蓝经管期刊风 (rich_navy)
    支持双安全区母版 9:16 (1080×1920，居中兼容 3:4) / 16:9 (1920×1080，居中兼容 4:3) 及历史 3:4 (1080×1440)。
    """
    assert_cover_text_compliant(top_title, top_subtitle, bottom_concept, bottom_subtext, allow_web3=allow_web3)
    assert_bg_no_letterbox(bg_image_path, allow_letterbox=allow_letterbox)
    width, height = target_size
    _, safe_box = _resolve_safe_box(target_size)
    sx0, sy0, sx1, sy1 = safe_box
    safe_w = sx1 - sx0
    safe_h = sy1 - sy0
    is_landscape = safe_w > safe_h
    s = safe_h / 1440.0
    side_margin = max(32, int(round(40 * s)))

    bg = Image.new("RGBA", target_size, (5, 22, 46, 255))
    overlay = Image.new("RGBA", target_size, (0, 0, 0, 0))
    ov_draw = ImageDraw.Draw(overlay)

    for y in range(height):
        for_prog = abs(y - height * 0.45) / (height * 0.55)
        alpha = int(min(240, for_prog * 255))
        ov_draw.line([(0, y), (width, y)], fill=(0, 5, 15, int(alpha * 0.85)))
    bg = Image.alpha_composite(bg, overlay)

    if os.path.exists(bg_image_path):
        char_img = _fit_cover_image(Image.open(bg_image_path).convert("RGBA"), target_size)
        bg = Image.alpha_composite(bg, char_img)

    draw = ImageDraw.Draw(bg)

    top_font, top_sw, top_sp = _fit_safe_text_style(
        draw, top_title,
        base_size=int(round((116 if is_landscape else 128) * s)),
        min_size=max(42, int(round(56 * s))),
        safe_box=safe_box,
        stroke_width=max(8, int(round(12 * s))),
        letter_spacing=int(round(22 * s)),
        side_margin=side_margin,
    )
    draw_centered_text(draw, y=sy0 + int(round(52 * s)), text=top_title, font=top_font, canvas_width=width, fill_color="#FFFFFF", stroke_color="#000000", stroke_width=top_sw, letter_spacing=top_sp, safe_box=safe_box)

    sub_font, sub_sw, sub_sp = _fit_safe_text_style(
        draw, top_subtitle,
        base_size=int(round((40 if is_landscape else 36) * s)),
        min_size=max(22, int(round(24 * s))),
        safe_box=safe_box,
        stroke_width=max(4, int(round(6 * s))),
        letter_spacing=int(round(6 * s)),
        side_margin=side_margin,
    )
    draw_centered_text(draw, y=sy0 + int(round((192 if is_landscape else 210) * s)), text=top_subtitle, font=sub_font, canvas_width=width, fill_color="#FFFFFF", stroke_color="#000000", stroke_width=sub_sw, letter_spacing=sub_sp, safe_box=safe_box)

    bot_font, bot_sw, bot_sp = _fit_safe_text_style(
        draw, bottom_concept,
        base_size=int(round((114 if is_landscape else 120) * s)),
        min_size=max(42, int(round(54 * s))),
        safe_box=safe_box,
        stroke_width=max(8, int(round(12 * s))),
        letter_spacing=int(round(18 * s)),
        side_margin=side_margin,
    )
    draw_centered_text(draw, y=sy1 - int(round(240 * s)), text=bottom_concept, font=bot_font, canvas_width=width, fill_color="#FFFFFF", stroke_color="#000000", stroke_width=bot_sw, letter_spacing=bot_sp, safe_box=safe_box)

    if bottom_subtext:
        red_font, red_sw, red_sp = _fit_safe_text_style(
            draw, bottom_subtext,
            base_size=int(round((46 if is_landscape else 42) * s)),
            min_size=max(22, int(round(24 * s))),
            safe_box=safe_box,
            stroke_width=max(5, int(round(8 * s))),
            letter_spacing=int(round(4 * s)),
            side_margin=side_margin,
        )
        draw_centered_text(draw, y=sy1 - int(round(105 * s)), text=bottom_subtext, font=red_font, canvas_width=width, fill_color="#FF3B30", stroke_color="#000000", stroke_width=red_sw, letter_spacing=red_sp, safe_box=safe_box)

    out_p = Path(output_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    bg.convert("RGB").save(str(out_p), format="PNG")
    print(f"✅ 成功生成【深蓝经管期刊风】封面 ({width}x{height}): {out_p}")
    return str(out_p)


def render_dark_question_cover(
    bg_image_path: str,
    output_path: str,
    question_line1: str = "什么是",
    question_line2: str = "私钥授权陷阱",
    bottom_tag: str = "经济学：比奇堡的故事",
    target_size: tuple = (1080, 1920),
    allow_web3: bool = False,
    allow_letterbox: bool = False,
):
    """
    模式 B: 黑黄警戒大字报风 (dark_question)
    支持双安全区母版 9:16 (1080×1920，居中兼容 3:4) / 16:9 (1920×1080，居中兼容 4:3) 及历史 3:4 (1080×1440)。
    """
    assert_cover_text_compliant(question_line1, question_line2, bottom_tag, allow_web3=allow_web3)
    assert_bg_no_letterbox(bg_image_path, allow_letterbox=allow_letterbox)
    width, height = target_size
    _, safe_box = _resolve_safe_box(target_size)
    sx0, sy0, sx1, sy1 = safe_box
    safe_w = sx1 - sx0
    safe_h = sy1 - sy0
    is_landscape = safe_w > safe_h
    s = safe_h / 1440.0
    side_margin = max(32, int(round(40 * s)))
    bg = Image.new("RGBA", target_size, (0, 0, 0, 255))

    if os.path.exists(bg_image_path):
        char_img = _fit_cover_image(Image.open(bg_image_path).convert("RGBA"), target_size)
        dim = Image.new("RGBA", target_size, (0, 0, 0, 0))
        dim_draw = ImageDraw.Draw(dim)
        top_fade_end = min(height, sy0 + int(round(safe_h * 0.35)))
        if top_fade_end > 0:
            if sy0 > 0:
                # 顶部出血顺延至画布顶边 y=0，避免在 y=sy0 (240px) 产生硬接缝
                for y in range(top_fade_end):
                    t = y / top_fade_end
                    alpha = int(round(235 * (1.0 - (t ** 1.6))))
                    dim_draw.line([(0, y), (width, y)], fill=(0, 0, 0, alpha))
            else:
                for y in range(top_fade_end):
                    alpha = int(220 * (1.0 - y / top_fade_end))
                    dim_draw.line([(0, y), (width, y)], fill=(0, 0, 0, alpha))

        bot_fade_start = max(0, sy1 - int(round(safe_h * 0.15)))
        if bot_fade_start < height:
            bot_span = max(1, height - bot_fade_start)
            if sy1 < height:
                # 底部出血顺延至画布底边 y=height，避免在 y=sy1 (1680px) 产生硬接缝
                for y in range(bot_fade_start, height):
                    t = (y - bot_fade_start) / bot_span
                    alpha = int(round(240 * (1.0 - (1.0 - t) ** 2.0)))
                    dim_draw.line([(0, y), (width, y)], fill=(0, 0, 0, alpha))
            else:
                for y in range(bot_fade_start, height):
                    alpha = int(240 * ((y - bot_fade_start) / bot_span))
                    dim_draw.line([(0, y), (width, y)], fill=(0, 0, 0, alpha))
        char_img = Image.alpha_composite(char_img, dim)
        bg = Image.alpha_composite(bg, char_img)

    draw = ImageDraw.Draw(bg)

    q_base_size = int(round((102 if is_landscape else 108) * s))
    q_min_size = max(40, int(round(48 * s)))
    q_sw = max(8, int(round(12 * s)))
    if question_line1:
        f1, sw1, sp1 = _fit_safe_text_style(
            draw, question_line1, base_size=q_base_size, min_size=q_min_size,
            safe_box=safe_box, stroke_width=q_sw, letter_spacing=int(round(8 * s)), side_margin=side_margin,
        )
        f2, sw2, sp2 = _fit_safe_text_style(
            draw, question_line2, base_size=q_base_size, min_size=q_min_size,
            safe_box=safe_box, stroke_width=q_sw, letter_spacing=int(round(6 * s)), side_margin=side_margin,
        )
        draw_centered_text(draw, y=sy0 + int(round(62 * s)), text=question_line1, font=f1, canvas_width=width, fill_color="#FFE600", stroke_color="#000000", stroke_width=sw1, letter_spacing=sp1, safe_box=safe_box)
        draw_centered_text(draw, y=sy0 + int(round(182 * s)), text=question_line2, font=f2, canvas_width=width, fill_color="#FFE600", stroke_color="#000000", stroke_width=sw2, letter_spacing=sp2, safe_box=safe_box)
    else:
        f2, sw2, sp2 = _fit_safe_text_style(
            draw, question_line2, base_size=q_base_size, min_size=q_min_size,
            safe_box=safe_box, stroke_width=q_sw, letter_spacing=int(round(8 * s)), side_margin=side_margin,
        )
        draw_centered_text(draw, y=sy0 + int(round(110 * s)), text=question_line2, font=f2, canvas_width=width, fill_color="#FFE600", stroke_color="#000000", stroke_width=sw2, letter_spacing=sp2, safe_box=safe_box)

    tag_font, tag_sw, tag_sp = _fit_safe_text_style(
        draw, bottom_tag,
        base_size=int(round((38 if is_landscape else 34) * s)),
        min_size=max(20, int(round(22 * s))),
        safe_box=safe_box,
        stroke_width=max(4, int(round(6 * s))),
        letter_spacing=2,
        side_margin=side_margin,
    )
    draw_centered_text(draw, y=sy1 - int(round(78 * s)), text=bottom_tag, font=tag_font, canvas_width=width, fill_color="#FFFFFF", stroke_color="#000000", stroke_width=tag_sw, letter_spacing=tag_sp, safe_box=safe_box)

    out_p = Path(output_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    bg.convert("RGB").save(str(out_p), format="PNG")
    print(f"✅ 成功生成【纯黑大黄字设问风】封面 ({width}x{height}): {out_p}")
    return str(out_p)


def render_cyan_classic_cover(
    bg_image_path: str,
    output_path: str,
    top_title: str = "比奇堡故事",
    bottom_concept: str = "诱饵效应",
    target_size: tuple = (1080, 1920),
    allow_web3: bool = False,
    allow_letterbox: bool = False,
):
    """
    模式 C: 青蓝卡通红字风 (cyan_classic)
    支持双安全区母版 9:16 (1080×1920，居中兼容 3:4) / 16:9 (1920×1080，居中兼容 4:3) 及历史 3:4 (1080×1440)。
    """
    assert_cover_text_compliant(top_title, bottom_concept, allow_web3=allow_web3)
    assert_bg_no_letterbox(bg_image_path, allow_letterbox=allow_letterbox)
    width, height = target_size
    _, safe_box = _resolve_safe_box(target_size)
    sx0, sy0, sx1, sy1 = safe_box
    safe_w = sx1 - sx0
    safe_h = sy1 - sy0
    is_landscape = safe_w > safe_h
    s = safe_h / 1440.0
    side_margin = max(32, int(round(40 * s)))
    bg = Image.new("RGBA", target_size, (110, 210, 235, 255))

    if os.path.exists(bg_image_path):
        char_img = _fit_cover_image(Image.open(bg_image_path).convert("RGBA"), target_size)
        bg = Image.alpha_composite(bg, char_img)

    draw = ImageDraw.Draw(bg)

    top_font, top_sw, top_sp = _fit_safe_text_style(
        draw, top_title,
        base_size=int(round((100 if is_landscape else 105) * s)),
        min_size=max(40, int(round(48 * s))),
        safe_box=safe_box,
        stroke_width=max(9, int(round(14 * s))),
        letter_spacing=int(round(8 * s)),
        side_margin=side_margin,
    )
    draw_centered_text(draw, y=sy0 + int(round(56 * s)), text=top_title, font=top_font, canvas_width=width, fill_color="#FFFFFF", stroke_color="#000000", stroke_width=top_sw, letter_spacing=top_sp, safe_box=safe_box)

    bot_font, bot_sw, bot_sp = _fit_safe_text_style(
        draw, bottom_concept,
        base_size=int(round((118 if is_landscape else 125) * s)),
        min_size=max(42, int(round(52 * s))),
        safe_box=safe_box,
        stroke_width=max(9, int(round(14 * s))),
        letter_spacing=int(round(12 * s)),
        side_margin=side_margin,
    )
    draw_centered_text(draw, y=sy1 - int(round(210 * s)), text=bottom_concept, font=bot_font, canvas_width=width, fill_color="#E60000", stroke_color="#000000", stroke_width=bot_sw, letter_spacing=bot_sp, safe_box=safe_box)

    out_p = Path(output_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    bg.convert("RGB").save(str(out_p), format="PNG")
    print(f"✅ 成功生成【青蓝卡通红字风】封面 ({width}x{height}): {out_p}")
    return str(out_p)


def render_safezone_qa_image(
    cover_path: str | Path,
    safe_box: tuple,
    qa_output_path: str | Path,
    safe_ratio_label: str = "3:4",
) -> str:
    """在成品封面上叠加半透明红色出血区遮罩与亮黄色安全区线框，供视觉自检是否切字/切主体。"""
    src = Path(cover_path)
    with Image.open(src) as im:
        canvas = im.convert("RGBA")
    w, h = canvas.size
    sx0, sy0, sx1, sy1 = [int(v) for v in safe_box]

    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    bleed_tint = (220, 38, 38, 92)
    if sy0 > 0:
        odraw.rectangle([0, 0, w, sy0], fill=bleed_tint)
    if sy1 < h:
        odraw.rectangle([0, sy1, w, h], fill=bleed_tint)
    if sx0 > 0:
        odraw.rectangle([0, sy0, sx0, sy1], fill=bleed_tint)
    if sx1 < w:
        odraw.rectangle([sx1, sy0, w, sy1], fill=bleed_tint)

    bx0 = max(3, sx0)
    by0 = max(3, sy0)
    bx1 = min(w - 4, sx1 - 1)
    by1 = min(h - 4, sy1 - 1)
    odraw.rectangle([bx0 - 2, by0 - 2, bx1 + 2, by1 + 2], outline=(0, 0, 0, 210), width=10)
    odraw.rectangle([bx0, by0, bx1, by1], outline=(255, 230, 0, 255), width=6)

    badge_font = get_font(24, bold=True)
    badge_text = f"SAFE {safe_ratio_label} [{sx0},{sy0}..{sx1},{sy1}]"
    tb = odraw.textbbox((0, 0), badge_text, font=badge_font)
    tw, th = tb[2] - tb[0], tb[3] - tb[1]
    tag_x = min(max(12, sx0 + 12), max(12, w - tw - 32))
    tag_y = max(12, sy0 - th - 26) if sy0 >= th + 32 else min(h - th - 26, sy0 + 14)
    odraw.rounded_rectangle([tag_x, tag_y, tag_x + tw + 22, tag_y + th + 16], radius=8, fill=(0, 0, 0, 215), outline=(255, 230, 0, 255), width=2)
    odraw.text((tag_x + 11, tag_y + 6), badge_text, font=badge_font, fill=(255, 230, 0, 255))

    out_im = Image.alpha_composite(canvas, overlay).convert("RGB")
    qa_p = Path(qa_output_path)
    qa_p.parent.mkdir(parents=True, exist_ok=True)
    out_im.save(str(qa_p), format="PNG")
    print(f"🟨 生成安全区 QA 检视图: {qa_p}")
    return str(qa_p)


def emit_safezone_crop(
    cover_path: str | Path,
    safe_box: tuple,
    crop_output_path: str | Path,
) -> str:
    """从双安全区母版无损居中裁切出兼容小画幅封面（3:4 或 4:3）。"""
    src = Path(cover_path)
    dst = Path(crop_output_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src) as im:
        cropped = im.convert("RGB").crop(tuple(int(v) for v in safe_box))
    cropped.save(str(dst), format="PNG")
    cw, ch = cropped.size
    print(f"✂️ 生成居中无损裁切副本 ({cw}x{ch}): {dst}")
    return str(dst)


RATIO_SIZES = {
    ratio_key: tuple(int(v) for v in zone["canvas"])
    for ratio_key, zone in DUAL_SAFE_ZONES.items()
}

#: 类型化封面流派预设的唯一事实源（由内容手册参数化而来）
COVER_PRESETS_PATH = Path(__file__).resolve().parents[1] / "config" / "cover_presets.json"


def load_cover_presets(path=None) -> dict:
    """读取类型化封面流派预设（scripts/config/cover_presets.json）。

    Args:
        path: 预设 JSON 路径；None 时用默认的 scripts/config/cover_presets.json。

    Returns:
        预设 dict，含 presets / canvas / aliases / default_account_preset。

    Raises:
        FileNotFoundError: 预设文件不存在。
        ValueError: JSON 非法或缺必备顶层键。
    """
    p = Path(path) if path is not None else COVER_PRESETS_PATH
    if not p.is_file():
        raise FileNotFoundError(f"封面预设文件不存在: {p}")
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"封面预设 JSON 解析失败 ({p}): {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"封面预设顶层必须是 JSON 对象: {p}")
    for key in ("presets", "canvas", "aliases", "default_account_preset"):
        if key not in data:
            raise ValueError(f"封面预设缺少必备顶层键 {key!r}: {p}")
    return data


def summarize_cover_presets(data: dict) -> dict:
    """把预设压成便于人工核对/下游消费的精简摘要。"""
    presets = data.get("presets") or {}
    return {
        "version": data.get("version"),
        "source_manual": data.get("source_manual"),
        "default_account_preset": data.get("default_account_preset"),
        "aliases": data.get("aliases") or {},
        "canvas": {
            k: {"size": [v["width"], v["height"]], "safe_box": v["safe_box"], "safe_ratio": v["safe_ratio"]}
            for k, v in (data.get("canvas") or {}).items()
        },
        "presets": {
            name: {
                "label": p.get("label"),
                "alias": p.get("alias"),
                "benchmark_account": p.get("benchmark_account"),
                "recommendation": p.get("recommendation"),
                "palette": p.get("palette"),
                "series_tag": p.get("series_tag"),
                "render_fn": p.get("render_fn"),
                "prompt_slots": (p.get("prompt_templates") or {}).get("slots"),
            }
            for name, p in presets.items()
        },
        # 封面文案 JSON 的最小可用范例：让 --list-presets 一处就能看到
        # --cover-json / --validate-cover-json 期望的字段名与写法。
        "cover_lines_example": {
            "style": "dark_question",
            "line1": "免费领空投",
            "line2": "点一下钱包归零",
            "seriesTag": "经济学：比奇堡的故事",
        },
    }


#: `--validate-cover-json` 认可的封面风格（与 --style 的 choices 保持一致）
VALID_COVER_STYLES = ("rich_navy", "dark_question", "cyan_classic")


def validate_cover_json_file(path, allow_web3: bool = False) -> dict:
    """静态校验封面文案 JSON：结构 + 风格 + 省略号/OCR 高危词合规（不出图）。

    返回 ``{"ok": bool, "errors": [...], "warnings": [...]}``。
    复用的合规判据与实际出图路径同源（``cover_contract`` / 内置兜底），因此这里判过的
    文案，出图时不会再被同一批规则打回。
    """

    errors: list = []
    warnings: list = []

    p = Path(path)
    if not p.is_file():
        return {"ok": False, "errors": [f"封面文案 JSON 不存在: {p}"], "warnings": []}
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        return {"ok": False, "errors": [f"封面文案 JSON 解析失败 ({p}): {exc}"], "warnings": []}
    if not isinstance(data, dict):
        return {"ok": False, "errors": [f"封面文案 JSON 顶层必须是对象: {p}"], "warnings": []}

    # 1) style：缺省锁定账号唯一风格；显式给了就必须在白名单内
    style = data.get("style") or STYLE1_LOCKED_PRESET
    if not isinstance(style, str) or style not in VALID_COVER_STYLES:
        errors.append(
            f"style 非法: {style!r}（可选 {' / '.join(VALID_COVER_STYLES)}；缺省锁定 {STYLE1_LOCKED_PRESET}）"
        )

    # 2) line1 / line2：必须是非空字符串（dark_question 的两行语义钩子）
    texts: list = []
    for key in ("line1", "line2"):
        val = data.get(key)
        if not isinstance(val, str) or not val.strip():
            errors.append(f"{key} 必须是非空字符串（严禁用硬编码占位词凑数）")
        else:
            texts.append(val.strip())
    series_tag = data.get("seriesTag")
    if series_tag is not None:
        if not isinstance(series_tag, str):
            errors.append("seriesTag 必须是字符串")
        elif series_tag.strip():
            texts.append(series_tag.strip())

    # 3) 省略号截断 + 国内 OCR 高危词/币面符号（--allow-web3 放行后者，省略号始终硬拦）
    for issue in check_cover_text_issues(*texts, allow_web3=allow_web3):
        errors.append(issue)

    # 4) 抽象概念死词：只告警不阻断
    for w in check_cover_hook_warnings(*texts):
        warnings.append(w)

    return {"ok": not errors, "errors": errors, "warnings": warnings}

def _resolve_cli_cover_spec(args: argparse.Namespace) -> dict:
    """从 --cover-json 与显式 CLI 参数解析封面文案与锁死流派，禁止回退到硬编码占位假词。"""
    data = {}
    if getattr(args, "cover_json", None):
        jp = Path(args.cover_json)
        if not jp.is_file():
            raise SystemExit(f"找不到封面文案配置文件: {jp}")
        data = json.loads(jp.read_text(encoding="utf-8-sig"))

    style = args.style or data.get("style") or STYLE1_LOCKED_PRESET
    if style not in ("rich_navy", "dark_question", "cyan_classic"):
        raise SystemExit(f"不支持的封面风格 {style!r}，可选: dark_question / rich_navy / cyan_classic")

    if style == "dark_question":
        line1 = (args.top if args.top is not None else data.get("line1") or data.get("top") or "").strip()
        line2 = (args.bottom if args.bottom is not None else data.get("line2") or data.get("bottom") or "").strip()
        series_tag = (
            args.top_sub
            if args.top_sub is not None
            else data.get("seriesTag") or data.get("top_sub") or STYLE1_FIXED_SERIES_TAG
        ).strip()
        if not line1 or not line2:
            raise SystemExit(
                "dark_question 必须显式提供两行语义钩子（--top + --bottom 或 --cover-json），"
                "禁止使用硬编码占位词！请按 content/模板/比奇堡爆款封面视觉设计标准与资产手册.md 提炼。"
            )
        return {
            "style": style,
            "question_line1": line1,
            "question_line2": line2,
            "bottom_tag": series_tag,
        }

    if style == "rich_navy":
        top_title = (args.top if args.top is not None else data.get("top") or data.get("topTitle") or "商业真相").strip()
        top_sub = (args.top_sub if args.top_sub is not None else data.get("top_sub") or data.get("topSubtitle") or "").strip()
        bottom = (args.bottom if args.bottom is not None else data.get("bottom") or data.get("bottomConcept") or "").strip()
        bottom_sub = (args.bottom_sub if args.bottom_sub is not None else data.get("bottom_sub") or data.get("bottomSubtext") or "").strip()
        if not top_sub or not bottom:
            raise SystemExit(
                "rich_navy 必须显式提供 --top-sub 与 --bottom（或通过 --cover-json），禁止使用硬编码占位词。"
            )
        return {
            "style": style,
            "top_title": top_title,
            "top_subtitle": top_sub,
            "bottom_concept": bottom,
            "bottom_subtext": bottom_sub,
        }

    top_title = (args.top if args.top is not None else data.get("top") or data.get("topTitle") or "比奇堡故事").strip()
    bottom = (args.bottom if args.bottom is not None else data.get("bottom") or data.get("bottomConcept") or "").strip()
    if not bottom:
        raise SystemExit("cyan_classic 必须显式提供 --bottom（或通过 --cover-json），禁止使用硬编码占位词。")
    return {
        "style": style,
        "top_title": top_title,
        "bottom_concept": bottom,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="比奇堡短视频爆款封面图文合成引擎（默认锁定账号唯一风格 dark_question，默认输出 9:16 双安全区母版，支持 9:16 / 16:9 / 3:4）")
    parser.add_argument("--style", default=None, choices=["rich_navy", "dark_question", "cyan_classic"], help=f"封面对标风格（默认锁定 {STYLE1_LOCKED_PRESET}，同账号主页禁止混切）")
    parser.add_argument("--cover-json", default=None, help="结构化封面文案 JSON 文件路径（读取 style/line1/line2/seriesTag）")
    parser.add_argument("--bg", required=False, help="AI 生图或角色背景图路径（--list-presets 时可省略）")
    parser.add_argument("--out", required=False, help="输出文件路径（--list-presets 时可省略）")
    parser.add_argument("--list-presets", action="store_true", help="打印类型化封面流派预设摘要 JSON 后 exit 0，无需 --bg / --out")
    parser.add_argument("--validate-cover-json", default=None, metavar="PATH", help="静态校验封面文案 JSON（style/line1/line2/省略号/OCR 高危词）后打印 {\"ok\",\"errors\",\"warnings\"} 并按结果 exit 0/1，无需 --bg / --out")
    parser.add_argument("--ratio", default="9:16", choices=list(RATIO_SIZES.keys()), help="输出比例，默认 9:16 (1080x1920，居中兼容 3:4)；横版用 16:9 (1920x1080，居中兼容 4:3)；兼容旧版 3:4")
    parser.add_argument("--top", default=None, help="dark_question 第 1 行钩子；rich_navy/cyan_classic 顶部大标")
    parser.add_argument("--top-sub", default=None, help="dark_question 底部系列标；rich_navy 顶部副标")
    parser.add_argument("--bottom", default=None, help="dark_question 第 2 行钩子；rich_navy/cyan_classic 底部概念词")
    parser.add_argument("--bottom-sub", default=None, help="底部副标 (仅 rich_navy)")
    parser.add_argument("--allow-web3", action="store_true", help="海外发布或特例场景允许封面出现 Web3 字样")
    parser.add_argument("--allow-letterbox", action="store_true", help="特例场景放行带上下黑边/横幅框带的底图（默认拦截）")
    parser.add_argument("--qa-safezone", action="store_true", help="同目录输出带红罩+黄框安全区标注的 QA 检视图 (qa_vertical_safezone.png / qa_horizontal_safezone.png)")
    parser.add_argument("--emit-crops", action="store_true", help="按需无损居中裁切输出小画幅副本 (cover_3_4.png / cover_4_3.png)")
    args = parser.parse_args(argv)

    if args.list_presets:
        print(json.dumps(summarize_cover_presets(load_cover_presets()), ensure_ascii=False, indent=2))
        return 0

    if args.validate_cover_json:
        result = validate_cover_json_file(args.validate_cover_json, allow_web3=args.allow_web3)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["ok"] else 1

    if not args.bg or not args.out:
        raise SystemExit("必须同时提供 --bg 与 --out（或使用 --list-presets 查看可用流派预设）")

    target_size = RATIO_SIZES[args.ratio]
    spec = _resolve_cli_cover_spec(args)
    style = spec["style"]

    hook_warnings = check_cover_hook_warnings(*[v for k, v in spec.items() if k != "style"])
    for w in hook_warnings:
        sys.stderr.write(f"⚠️ {w}\n")

    if style == "rich_navy":
        out_path = render_rich_navy_cover(
            args.bg, args.out,
            top_title=spec["top_title"],
            top_subtitle=spec["top_subtitle"],
            bottom_concept=spec["bottom_concept"],
            bottom_subtext=spec["bottom_subtext"],
            target_size=target_size,
            allow_web3=args.allow_web3,
            allow_letterbox=args.allow_letterbox,
        )
    elif style == "dark_question":
        out_path = render_dark_question_cover(
            args.bg, args.out,
            question_line1=spec["question_line1"],
            question_line2=spec["question_line2"],
            bottom_tag=spec["bottom_tag"],
            target_size=target_size,
            allow_web3=args.allow_web3,
            allow_letterbox=args.allow_letterbox,
        )
    elif style == "cyan_classic":
        out_path = render_cyan_classic_cover(
            args.bg, args.out,
            top_title=spec["top_title"],
            bottom_concept=spec["bottom_concept"],
            target_size=target_size,
            allow_web3=args.allow_web3,
            allow_letterbox=args.allow_letterbox,
        )
    else:
        raise SystemExit(f"不支持的封面风格: {style}")

    zone = DUAL_SAFE_ZONES.get(args.ratio)
    if zone:
        out_dir = Path(out_path).resolve().parent
        safe_box = tuple(zone["safe_box"])
        if args.qa_safezone:
            render_safezone_qa_image(
                out_path,
                safe_box=safe_box,
                qa_output_path=out_dir / zone["qa_filename"],
                safe_ratio_label=zone["safe_ratio"],
            )
        if args.emit_crops:
            crop_dest = out_dir / zone["crop_filename"]
            if crop_dest.resolve() != Path(out_path).resolve():
                emit_safezone_crop(out_path, safe_box=safe_box, crop_output_path=crop_dest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

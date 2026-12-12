#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""compile_sticker_scenes.py — 声明式比奇堡贴纸舞台编译器（HyperFrames 引擎）

定位：
  保留 HyperFrames 渲染底座（NVENC GPU 加速 + 毫秒级对齐），彻底告别「暗黑背景 + 中央大黑卡片/代码框」PPT 写法。
  将 AI 导演编排的轻量 storyboard.json 编译为高饱和亮色海底全景 + 居中大情景贴纸 + 6 种动态模糊动效预设 +
  模糊底/黑底毛笔大字变奏屏 + 金币雨的 HyperFrames compositions/scene-*.html，并自动拷贝所需贴纸确保 0 404。

支持的演出模式 (beat.mode)：
  - black_hook     : 纯黑底红晕毛笔大字（片头 Hook & 默认片尾金句连击首尾呼应）
  - center_sticker : 亮色比奇堡全景 + 居中大尺寸贴纸（可选对话气泡 / 悬浮大标签）
  - dual_interact  : 亮色全景 + 左右双贴纸对比/交易 + 中间动态红/黄箭头或可选 centerProp 道具贴纸
  - stage_group    : 亮色全景 + 2–4 张独立贴纸同框舞台（如左角色 + 中间道具 + 右角色对手戏）
  - chart_line     : 亮色全景上直接绘制高对比 SVG 折线生长动画（零暗黑卡片框）
  - blur_impact    : 高斯模糊背景（或 black_glow 黑底发光道具）+ 居中大号粗描边三连冲击大字
  - coin_rain      : 高斯模糊背景 + 真实金币/道具贴纸自上而下飘落旋转粒子雨
  - blackboard     : 可选片尾深墨绿实木粉笔黑板（仅需防坑清单截屏收藏时显式启用）

支持的 6 种动效预设 (beat.motion)：
  slide_blur | drop_smash | pop_bounce | pan_across | zoom_hold | fade

用法示例：
  # 1) 根据 chassis-manifest.json 导出带每句旁白的 storyboard 模板
  python scripts/tools/compile_sticker_scenes.py \
    --manifest "output/2026-12-07-选题/project/chassis-manifest.json" \
    --emit-template "output/2026-12-07-选题/storyboard.template.json"

  # 2) 将填好的 storyboard.json 编译为 project/compositions/scene-*.html + 可选 sfx-plan.json
  python scripts/tools/compile_sticker_scenes.py \
    --storyboard "output/2026-12-07-选题/storyboard.json" \
    --manifest "output/2026-12-07-选题/project/chassis-manifest.json" \
    --project-dir "output/2026-12-07-选题/project" \
    --emit-sfx-json "output/2026-12-07-选题/sfx-plan.json"
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

TOOLS_DIR = Path(__file__).resolve().parent
ROOT_DIR = TOOLS_DIR.parent.parent

DEFAULT_FPS = 30
DEFAULT_COIN_FALLBACK = "assets/bikini-bottom/props/commercial/PNG1.png"

VALID_MODES = {
    "black_hook",
    "center_sticker",
    "dual_interact",
    "stage_group",
    "chart_line",
    "blur_impact",
    "coin_rain",
    "blackboard",
}
VALID_MOTIONS = {"slide_blur", "drop_smash", "pop_bounce", "pan_across", "zoom_hold", "fade"}

MOTION_DEFAULT_SFX = {
    "slide_blur": ("whoosh.wav", 0.24),
    "drop_smash": ("sfx_cartoon_bonk.wav", 0.30),
    "pop_bounce": ("pop.wav", 0.24),
    "pan_across": ("whoosh.wav", 0.20),
    "zoom_hold": ("", 0.0),
    "fade": ("", 0.0),
}
MODE_DEFAULT_SFX = {
    "blur_impact": ("ding.wav", 0.26),
    "coin_rain": ("sfx_cha_ching.wav", 0.28),
    "chart_line": ("ding.wav", 0.22),
}

# 防跑题/防偷懒/防换装静态硬门禁常量
COIN_RAIN_POSITIVE_KWS = (
    "钱", "币", "金", "钞", "薪", "工资", "利润", "收益", "发钱", "补贴", "红包",
    "利息", "涨", "跌", "暴富", "分红", "奖金", "财", "美元", "黄金", "资产", "价值", "买", "卖", "赚", "赏",
)
COIN_RAIN_NEGATIVE_KWS = (
    "作废", "赖账", "失败", "对不上", "拦截", "封禁", "违约", "漏洞", "被盗", "归零", "清零", "假", "骗", "罚", "拒绝",
)
# 已知服装/画风与新一代 1024px 白衣标准情景贴纸冲突的旧库文件名
LEGACY_COSTUME_CONFLICTS = {
    "sandy": ("sandy_cheeks_explaining_discovery.png",),
}
CHARACTER_ROLE_HINTS = {
    "sandy": ("珊迪", "sandy"),
    "spongebob": ("海绵宝宝", "spongebob"),
    "plankton": ("痞老板", "plankton"),
    "krabs": ("蟹老板", "krabs"),
    "patrick": ("派大星", "patrick"),
    "squidward": ("章鱼哥", "squidward"),
}


def validate_storyboard_quality(
    sb: Dict[str, Any],
    manifest: Dict[str, Any],
) -> Dict[str, Any]:
    """编译前静态质量与防偷懒硬门禁。

    检查 4 条结构性铁律：
      1. 正文区 blur_impact 纯文字屏占比 <= 25%，且严禁任意连续 3 个正文 beat 出现 >= 2 次；
      2. 同一张贴纸全片最多复用 2 次，且严禁相邻两个正文 beat 复用同一张贴纸；
      3. coin_rain 必须匹配金钱/财富/收益语境，严禁用于作废/赖账/失败/拦截类台词；
      4. 同一集内禁止混用新一代 scene_stickers 与已知服装冲突的旧库立绘（如紫衣珊迪）。
    """
    errors: List[str] = []
    warnings: List[str] = []

    spec_by_id = {sc["id"]: sc for sc in (manifest.get("scenes") or [])}
    line_text_by_idx: Dict[int, str] = {}
    for sc in manifest.get("scenes") or []:
        for ln in sc.get("lines") or []:
            line_text_by_idx[int(ln["index"])] = str(ln.get("narration") or "")

    body_beats: List[Dict[str, Any]] = []
    asset_counts: Dict[str, int] = {}
    all_assets: List[str] = []

    for sc_sb in sb.get("scenes") or []:
        sid = str(sc_sb.get("id") or "")
        sc_spec = spec_by_id.get(sid) or {}
        for idx, beat in enumerate(sc_sb.get("beats") or [], start=1):
            bid = str(beat.get("id") or f"{sid}#B{idx:02d}")
            mode = str(beat.get("mode") or "center_sticker").strip()
            # 提取覆盖台词
            f_line = beat.get("fromLine", beat.get("line"))
            t_line = beat.get("toLine", f_line)
            beat_text = ""
            if f_line is not None and t_line is not None:
                beat_text = " ".join(
                    line_text_by_idx.get(i, "") for i in range(int(f_line), int(t_line) + 1)
                ).strip()
            elif sc_spec.get("lines"):
                beat_text = " ".join(str(ln.get("narration") or "") for ln in sc_spec["lines"])

            # 收集该 beat 使用的所有前景贴纸（不含背景）
            beat_assets: List[str] = []
            for key in ("asset", "glowAsset"):
                val = str(beat.get(key) or "").strip()
                if val:
                    beat_assets.append(val.replace("\\", "/"))
            for side in ("left", "right"):
                sub = beat.get(side)
                if isinstance(sub, dict):
                    val = str(sub.get("asset") or "").strip()
                    if val:
                        beat_assets.append(val.replace("\\", "/"))
            cprop = beat.get("centerProp") if beat.get("centerProp") is not None else beat.get("center")
            if isinstance(cprop, str) and cprop.strip():
                beat_assets.append(cprop.strip().replace("\\", "/"))
            elif isinstance(cprop, dict):
                val = str(cprop.get("asset") or "").strip()
                if val:
                    beat_assets.append(val.replace("\\", "/"))
            if mode == "stage_group":
                raw_items = beat.get("items")
                if not isinstance(raw_items, list) or not (2 <= len(raw_items) <= 4):
                    errors.append(
                        f"[STAGE_GROUP_INVALID_ITEMS] {bid} 使用 stage_group，但 items 必须为 2–4 项数组。"
                    )
                else:
                    for it_idx, it in enumerate(raw_items, start=1):
                        if not isinstance(it, dict) or not str(it.get("asset") or "").strip():
                            errors.append(
                                f"[STAGE_GROUP_MISSING_ASSET] {bid} 的 items[{it_idx}] 缺少非空 asset 路径。"
                            )
                        else:
                            beat_assets.append(str(it["asset"]).strip().replace("\\", "/"))

            for ap in beat_assets:
                asset_counts[ap] = asset_counts.get(ap, 0) + 1
                all_assets.append(ap)

            if mode not in ("black_hook", "blackboard"):
                body_beats.append({
                    "id": bid,
                    "scene": sid,
                    "mode": mode,
                    "text": beat_text,
                    "assets": beat_assets,
                })

            # 规则 3：coin_rain 语境锁
            if mode == "coin_rain":
                neg_hits = [kw for kw in COIN_RAIN_NEGATIVE_KWS if kw in beat_text]
                pos_hits = [kw for kw in COIN_RAIN_POSITIVE_KWS if kw in beat_text]
                if neg_hits:
                    errors.append(
                        f"[COIN_RAIN_SEMANTIC_MISMATCH] {bid} 使用了 coin_rain，但台词命中否定/作废语境 {neg_hits}: "
                        f"「{beat_text}」→ 禁止拿金币/道具雨凑数，请改画专属情景贴纸。"
                    )
                elif beat_text and not pos_hits:
                    errors.append(
                        f"[COIN_RAIN_CONTEXT_MISSING] {bid} 使用了 coin_rain，但台词不含财富/金钱/收益语境: "
                        f"「{beat_text}」→ 请改用 center_sticker 情景贴纸。"
                    )

    # 规则 1：blur_impact 纯文字屏占比与扎堆拦截
    body_n = len(body_beats)
    if body_n >= 4:
        blur_beats = [b for b in body_beats if b["mode"] == "blur_impact"]
        max_blur = max(1, int(body_n * 0.25))
        if len(blur_beats) > max_blur:
            errors.append(
                f"[BLUR_IMPACT_OVERUSE] 正文区共 {body_n} 个镜头，出现 {len(blur_beats)} 个纯文字 blur_impact 屏"
                f"（上限 {max_blur} 个 / 25%）：{[b['id'] for b in blur_beats]} → 请补画情景贴纸替代纯文字凑数。"
            )
        for i in range(len(body_beats) - 2):
            window = body_beats[i : i + 3]
            window_blurs = [b["id"] for b in window if b["mode"] == "blur_impact"]
            if len(window_blurs) >= 2:
                errors.append(
                    f"[BLUR_IMPACT_CLUSTER] 连续 3 个正文镜头内出现 {len(window_blurs)} 次纯文字 blur_impact 屏"
                    f"（{window_blurs}），稀释贴纸剧情密度，请至少间隔 2 个贴纸镜头。"
                )

    # 规则 2：贴纸复用频次与相邻防重复
    for ap, cnt in sorted(asset_counts.items()):
        if cnt > 2:
            errors.append(
                f"[ASSET_OVER_REUSED] 贴纸 {ap} 在全片重复出现 {cnt} 次（上限 2 次），请更换或补画新情景贴纸。"
            )
    for prev, nxt in zip(body_beats, body_beats[1:]):
        overlap = set(prev["assets"]) & set(nxt["assets"])
        if overlap:
            errors.append(
                f"[ADJACENT_ASSET_REPEAT] 相邻镜头 {prev['id']} 与 {nxt['id']} 复用同一贴纸 {sorted(overlap)}，"
                f"切镜缺乏视觉变化，请更换素材。"
            )

    # 规则 4：同集角色定妆一致性（禁混用新情景贴纸与服装冲突旧立绘）
    has_scene_stickers = any("props/scene_stickers/" in a.lower() for a in all_assets)
    if has_scene_stickers:
        for role, conflict_files in LEGACY_COSTUME_CONFLICTS.items():
            matched_legacy = [
                a for a in all_assets if any(a.lower().endswith(cf.lower()) for cf in conflict_files)
            ]
            if not matched_legacy:
                continue
            role_hints = CHARACTER_ROLE_HINTS.get(role, ())
            role_in_scene_sticker = any(
                any("props/scene_stickers/" in a.lower() for a in b["assets"])
                and any(h in b["text"].lower() for h in role_hints)
                for b in body_beats
            )
            if role_in_scene_sticker:
                errors.append(
                    f"[COSTUME_CONSISTENCY_CONFLICT] 角色 {role} 在本集同时使用了新一代 scene_stickers 与服装冲突旧立绘 "
                    f"{sorted(set(matched_legacy))}，会导致前后换装穿帮，请统一画入 2x2 情景贴纸。"
                )

    # 非阻断导演提示：长剧情正文若全程 0 次多主体互动（既无 dual_interact 也无 stage_group），提醒避免单人独角戏
    multi_subject_count = sum(1 for b in body_beats if b["mode"] in ("dual_interact", "stage_group"))
    if body_n >= 6 and multi_subject_count == 0:
        warnings.append(
            f"[NO_MULTI_SUBJECT_BEAT] 正文区共 {body_n} 个镜头，尚无 dual_interact / stage_group 多主体同框镜头；"
            "建议在交易/行骗/对质桥段安排双人+道具同框以增强剧情张力。"
        )

    return {
        "ok": len(errors) == 0,
        "bodyBeatCount": body_n,
        "blurImpactCount": sum(1 for b in body_beats if b["mode"] == "blur_impact"),
        "multiSubjectBeatCount": multi_subject_count,
        "errors": errors,
        "warnings": warnings,
    }


def _esc(text: Any) -> str:
    return html.escape(str(text or ""))


def _resolve_repo_asset(asset_ref: str, project_dir: Path, root_dir: Path = ROOT_DIR) -> Path:
    """解析资产路径（支持仓库相对路径、project 内相对路径或绝对路径），缺失即抛错确保 0 404。"""
    ref = (asset_ref or "").strip()
    if not ref:
        raise FileNotFoundError("资产路径为空")
    p = Path(ref)
    candidates = [p] if p.is_absolute() else [
        project_dir / ref,
        root_dir / ref,
        root_dir / "assets" / "bikini-bottom" / ref,
    ]
    for cand in candidates:
        if cand.exists() and cand.is_file():
            return cand.resolve()
    raise FileNotFoundError(f"找不到贴纸/背景素材文件: {asset_ref!r}")


def _stage_asset(asset_ref: str, project_dir: Path, copied_map: Dict[str, str], root_dir: Path = ROOT_DIR) -> str:
    """将素材幂等拷贝到 project/assets/stage/ 并返回 HyperFrames 合规相对路径（无前导 /）。"""
    src = _resolve_repo_asset(asset_ref, project_dir, root_dir=root_dir)
    key = str(src)
    if key in copied_map:
        return copied_map[key]

    # 若文件已经在 project_dir/assets/ 内，直接返回相对路径
    try:
        rel_in_proj = src.relative_to(project_dir.resolve()).as_posix()
        if rel_in_proj.startswith("assets/"):
            copied_map[key] = rel_in_proj
            return rel_in_proj
    except ValueError:
        pass

    stage_dir = project_dir / "assets" / "stage"
    stage_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.md5(src.as_posix().encode("utf-8")).hexdigest()[:8]
    safe_stem = "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in src.stem)[:32] or "asset"
    dst_name = f"{safe_stem}_{digest}{src.suffix.lower()}"
    dst = stage_dir / dst_name
    if not dst.exists():
        shutil.copy2(src, dst)
    rel = f"assets/stage/{dst_name}"
    copied_map[key] = rel
    return rel


def _compute_beat_windows(
    beats: Sequence[Dict[str, Any]],
    scene_spec: Dict[str, Any],
) -> List[Tuple[float, float, Dict[str, Any]]]:
    """根据 manifest 的分句 offsetSec 将每个 beat 映射为相对该场起点的 [startSec, endSec]。"""
    scene_dur = float(scene_spec["durationSec"])
    lines = scene_spec.get("lines") or []
    by_line = {int(ln["index"]): ln for ln in lines}
    line_indices = [int(ln["index"]) for ln in lines]

    if not beats:
        return []

    raw_starts: List[float] = []
    for idx, beat in enumerate(beats):
        if beat.get("atSec") is not None:
            st = float(beat["atSec"])
        elif beat.get("fromLine") is not None and int(beat["fromLine"]) in by_line:
            st = float(by_line[int(beat["fromLine"])]["offsetSec"])
        elif beat.get("line") is not None and int(beat["line"]) in by_line:
            st = float(by_line[int(beat["line"])]["offsetSec"])
        elif idx == 0:
            st = 0.0
        else:
            st = round(scene_dur * idx / len(beats), 3)
        raw_starts.append(max(0.0, min(scene_dur - 0.05, st)))

    windows: List[Tuple[float, float, Dict[str, Any]]] = []
    for idx, beat in enumerate(beats):
        st = raw_starts[idx]
        if beat.get("endSec") is not None:
            en = min(scene_dur, float(beat["endSec"]))
        elif beat.get("toLine") is not None and int(beat["toLine"]) in by_line:
            to_i = int(beat["toLine"])
            # 延伸至下一句起点，若已是最后一句则到场尾
            pos = line_indices.index(to_i) if to_i in line_indices else -1
            if pos >= 0 and pos + 1 < len(line_indices):
                en = float(by_line[line_indices[pos + 1]]["offsetSec"])
            else:
                en = scene_dur
        elif idx + 1 < len(beats):
            en = raw_starts[idx + 1]
        else:
            en = scene_dur
        en = max(st + 0.12, min(scene_dur, en))
        windows.append((round(st, 3), round(en, 3), beat))
    return windows


def _render_scene_html(
    scene_sb: Dict[str, Any],
    scene_spec: Dict[str, Any],
    *,
    width: int,
    height: int,
    orientation: str,
    font_file: str,
    project_dir: Path,
    copied_map: Dict[str, str],
    root_dir: Path = ROOT_DIR,
) -> Tuple[str, List[Dict[str, Any]]]:
    """编译单个场次的 HyperFrames HTML，并返回该场推导出的音效事件列表。"""
    dom_id = str(scene_spec["domId"])
    scene_dur = float(scene_spec["durationSec"])
    scene_abs_start = float(scene_spec["startSec"])
    is_portrait = orientation == "portrait"

    bg_ref = str(scene_sb.get("background") or "").strip()
    bg_rel = _stage_asset(bg_ref, project_dir, copied_map, root_dir=root_dir) if bg_ref else ""

    beats = list(scene_sb.get("beats") or [])
    if not beats:
        # 兜底：若只给顶层 mode/lines，则自动展开 1 个全场 beat
        beats = [{
            "mode": scene_sb.get("mode") or "black_hook",
            "title": scene_sb.get("title") or (scene_spec["lines"][0]["narration"] if scene_spec.get("lines") else ""),
            "subtitle": scene_sb.get("subtitle") or "",
            "quotes": scene_sb.get("quotes") or [ln["narration"] for ln in scene_spec.get("lines") or []],
            "points": scene_sb.get("points") or [],
            "asset": scene_sb.get("asset") or "",
            "motion": scene_sb.get("motion") or "pop_bounce",
        }]

    windows = _compute_beat_windows(beats, scene_spec)
    sfx_events: List[Dict[str, Any]] = []

    font_face_css = ""
    brush_font = "'MaShanZheng', 'Inter', 'Noto Sans JP', sans-serif"
    body_font = "'MaShanZheng', 'Inter', 'Noto Sans JP', sans-serif"
    if font_file.endswith(".woff2"):
        font_face_css = (
            f"    @font-face {{ font-family: 'MaShanZheng'; src: url('{font_file}') format('woff2'); font-weight: 400 900; }}\n"
        )
    elif font_file.endswith(".ttf"):
        font_face_css = (
            f"    @font-face {{ font-family: 'MaShanZheng'; src: url('{font_file}') format('truetype'); font-weight: 400 900; }}\n"
        )

    stage_bounds = (
        "top: 250px; bottom: 430px; left: 56px; right: 140px;"
        if is_portrait
        else "top: 76px; bottom: 165px; left: 96px; right: 96px;"
    )
    sticker_max_h = "680px" if is_portrait else "640px"
    sticker_max_w = "820px" if is_portrait else "1120px"
    dual_max_w = "380px" if is_portrait else "520px"
    dual_max_h = "460px" if is_portrait else "500px"
    hook_font_px = 96 if is_portrait else 124
    impact_font_px = 78 if is_portrait else 108

    dom_blocks: List[str] = []
    js_lines: List[str] = []

    # 跟踪背景层是否需要在特定 beat 切换 blur / black，并为 stage-safe 声明 y=0 基线
    js_lines.append('    tl.set(".stage-safe", { y: 0 }, 0);')
    if bg_rel:
        js_lines.append('    tl.set("#stage-bg", { opacity: 1, filter: "brightness(1.0) saturate(1.04) blur(0px)", scale: 1.02 }, 0);')
        js_lines.append('    tl.set("#black-curtain", { opacity: 0 }, 0);')
    else:
        js_lines.append('    tl.set("#black-curtain", { opacity: 1 }, 0);')

    for idx, (st, en, beat) in enumerate(windows):
        dur = round(max(0.12, en - st), 3)
        bid = f"b{idx + 1:02d}"
        mode = str(beat.get("mode") or "center_sticker").strip()
        if mode not in VALID_MODES:
            raise ValueError(f"场景 {scene_spec['id']} beat#{idx + 1} 使用了不支持的 mode={mode!r}")
        motion = str(beat.get("motion") or "pop_bounce").strip()
        if motion not in VALID_MOTIONS:
            raise ValueError(f"场景 {scene_spec['id']} beat#{idx + 1} 使用了不支持的 motion={motion!r}")

        # 收集音效计划（beat 显式 sfx 优先；传 "none" 可静音）
        explicit_sfx = beat.get("sfx")
        if explicit_sfx is not None:
            if str(explicit_sfx).strip().lower() not in ("", "none", "off"):
                sfx_events.append({
                    "atSec": round(scene_abs_start + st, 2),
                    "file": str(explicit_sfx).strip(),
                    "volume": float(beat.get("sfxVolume", 0.26)),
                    "note": f"{scene_spec['id']}:{bid}",
                })
        else:
            auto_file, auto_vol = MODE_DEFAULT_SFX.get(mode, MOTION_DEFAULT_SFX.get(motion, ("", 0.0)))
            if auto_file and (idx > 0 or mode in ("blur_impact", "coin_rain") or motion == "drop_smash"):
                sfx_events.append({
                    "atSec": round(scene_abs_start + st, 2),
                    "file": auto_file,
                    "volume": auto_vol,
                    "note": f"{scene_spec['id']}:{bid}",
                })

        # 背景切换逻辑：亮色全景 vs 高斯模糊 vs 纯黑屏
        backdrop = str(beat.get("backdrop") or "").strip().lower()
        if mode in ("black_hook", "blackboard") or backdrop in ("black", "black_glow"):
            js_lines.append(f'    tl.to("#black-curtain", {{ opacity: 1, duration: 0.14 }}, {st:.3f});')
        elif mode in ("blur_impact", "coin_rain") or backdrop == "blur":
            js_lines.append(f'    tl.to("#black-curtain", {{ opacity: 0, duration: 0.14 }}, {st:.3f});')
            if bg_rel:
                js_lines.append(
                    f'    tl.to("#stage-bg", {{ filter: "brightness(0.92) saturate(1.06) blur(14px)", scale: 1.07, duration: 0.22 }}, {st:.3f});'
                )
        else:
            js_lines.append(f'    tl.to("#black-curtain", {{ opacity: 0, duration: 0.14 }}, {st:.3f});')
            if bg_rel:
                js_lines.append(
                    f'    tl.to("#stage-bg", {{ filter: "brightness(1.0) saturate(1.04) blur(0px)", scale: 1.02, duration: 0.20 }}, {st:.3f});'
                )

        # ---- 模式 1：纯黑底红晕毛笔大字（片头 Hook & 片尾金句）----
        if mode == "black_hook":
            quotes = beat.get("quotes")
            if isinstance(quotes, list) and quotes:
                q_items = [str(q).strip() for q in quotes if str(q).strip()]
            else:
                q_items = [str(x).strip() for x in (beat.get("title"), beat.get("subtitle")) if str(x or "").strip()]
                if not q_items:
                    q_items = [str(beat.get("text") or "")]
            sub_spans = []
            # 若配置与场内句数一致，按每句真实 offsetSec 精准卡点；否则等分
            scene_lines = scene_spec.get("lines") or []
            if len(q_items) == len(scene_lines) and len(windows) == 1:
                for q_i, ln in enumerate(scene_lines):
                    q_st = float(ln["offsetSec"])
                    q_en = float(scene_lines[q_i + 1]["offsetSec"]) if q_i + 1 < len(scene_lines) else scene_dur
                    sub_spans.append((round(q_st, 3), round(max(q_st + 0.12, q_en), 3), q_items[q_i]))
            else:
                seg = dur / max(1, len(q_items))
                for q_i, q_txt in enumerate(q_items):
                    sub_spans.append((round(st + q_i * seg, 3), round(st + (q_i + 1) * seg, 3), q_txt))

            for q_i, (q_st, q_en, q_txt) in enumerate(sub_spans):
                qid = f"{bid}-q{q_i + 1}"
                color_cls = "hook-red" if (q_i == 0 or beat.get("tone") == "red") else "hook-white"
                dom_blocks.append(
                    f'      <div id="{qid}" class="beat-layer hook-wrap">'
                    f'<div class="hook-ghost" data-layout-ignore>{_esc(q_txt)}</div>'
                    f'<div class="hook-main {color_cls}">{_esc(q_txt)}</div>'
                    f'</div>'
                )
                js_lines.append(f'    tl.set("#{qid}", {{ opacity: 0, scale: 0.90, filter: "blur(8px)" }}, 0);')
                js_lines.append(
                    f'    tl.to("#{qid}", {{ opacity: 1, scale: 1.0, filter: "blur(0px)", duration: 0.24, ease: "back.out(1.4)" }}, {q_st:.3f});'
                )
                fade_out_at = max(q_st + 0.10, q_en - 0.18)
                js_lines.append(
                    f'    tl.to("#{qid}", {{ opacity: 0, filter: "blur(10px)", duration: 0.18, ease: "power2.in" }}, {fade_out_at:.3f});'
                )

        # ---- 模式 2：亮色全景居中大贴纸（对标核心主战场）----
        elif mode == "center_sticker":
            asset_ref = str(beat.get("asset") or "").strip()
            img_rel = _stage_asset(asset_ref, project_dir, copied_map, root_dir=root_dir)
            scale_val = float(beat.get("scale", 1.0))
            bubble = str(beat.get("bubble") or "").strip()
            badge = str(beat.get("badge") or "").strip()
            extra_html = ""
            if bubble:
                extra_html += f'<div class="speech-bubble" data-layout-ignore>{_esc(bubble)}</div>'
            if badge:
                extra_html += f'<div class="float-badge" data-layout-ignore>{_esc(badge)}</div>'
            dom_blocks.append(
                f'      <div id="{bid}" class="beat-layer center-wrap">'
                f'<img class="hero-sticker" style="--s:{scale_val:.2f};" src="{_esc(img_rel)}" alt="" />'
                f'{extra_html}</div>'
            )
            _emit_motion_js(js_lines, bid, motion, st, en, is_last=(idx == len(windows) - 1))

        # ---- 模式 3：双贴纸对比/交易交互（可选 centerProp 中间道具同框）----
        elif mode == "dual_interact":
            left_obj = beat.get("left") or {}
            right_obj = beat.get("right") or {}
            l_rel = _stage_asset(str(left_obj.get("asset") or ""), project_dir, copied_map, root_dir=root_dir)
            r_rel = _stage_asset(str(right_obj.get("asset") or ""), project_dir, copied_map, root_dir=root_dir)
            l_lbl = str(left_obj.get("label") or "").strip()
            r_lbl = str(right_obj.get("label") or "").strip()
            cprop_raw = beat.get("centerProp") if beat.get("centerProp") is not None else beat.get("center")
            cprop_rel = ""
            cprop_lbl = ""
            cprop_scale = 1.0
            if isinstance(cprop_raw, str) and cprop_raw.strip():
                cprop_rel = _stage_asset(cprop_raw.strip(), project_dir, copied_map, root_dir=root_dir)
            elif isinstance(cprop_raw, dict) and str(cprop_raw.get("asset") or "").strip():
                cprop_rel = _stage_asset(str(cprop_raw["asset"]).strip(), project_dir, copied_map, root_dir=root_dir)
                cprop_lbl = str(cprop_raw.get("label") or "").strip()
                cprop_scale = float(cprop_raw.get("scale", 1.0))

            arrow = str(beat.get("arrow") or "right").strip().lower()
            arrow_color = "#FF3B30" if arrow in ("down", "crash", "red", "steal", "attack") else "#FFE600"
            if arrow == "vs":
                arrow_el = (
                    f'<div id="{bid}-arr" class="dual-vs" data-layout-ignore>VS</div>'
                )
            elif arrow == "none":
                arrow_el = ""
            else:
                if arrow in ("down", "crash"):
                    arrow_path = "M 18 28 Q 95 16 168 68 M 144 70 L 172 70 L 164 44"
                elif arrow in ("steal", "attack"):
                    arrow_path = "M 170 50 L 22 50 M 46 28 L 18 50 L 46 72"
                else:
                    arrow_path = "M 18 50 L 168 50 M 144 28 L 172 50 L 144 72"
                arrow_el = (
                    f'<svg id="{bid}-arr" class="dual-arrow" viewBox="0 0 190 100" data-layout-ignore>'
                    f'<path d="{arrow_path}" fill="none" stroke="#0B0F17" stroke-width="20" stroke-linecap="round" stroke-linejoin="round" />'
                    f'<path d="{arrow_path}" fill="none" stroke="{arrow_color}" stroke-width="11" stroke-linecap="round" stroke-linejoin="round" />'
                    f'</svg>'
                )

            if cprop_rel:
                center_el = (
                    f'<div id="{bid}-c" class="dual-center">'
                    + (f'<div class="price-tag dual-center-tag">{_esc(cprop_lbl)}</div>' if cprop_lbl else "")
                    + f'<img class="dual-center-prop" style="--s:{cprop_scale:.2f};" src="{_esc(cprop_rel)}" alt="" />'
                    + arrow_el
                    + '</div>'
                )
            else:
                center_el = arrow_el

            badge = str(beat.get("badge") or "").strip()
            bubble = str(beat.get("bubble") or "").strip()
            extra_html = ""
            if bubble:
                extra_html += f'<div class="speech-bubble" data-layout-ignore>{_esc(bubble)}</div>'
            if badge:
                extra_html += f'<div class="float-badge" data-layout-ignore>{_esc(badge)}</div>'

            wrap_cls = "beat-layer dual-wrap dual-with-center" if cprop_rel else "beat-layer dual-wrap"
            dom_blocks.append(
                f'      <div id="{bid}" class="{wrap_cls}">'
                f'<div id="{bid}-l" class="dual-side">'
                + (f'<div class="price-tag">{_esc(l_lbl)}</div>' if l_lbl else "")
                + f'<img class="dual-sticker" src="{_esc(l_rel)}" alt="" /></div>'
                + center_el
                + f'<div id="{bid}-r" class="dual-side">'
                + (f'<div class="price-tag">{_esc(r_lbl)}</div>' if r_lbl else "")
                + f'<img class="dual-sticker" src="{_esc(r_rel)}" alt="" /></div>'
                + extra_html
                + f'</div>'
            )
            mid_t = round(st + min(dur * 0.42, 0.9), 3)
            js_lines.append(f'    tl.set("#{bid}", {{ opacity: 0 }}, 0);')
            js_lines.append(f'    tl.set("#{bid}-l", {{ x: -120, opacity: 0 }}, 0);')
            js_lines.append(f'    tl.set("#{bid}-r", {{ x: 120, opacity: 0 }}, 0);')
            if cprop_rel:
                js_lines.append(f'    tl.set("#{bid}-c", {{ opacity: 0, scale: 0.65, y: 24 }}, 0);')
            elif arrow != "none":
                js_lines.append(f'    tl.set("#{bid}-arr", {{ opacity: 0, scale: 0.6 }}, 0);')
            js_lines.append(f'    tl.set("#{bid}", {{ opacity: 1 }}, {st:.3f});')
            js_lines.append(f'    tl.to("#{bid}-l", {{ x: 0, opacity: 1, duration: 0.28, ease: "back.out(1.4)" }}, {st:.3f});')
            if cprop_rel:
                c_t = round(st + min(dur * 0.24, 0.45), 3)
                js_lines.append(f'    tl.to("#{bid}-c", {{ opacity: 1, scale: 1.0, y: 0, duration: 0.26, ease: "back.out(1.6)" }}, {c_t:.3f});')
            elif arrow != "none":
                js_lines.append(f'    tl.to("#{bid}-arr", {{ opacity: 1, scale: 1.0, duration: 0.24, ease: "back.out(1.6)" }}, {mid_t:.3f});')
            js_lines.append(f'    tl.to("#{bid}-r", {{ x: 0, opacity: 1, duration: 0.28, ease: "back.out(1.4)" }}, {mid_t:.3f});')
            if idx < len(windows) - 1:
                js_lines.append(f'    tl.to("#{bid}", {{ opacity: 0, duration: 0.16 }}, {max(st + 0.12, en - 0.16):.3f});')

        # ---- 模式 3.5：多贴纸同框舞台（2–4 张独立贴纸自由拼对手戏，复用库素材省生图）----
        elif mode == "stage_group":
            raw_items = beat.get("items")
            if not isinstance(raw_items, list) or not (2 <= len(raw_items) <= 4):
                raise ValueError(f"场景 {scene_spec['id']} beat#{idx + 1} stage_group 需要 2–4 项 items")
            badge = str(beat.get("badge") or "").strip()
            bubble = str(beat.get("bubble") or "").strip()
            extra_html = ""
            if bubble:
                extra_html += f'<div class="speech-bubble" data-layout-ignore>{_esc(bubble)}</div>'
            if badge:
                extra_html += f'<div class="float-badge" data-layout-ignore>{_esc(badge)}</div>'

            slot_parts: List[str] = []
            slot_count = len(raw_items)
            for s_i, item in enumerate(raw_items, start=1):
                if not isinstance(item, dict) or not str(item.get("asset") or "").strip():
                    raise ValueError(f"场景 {scene_spec['id']} beat#{idx + 1} stage_group items[{s_i}] 缺少 asset")
                it_rel = _stage_asset(str(item["asset"]).strip(), project_dir, copied_map, root_dir=root_dir)
                it_lbl = str(item.get("label") or "").strip()
                it_role = str(item.get("role") or "").strip().lower()
                it_scale = float(item.get("scale", 0.86 if it_role == "prop" else 1.0))
                it_z = int(item.get("zIndex", 3 if it_role == "prop" else 2))
                role_cls = " group-slot-prop" if it_role == "prop" else ""
                slot_parts.append(
                    f'<div id="{bid}-g{s_i}" class="group-slot{role_cls}" style="z-index:{it_z};">'
                    + (f'<div class="group-label">{_esc(it_lbl)}</div>' if it_lbl else "")
                    + f'<img class="group-sticker" style="--s:{it_scale:.2f};" src="{_esc(it_rel)}" alt="" />'
                    + '</div>'
                )
            grid_cls = "group-wrap-quad" if (is_portrait and slot_count == 4) else f"group-wrap-n{slot_count}"
            dom_blocks.append(
                f'      <div id="{bid}" class="beat-layer group-wrap {grid_cls}">'
                + "".join(slot_parts)
                + extra_html
                + '</div>'
            )
            js_lines.append(f'    tl.set("#{bid}", {{ opacity: 0 }}, 0);')
            step_gap = min(0.22, max(0.08, dur * 0.16))
            for s_i in range(1, slot_count + 1):
                if s_i == 1:
                    init_x = -80
                elif s_i == slot_count:
                    init_x = 80
                else:
                    init_x = 0
                js_lines.append(f'    tl.set("#{bid}-g{s_i}", {{ opacity: 0, x: {init_x}, y: 24, scale: 0.78 }}, 0);')
            js_lines.append(f'    tl.set("#{bid}", {{ opacity: 1 }}, {st:.3f});')
            for s_i in range(1, slot_count + 1):
                at_t = round(st + (s_i - 1) * step_gap, 3)
                js_lines.append(
                    f'    tl.to("#{bid}-g{s_i}", {{ opacity: 1, x: 0, y: 0, scale: 1.0, duration: 0.28, ease: "back.out(1.45)" }}, {at_t:.3f});'
                )
            if idx < len(windows) - 1:
                js_lines.append(f'    tl.to("#{bid}", {{ opacity: 0, duration: 0.16 }}, {max(st + 0.12, en - 0.16):.3f});')

        # ---- 模式 4：亮色舞台无卡片 SVG 折线图 ----
        elif mode == "chart_line":
            direction = str(beat.get("direction") or "up").strip().lower()
            pts = beat.get("points")
            if isinstance(pts, list) and len(pts) >= 2:
                poly_pts = " ".join(f"{float(x):.1f},{float(y):.1f}" for x, y in pts)
            elif direction == "down":
                poly_pts = "60,60 190,95 310,165 440,145 580,275 720,350"
            else:
                poly_pts = "60,340 190,260 280,290 420,170 540,190 710,55"
            stroke_c = "#FF2D20" if direction != "green" else "#16C784"
            start_lbl = str(beat.get("startLabel") or "").strip()
            end_lbl = str(beat.get("endLabel") or "").strip()
            dom_blocks.append(
                f'      <div id="{bid}" class="beat-layer chart-wrap">'
                f'<svg class="clean-chart" viewBox="0 0 800 420">'
                f'<path d="M 48 24 L 48 378 L 760 378" fill="none" stroke="#111827" stroke-width="10" stroke-linecap="round" stroke-linejoin="round" />'
                f'<polyline id="{bid}-line" points="{poly_pts}" fill="none" stroke="{stroke_c}" stroke-width="14" stroke-linecap="round" stroke-linejoin="round" />'
                f'</svg>'
                + (f'<div class="chart-tag chart-start">{_esc(start_lbl)}</div>' if start_lbl else "")
                + (f'<div class="chart-tag chart-end" id="{bid}-end">{_esc(end_lbl)}</div>' if end_lbl else "")
                + '</div>'
            )
            draw_dur = round(min(1.15, max(0.35, dur * 0.65)), 3)
            js_lines.append(f'    tl.set("#{bid}", {{ opacity: 0 }}, 0);')
            js_lines.append(f'    tl.set("#{bid}-line", {{ strokeDasharray: 1400, strokeDashoffset: 1400 }}, 0);')
            if end_lbl:
                js_lines.append(f'    tl.set("#{bid}-end", {{ opacity: 0, scale: 0.7 }}, 0);')
            js_lines.append(f'    tl.to("#{bid}", {{ opacity: 1, duration: 0.16 }}, {st:.3f});')
            js_lines.append(
                f'    tl.to("#{bid}-line", {{ strokeDashoffset: 0, duration: {draw_dur:.3f}, ease: "power2.out" }}, {st + 0.08:.3f});'
            )
            if end_lbl:
                js_lines.append(
                    f'    tl.to("#{bid}-end", {{ opacity: 1, scale: 1.0, duration: 0.22, ease: "back.out(1.7)" }}, {st + draw_dur * 0.75:.3f});'
                )
            if idx < len(windows) - 1:
                js_lines.append(f'    tl.to("#{bid}", {{ opacity: 0, duration: 0.16 }}, {max(st + 0.12, en - 0.16):.3f});')

        # ---- 模式 5：模糊背景（或黑底发光道具）+ 粗描边大字重击 ----
        elif mode == "blur_impact":
            lines_list = beat.get("lines")
            if isinstance(lines_list, list) and lines_list:
                cards = [str(x).strip() for x in lines_list if str(x).strip()]
            else:
                cards = [str(beat.get("text") or "").strip()]
            glow_ref = str(beat.get("glowAsset") or "").strip()
            glow_html = ""
            if glow_ref:
                glow_rel = _stage_asset(glow_ref, project_dir, copied_map, root_dir=root_dir)
                glow_html = f'<img id="{bid}-glow" class="glow-prop" src="{_esc(glow_rel)}" alt="" />'
                dom_blocks.append(f'      <div id="{bid}-gwrap" class="beat-layer center-wrap">{glow_html}</div>')
                js_lines.append(f'    tl.set("#{bid}-gwrap", {{ opacity: 0 }}, 0);')
                js_lines.append(f'    tl.to("#{bid}-gwrap", {{ opacity: 1, duration: 0.18 }}, {st:.3f});')
                if idx < len(windows) - 1:
                    js_lines.append(f'    tl.to("#{bid}-gwrap", {{ opacity: 0, duration: 0.16 }}, {max(st + 0.12, en - 0.16):.3f});')

            seg = dur / max(1, len(cards))
            style_cls = "impact-brush" if beat.get("style") == "brush" else "impact-bold"
            for c_i, c_txt in enumerate(cards):
                cid = f"{bid}-c{c_i + 1}"
                c_st = round(st + c_i * seg, 3)
                c_en = round(st + (c_i + 1) * seg, 3)
                dom_blocks.append(
                    f'      <div id="{cid}" class="beat-layer impact-wrap">'
                    f'<div class="impact-text {style_cls}">{_esc(c_txt)}</div></div>'
                )
                js_lines.append(f'    tl.set("#{cid}", {{ opacity: 0, x: 90, scaleX: 1.12, filter: "blur(10px)" }}, 0);')
                js_lines.append(
                    f'    tl.to("#{cid}", {{ opacity: 1, x: 0, scaleX: 1.0, filter: "blur(0px)", duration: 0.18, ease: "power3.out" }}, {c_st:.3f});'
                )
                js_lines.append(
                    f'    tl.to("#{cid}", {{ opacity: 0, scaleX: 1.16, filter: "blur(12px)", duration: 0.10, ease: "power2.in" }}, {max(c_st + 0.10, c_en - 0.10):.3f});'
                )

        # ---- 模式 6：模糊背景金币/道具雨 ----
        elif mode == "coin_rain":
            particle_ref = str(beat.get("asset") or DEFAULT_COIN_FALLBACK).strip()
            p_rel = _stage_asset(particle_ref, project_dir, copied_map, root_dir=root_dir)
            count = max(6, min(20, int(beat.get("count", 14))))
            drops = []
            for d_i in range(count):
                left_pct = round(8 + (d_i * 84.0 / max(1, count - 1)) + ((d_i % 3) - 1) * 2.5, 1)
                size_px = 68 + (d_i % 4) * 18
                drops.append(
                    f'<div class="rain-drop {bid}-drop" data-layout-ignore style="left:{left_pct}%;width:{size_px}px;height:{size_px}px;background-image:url(\'{_esc(p_rel)}\');"></div>'
                )
            dom_blocks.append(f'      <div id="{bid}" class="beat-layer rain-wrap">{"".join(drops)}</div>')
            js_lines.append(f'    tl.set("#{bid}", {{ opacity: 0 }}, 0);')
            js_lines.append(f'    tl.set(".{bid}-drop", {{ y: -140, rotation: -25, opacity: 0 }}, 0);')
            js_lines.append(f'    tl.to("#{bid}", {{ opacity: 1, duration: 0.16 }}, {st:.3f});')
            js_lines.append(
                f'    tl.to(".{bid}-drop", {{ y: {height + 140}, rotation: 260, opacity: 1, duration: {min(2.2, max(0.8, dur * 0.85)):.3f}, stagger: 0.08, ease: "none" }}, {st:.3f});'
            )
            if idx < len(windows) - 1:
                js_lines.append(f'    tl.to("#{bid}", {{ opacity: 0, duration: 0.18 }}, {max(st + 0.12, en - 0.18):.3f});')

        # ---- 模式 7：可选深墨绿粉笔黑板 ----
        elif mode == "blackboard":
            bb_title = str(beat.get("title") or "本期复盘要点").strip()
            bb_points = [str(p).strip() for p in (beat.get("points") or []) if str(p).strip()]
            if not bb_points:
                bb_points = [ln["narration"] for ln in (scene_spec.get("lines") or [])[:3]]
            li_html = "".join(
                f'<li id="{bid}-p{pi + 1}" class="bb-item"><span class="bb-check">✔</span><span>{_esc(pt)}</span></li>'
                for pi, pt in enumerate(bb_points)
            )
            dom_blocks.append(
                f'      <div id="{bid}" class="beat-layer bb-wrap">'
                f'<div class="bb-board"><div class="bb-title">{_esc(bb_title)}</div><ul class="bb-list">{li_html}</ul></div></div>'
            )
            js_lines.append(f'    tl.set("#{bid}", {{ opacity: 0, scale: 0.94 }}, 0);')
            js_lines.append(f'    tl.to("#{bid}", {{ opacity: 1, scale: 1.0, duration: 0.30, ease: "power2.out" }}, {st:.3f});')
            step = dur / max(1, len(bb_points))
            for pi in range(len(bb_points)):
                js_lines.append(f'    tl.set("#{bid}-p{pi + 1}", {{ opacity: 0, x: -24 }}, 0);')
                js_lines.append(
                    f'    tl.to("#{bid}-p{pi + 1}", {{ opacity: 1, x: 0, duration: 0.26, ease: "power2.out" }}, {st + pi * step + 0.10:.3f});'
                )

    bg_dom = f'    <div id="stage-bg" class="stage-bg" style="background-image: url(\'{_esc(bg_rel)}\');"></div>\n' if bg_rel else ""

    html_out = f"""<template>
  <style>
{font_face_css}    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    #root {{
      position: absolute; inset: 0; overflow: hidden; background: #000000;
      font-family: {body_font};
    }}
    .stage-bg {{
      position: absolute; inset: -24px; background-size: cover; background-position: center;
      will-change: transform, filter;
    }}
    .black-curtain {{
      position: absolute; inset: 0; background: #000000; z-index: 4; opacity: 0;
    }}
    .stage-safe {{
      position: absolute; {stage_bounds} z-index: 10;
      display: flex; align-items: center; justify-content: center;
    }}
    .beat-layer {{
      position: absolute; inset: 0; display: flex; align-items: center; justify-content: center;
      pointer-events: none;
    }}
    /* 居中大贴纸（无白刀模边、轻自然投影） */
    .center-wrap {{ flex-direction: column; gap: 18px; }}
    .hero-sticker {{
      width: {sticker_max_w}; height: {sticker_max_h}; object-fit: contain;
      transform: scale(var(--s, 1));
      filter: drop-shadow(0 18px 26px rgba(0, 22, 42, 0.42));
    }}
    .speech-bubble {{
      position: absolute; right: 6%; top: 14%; max-width: 44%;
      background: #FFFFFF; color: #111827; border: 6px solid #111827; border-radius: 42px;
      padding: 20px 34px; font-size: 54px; font-weight: 900; text-align: center;
      box-shadow: 0 12px 24px rgba(0, 0, 0, 0.25);
    }}
    .float-badge {{
      position: absolute; top: 6%; left: 50%; transform: translateX(-50%);
      font-size: 112px; font-weight: 900; color: #FFE600;
      -webkit-text-stroke: 6px #111827; paint-order: stroke fill;
      text-shadow: 0 10px 24px rgba(0, 0, 0, 0.55); white-space: nowrap;
    }}
    /* 双贴纸交互 */
    .dual-wrap {{ justify-content: space-evenly; gap: 24px; padding: 0 24px; }}
    .dual-side {{ display: flex; flex-direction: column; align-items: center; gap: 14px; }}
    .dual-sticker {{
      width: {dual_max_w}; height: {dual_max_h}; object-fit: contain;
      filter: drop-shadow(0 16px 24px rgba(0, 22, 42, 0.42));
    }}
    .price-tag {{
      font-size: 62px; font-weight: 900; color: #FFE600;
      -webkit-text-stroke: 5px #111827; paint-order: stroke fill;
      text-shadow: 0 6px 14px rgba(0, 0, 0, 0.45);
    }}
    .dual-arrow {{ width: 196px; height: 104px; flex-shrink: 0; filter: drop-shadow(0 6px 12px rgba(0,0,0,0.55)); }}
    .dual-vs {{
      font-size: 92px; font-weight: 900; font-style: italic; color: #FFE600; flex-shrink: 0;
      -webkit-text-stroke: 8px #0B0F17; paint-order: stroke fill;
      text-shadow: 0 8px 18px rgba(0, 0, 0, 0.65);
    }}
    .dual-with-center .dual-sticker {{
      width: {"290px" if is_portrait else "430px"}; height: {"380px" if is_portrait else "450px"};
    }}
    .dual-center {{
      display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 10px;
      flex-shrink: 0;
    }}
    .dual-center-prop {{
      width: {"230px" if is_portrait else "310px"}; height: {"230px" if is_portrait else "310px"};
      object-fit: contain; transform: scale(var(--s, 1));
      filter: drop-shadow(0 14px 22px rgba(0, 22, 42, 0.45));
    }}
    .dual-center-tag {{ font-size: 46px; }}
    /* 多贴纸同框舞台（stage_group：2–4 张独立贴纸同屏演对手戏） */
    .group-wrap {{ justify-content: space-evenly; align-items: center; gap: 20px; padding: 0 24px; }}
    .group-wrap-quad {{ display: grid; grid-template-columns: repeat(2, 1fr); place-items: center; gap: 18px; }}
    .group-slot {{ display: flex; flex-direction: column; align-items: center; gap: 10px; position: relative; }}
    .group-sticker {{
      width: {"270px" if is_portrait else "420px"}; height: {"370px" if is_portrait else "460px"};
      object-fit: contain; transform: scale(var(--s, 1));
      filter: drop-shadow(0 16px 24px rgba(0, 22, 42, 0.42));
    }}
    .group-wrap-n4 .group-sticker {{
      width: {"240px" if is_portrait else "340px"}; height: {"290px" if is_portrait else "400px"};
    }}
    .group-slot-prop .group-sticker {{
      width: {"220px" if is_portrait else "320px"}; height: {"260px" if is_portrait else "340px"};
    }}
    .group-label {{
      font-size: 46px; font-weight: 900; color: #FFE600; white-space: nowrap;
      -webkit-text-stroke: 4px #111827; paint-order: stroke fill;
      text-shadow: 0 6px 14px rgba(0, 0, 0, 0.45);
    }}
    /* 无卡片纯折线 */
    .chart-wrap {{ position: absolute; inset: 0; }}
    .clean-chart {{ width: 76%; max-width: 1060px; height: auto; filter: drop-shadow(0 6px 14px rgba(255,255,255,0.45)); }}
    .chart-tag {{
      position: absolute; font-size: 54px; font-weight: 900; color: #FFE600;
      -webkit-text-stroke: 5px #111827; paint-order: stroke fill;
    }}
    .chart-start {{ left: 16%; bottom: 18%; }}
    .chart-end {{ right: 14%; top: 18%; }}
    /* 纯黑底红晕毛笔大字（片头 Hook & 片尾金句） */
    .hook-wrap {{ z-index: 20; }}
    .hook-ghost {{
      position: absolute; font-family: {brush_font}; font-size: {hook_font_px}px; line-height: 1.25;
      color: #282C30; transform: scale(1.14) translate(-4px, -2px); text-align: center;
      max-width: 90%; opacity: 0.32;
    }}
    .hook-main {{
      position: relative; font-family: {brush_font}; font-size: {hook_font_px}px; line-height: 1.25;
      text-align: center; max-width: 90%; -webkit-text-stroke: 5px #000000; paint-order: stroke fill;
    }}
    .hook-red {{ color: #FF3B30; text-shadow: 0 0 22px rgba(255, 59, 48, 0.85), 0 0 46px rgba(255, 59, 48, 0.45); }}
    .hook-white {{ color: #FFFFFF; text-shadow: 0 0 24px rgba(240, 62, 50, 0.90), 0 0 48px rgba(255, 110, 90, 0.55); }}
    /* 模糊底/黑底发光道具 + 三连冲击大字 */
    .glow-prop {{
      max-width: 680px; max-height: 680px; object-fit: contain;
      filter: blur(5px) drop-shadow(0 0 42px rgba(255, 210, 60, 0.85)); opacity: 0.92;
    }}
    .impact-wrap {{ z-index: 22; }}
    .impact-text {{
      max-width: 92%; text-align: center; line-height: 1.26; color: #FFFFFF;
      -webkit-text-stroke: 8px #0F172A; paint-order: stroke fill;
      text-shadow: 0 12px 28px rgba(0, 0, 0, 0.78);
    }}
    .impact-bold {{ font-size: {impact_font_px}px; font-weight: 900; letter-spacing: 2px; }}
    .impact-brush {{ font-family: {brush_font}; font-size: {impact_font_px + 12}px; font-weight: 400; letter-spacing: 3px; }}
    /* 金币雨 */
    .rain-wrap {{ inset: -120px 0 0 0; overflow: hidden; }}
    .rain-drop {{ position: absolute; top: 0; background-size: contain; background-position: center; background-repeat: no-repeat; filter: drop-shadow(0 8px 14px rgba(0,0,0,0.35)); }}
    /* 可选实木粉笔黑板 */
    .bb-wrap {{ z-index: 20; }}
    .bb-board {{
      width: 86%; max-width: 1420px; background: #173B2E; border: 18px solid #7A4E2D; border-radius: 18px;
      padding: 46px 56px; box-shadow: 0 24px 60px rgba(0, 0, 0, 0.78), inset 0 0 40px rgba(0, 0, 0, 0.35);
    }}
    .bb-title {{
      font-family: {brush_font}; font-size: 64px; color: #FFE600; text-align: center; margin-bottom: 34px;
    }}
    .bb-list {{ list-style: none; display: flex; flex-direction: column; gap: 26px; }}
    .bb-item {{
      display: flex; align-items: flex-start; gap: 20px; font-size: 42px; line-height: 1.4;
      color: #F8FAFC; font-weight: 700;
    }}
    .bb-check {{ color: #4ADE80; flex-shrink: 0; }}
  </style>
  <div id="root" data-composition-id="{_esc(dom_id)}" data-width="{width}" data-height="{height}" data-duration="{scene_dur:.2f}" data-fps="{DEFAULT_FPS}">
    <svg width="0" height="0" style="position:absolute;">
      <defs>
        <filter id="hf-blur-x"><feGaussianBlur in="SourceGraphic" stdDeviation="20 0" /></filter>
        <filter id="hf-blur-y"><feGaussianBlur in="SourceGraphic" stdDeviation="0 22" /></filter>
        <filter id="hf-brush-grunge">
          <feTurbulence type="fractalNoise" baseFrequency="0.045" numOctaves="2" result="n" />
          <feDisplacementMap in="SourceGraphic" in2="n" scale="3.5" xChannelSelector="R" yChannelSelector="G" />
        </filter>
      </defs>
    </svg>
{bg_dom}    <div id="black-curtain" class="black-curtain"></div>
    <div class="stage-safe">
{os.linesep.join(dom_blocks)}
    </div>
  </div>
  <script>
    window.__timelines = window.__timelines || {{}};
    const tl = gsap.timeline({{ paused: true }});
{os.linesep.join(js_lines)}
    window.__timelines["{dom_id}"] = tl;
  </script>
</template>
"""
    return html_out, sfx_events


def _emit_motion_js(
    js_lines: List[str],
    bid: str,
    motion: str,
    st: float,
    en: float,
    *,
    is_last: bool,
) -> None:
    dur = round(max(0.12, en - st), 3)
    exit_at = round(max(st + 0.14, en - 0.16), 3)
    if motion == "slide_blur":
        js_lines.append(f'    tl.set("#{bid}", {{ opacity: 0, x: -340, scaleX: 1.14, filter: "blur(12px)" }}, 0);')
        js_lines.append(
            f'    tl.to("#{bid}", {{ opacity: 1, x: 0, scaleX: 1.0, filter: "blur(0px)", duration: 0.24, ease: "power3.out" }}, {st:.3f});'
        )
        if not is_last:
            js_lines.append(
                f'    tl.to("#{bid}", {{ opacity: 0, x: 260, scaleX: 1.14, filter: "blur(12px)", duration: 0.14, ease: "power2.in" }}, {exit_at:.3f});'
            )
    elif motion == "drop_smash":
        js_lines.append(f'    tl.set("#{bid}", {{ opacity: 0, y: -560, scaleY: 1.16, filter: "blur(12px)" }}, 0);')
        js_lines.append(
            f'    tl.to("#{bid}", {{ opacity: 1, y: 0, scaleY: 1.0, filter: "blur(0px)", duration: 0.28, ease: "back.out(1.4)" }}, {st:.3f});'
        )
        js_lines.append(
            f'    tl.to(".stage-safe", {{ y: 12, duration: 0.06, yoyo: true, repeat: 1 }}, {st + 0.22:.3f});'
        )
        if not is_last:
            js_lines.append(f'    tl.to("#{bid}", {{ opacity: 0, duration: 0.16 }}, {exit_at:.3f});')
    elif motion == "pop_bounce":
        js_lines.append(f'    tl.set("#{bid}", {{ opacity: 0, scale: 0.55 }}, 0);')
        js_lines.append(
            f'    tl.to("#{bid}", {{ opacity: 1, scale: 1.0, duration: 0.28, ease: "back.out(1.65)" }}, {st:.3f});'
        )
        if not is_last:
            js_lines.append(f'    tl.to("#{bid}", {{ opacity: 0, scale: 0.92, duration: 0.16 }}, {exit_at:.3f});')
    elif motion == "pan_across":
        js_lines.append(f'    tl.set("#{bid}", {{ opacity: 0, x: -380 }}, 0);')
        js_lines.append(f'    tl.to("#{bid}", {{ opacity: 1, duration: 0.14 }}, {st:.3f});')
        js_lines.append(
            f'    tl.to("#{bid}", {{ x: 360, duration: {max(0.4, dur - 0.14):.3f}, ease: "none" }}, {st:.3f});'
        )
        if not is_last:
            js_lines.append(f'    tl.to("#{bid}", {{ opacity: 0, duration: 0.16 }}, {exit_at:.3f});')
    elif motion == "zoom_hold":
        js_lines.append(f'    tl.set("#{bid}", {{ opacity: 0, scale: 0.92 }}, 0);')
        js_lines.append(f'    tl.to("#{bid}", {{ opacity: 1, duration: 0.20 }}, {st:.3f});')
        js_lines.append(
            f'    tl.to("#{bid}", {{ scale: 1.07, duration: {dur:.3f}, ease: "none" }}, {st:.3f});'
        )
        if not is_last:
            js_lines.append(f'    tl.to("#{bid}", {{ opacity: 0, duration: 0.16 }}, {exit_at:.3f});')
    else:  # fade
        js_lines.append(f'    tl.set("#{bid}", {{ opacity: 0 }}, 0);')
        js_lines.append(f'    tl.to("#{bid}", {{ opacity: 1, duration: 0.20 }}, {st:.3f});')
        if not is_last:
            js_lines.append(f'    tl.to("#{bid}", {{ opacity: 0, duration: 0.16 }}, {exit_at:.3f});')


def build_storyboard_schema() -> Dict[str, Any]:
    """返回 storyboard.json 的紧凑结构说明（供 `--print-schema`）。

    目的：把「合法结构 / 合法 mode / 合法 motion」直接打印在 CLI 上，
    免得每次都要翻源码或外部文档去猜字段名与取值范围。
    """
    return {
        "schemaVersion": "2.0-sticker-stage",
        "topLevel": {
            "schemaVersion": "str，固定 '2.0-sticker-stage'",
            "orientation": "str，landscape | portrait（缺省 landscape）",
            "scenes": "list[scene]，必填且非空",
        },
        "scene": {
            "id": "str，必须与 chassis-manifest.json 的 scenes[].id 一致",
            "background": "str，亮色全景背景图路径；black_hook / blackboard 留空字符串",
            "beats": "list[beat]，必填",
        },
        "beat": {
            "id": "str，缺省自动生成 '<sceneId>#B01'",
            "fromLine": "int，timeline.json 行号（闭区间起点）",
            "toLine": "int，缺省等于 fromLine",
            "mode": "str，必填，取值见 allowedModes",
            "motion": "str，可选，取值见 allowedMotions",
            "asset": "str，前景贴纸路径（center_sticker / coin_rain / blur_impact 等）",
            "glowAsset": "str，可选，发光道具贴纸（blur_impact 的 black_glow 底）",
            "left": "{asset, label}（dual_interact 左侧）",
            "right": "{asset, label}（dual_interact 右侧）",
            "centerProp": "str | {asset, label?, scale?}（dual_interact 可选中间道具贴纸，同框演对手戏）",
            "arrow": "str（dual_interact 中间箭头/徽章，如 'vs' 或 'none'）",
            "items": "list[{asset, label?, role?, scale?, zIndex?}]（stage_group 2–4 张独立贴纸同框舞台，role='prop' 缩小居中突出道具）",
            "bubble": "str，对话气泡文案",
            "badge": "str，悬浮大标签",
            "quotes": "list[str]（black_hook 毛笔大字）",
            "lines": "list[str]（blur_impact 三连冲击大字）",
            "points": "list[str]（blackboard 防坑清单）",
            "tone": "str，red | white（black_hook 色调）",
            "backdrop": "str，blur | black_glow（blur_impact 底）",
            "direction": "str，up | down（chart_line 走向）",
            "count": "int（coin_rain 粒子数）",
            "sfx": "str，可选，指定音效文件名覆盖默认",
        },
        "allowedModes": sorted(VALID_MODES),
        "allowedMotions": sorted(VALID_MOTIONS),
        "minimalExample": {
            "schemaVersion": "2.0-sticker-stage",
            "orientation": "landscape",
            "scenes": [
                {
                    "id": "scene-01-hook",
                    "background": "",
                    "beats": [
                        {
                            "id": "S01B01",
                            "fromLine": 1,
                            "toLine": 1,
                            "mode": "black_hook",
                            "tone": "red",
                            "quotes": ["开场钩子句"],
                        }
                    ],
                },
                {
                    "id": "scene-02-body",
                    "background": "assets/bikini-bottom/backgrounds/PNG3.png",
                    "beats": [
                        {
                            "id": "S02B01",
                            "fromLine": 2,
                            "toLine": 2,
                            "mode": "center_sticker",
                            "motion": "pop_bounce",
                            "asset": "assets/bikini-bottom/props/scene_stickers/scene_example.png",
                            "assetKind": "scene",
                            "need": "本句旁白",
                        }
                    ],
                },
            ],
        },
        "notes": [
            "body beat = mode 不属于 {black_hook, blackboard} 的 beat；纯文字 blur_impact 屏占比上限 25%。",
            "同一张贴纸全片最多复用 2 次，且相邻两个 body beat 不得复用同一张。",
            "coin_rain 的台词必须命中金钱/收益语境，且不得命中作废/赖账/拦截类否定语境。",
            "先用 --emit-template 导出带精确句号与旁白的骨架，再填 asset / motion。",
        ],
    }


def emit_storyboard_template(manifest_path: Path, out_path: Path) -> Dict[str, Any]:
    """根据 chassis-manifest.json 导出带精确句号与旁白的声明式 storyboard.json 骨架。"""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    scenes_out: List[Dict[str, Any]] = []
    raw_scenes = manifest.get("scenes") or []
    for idx, sc in enumerate(raw_scenes):
        sid = sc["id"]
        lines = sc.get("lines") or []
        if idx == 0:
            scenes_out.append({
                "id": sid,
                "background": "",
                "beats": [{
                    "id": f"S{idx + 1:02d}B01",
                    "fromLine": sc["fromLine"],
                    "toLine": sc["toLine"],
                    "mode": "black_hook",
                    "tone": "red",
                    "quotes": [ln["narration"] for ln in lines],
                }],
            })
        elif idx == len(raw_scenes) - 1:
            scenes_out.append({
                "id": sid,
                "background": "",
                "beats": [{
                    "id": f"S{idx + 1:02d}B01",
                    "fromLine": sc["fromLine"],
                    "toLine": sc["toLine"],
                    "mode": "black_hook",
                    "tone": "white",
                    "quotes": [ln["narration"] for ln in lines],
                    "_comment": "默认首尾呼应黑底红晕毛笔金句；需防坑清单截屏收藏时可改 mode='blackboard' 并填 points",
                }],
            })
        else:
            default_bg = (
                "assets/bikini-bottom/backgrounds/PNG3.png"
                if idx <= len(raw_scenes) // 2
                else "assets/bikini-bottom/backgrounds/PNG7.png"
            )
            beats = []
            for b_i, ln in enumerate(lines, start=1):
                beats.append({
                    "id": f"S{idx + 1:02d}B{b_i:02d}",
                    "fromLine": ln["index"],
                    "toLine": ln["index"],
                    "mode": "center_sticker",
                    "motion": "pop_bounce",
                    "asset": "",
                    "assetKind": "scene",
                    "need": ln["narration"],
                })
            scenes_out.append({
                "id": sid,
                "background": default_bg,
                "beats": beats,
            })

    template = {
        "schemaVersion": "2.0-sticker-stage",
        "orientation": manifest.get("orientation", "landscape"),
        "scenes": scenes_out,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(template, ensure_ascii=False, indent=2), encoding="utf-8")
    return template


def compile_storyboard(
    *,
    storyboard_path: Path,
    manifest_path: Path,
    project_dir: Path,
    skip_existing: bool = False,
    emit_sfx_json: Optional[Path] = None,
    strict_audit: bool = True,
    root_dir: Path = ROOT_DIR,
) -> Dict[str, Any]:
    """将 storyboard.json 编译为 project/compositions/scene-*.html 并自动补齐引用素材。"""
    sb = json.loads(storyboard_path.read_text(encoding="utf-8-sig"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))

    audit_res = validate_storyboard_quality(sb, manifest)
    if strict_audit and not audit_res["ok"]:
        raise ValueError(
            "storyboard 静态防偷懒/防跑题门禁未通过：\n  - " + "\n  - ".join(audit_res["errors"])
        )

    width = int(manifest.get("width", 1920))
    height = int(manifest.get("height", 1080))
    orientation = str(manifest.get("orientation", "landscape"))
    font_file = str((manifest.get("staticAssets") or {}).get("fontFile") or "assets/fonts/font_0.woff2")

    spec_by_id = {sc["id"]: sc for sc in (manifest.get("scenes") or [])}
    sb_scenes = sb.get("scenes") or []
    if not sb_scenes:
        raise ValueError("storyboard.json 缺少非空 scenes 数组")

    comp_dir = project_dir / "compositions"
    comp_dir.mkdir(parents=True, exist_ok=True)

    copied_map: Dict[str, str] = {}
    written: List[str] = []
    skipped: List[str] = []
    all_sfx: List[Dict[str, Any]] = []

    for sc_sb in sb_scenes:
        sid = str(sc_sb.get("id") or "").strip()
        if sid not in spec_by_id:
            raise ValueError(f"storyboard 场次 id={sid!r} 不在 chassis-manifest.json 中: {sorted(spec_by_id)}")
        sc_spec = spec_by_id[sid]
        out_file = project_dir / sc_spec["compositionSrc"]
        if skip_existing and out_file.exists():
            skipped.append(sc_spec["compositionSrc"])
            continue

        html_text, sc_sfx = _render_scene_html(
            sc_sb,
            sc_spec,
            width=width,
            height=height,
            orientation=orientation,
            font_file=font_file,
            project_dir=project_dir,
            copied_map=copied_map,
            root_dir=root_dir,
        )
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text(html_text, encoding="utf-8")
        written.append(sc_spec["compositionSrc"])
        all_sfx.extend(sc_sfx)

    sfx_out_str = None
    if emit_sfx_json is not None:
        all_sfx.sort(key=lambda e: e["atSec"])
        emit_sfx_json.parent.mkdir(parents=True, exist_ok=True)
        emit_sfx_json.write_text(json.dumps(all_sfx, ensure_ascii=False, indent=2), encoding="utf-8")
        sfx_out_str = str(emit_sfx_json.resolve())

    return {
        "ok": True,
        "projectDir": str(project_dir.resolve()),
        "orientation": orientation,
        "writtenScenes": written,
        "skippedScenes": skipped,
        "stagedAssets": sorted(set(copied_map.values())),
        "sfxCount": len(all_sfx),
        "sfxJson": sfx_out_str,
        "qualityAudit": audit_res,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="声明式比奇堡贴纸舞台编译器（HyperFrames）")
    ap.add_argument("--manifest", required=False, default="", help="build_hf_chassis.py 产出的 chassis-manifest.json（--print-schema 时可省略）")
    ap.add_argument("--storyboard", default="", help="AI 导演编写的 storyboard.json")
    ap.add_argument("--print-schema", action="store_true", help="打印 storyboard.json 合法结构/可用 mode/motion 与最小示例 JSON 后 exit 0，无需 --manifest / --storyboard")
    ap.add_argument("--project-dir", default="", help="目标 HyperFrames project/ 目录（留空取 manifest 所在目录）")
    ap.add_argument("--emit-template", default="", help="仅导出 storyboard.template.json 骨架并退出")
    ap.add_argument("--skip-existing", action="store_true", help="跳过已存在的 scene-*.html，避免覆盖手改场")
    ap.add_argument("--emit-sfx-json", default="", help="自动导出与贴纸动作对齐的 sfx-plan.json 路径")
    ap.add_argument("--audit-only", action="store_true", help="仅运行 storyboard 静态质量门禁并输出 JSON（不编译）")
    ap.add_argument("--no-strict-audit", action="store_true", help="将静态防偷懒门禁降级为告警（仅特殊排障用）")
    args = ap.parse_args(argv)

    # --print-schema 必须最先处理：不依赖 --manifest / --storyboard，纯打印后 exit 0。
    if args.print_schema:
        print(json.dumps(build_storyboard_schema(), ensure_ascii=False, indent=2))
        return 0

    if not args.manifest:
        ap.error("请提供 --manifest（或使用 --print-schema 查看 storyboard.json 结构）")

    manifest_path = Path(args.manifest)
    if args.emit_template:
        tpl = emit_storyboard_template(manifest_path, Path(args.emit_template))
        print(json.dumps({"ok": True, "templatePath": str(Path(args.emit_template).resolve()), "sceneCount": len(tpl["scenes"])}, ensure_ascii=False, indent=2))
        return 0

    if not args.storyboard:
        ap.error("请提供 --storyboard 或 --emit-template")

    if args.audit_only:
        sb = json.loads(Path(args.storyboard).read_text(encoding="utf-8-sig"))
        mf = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        audit = validate_storyboard_quality(sb, mf)
        print(json.dumps(audit, ensure_ascii=False, indent=2))
        return 0 if audit["ok"] else 1

    proj_dir = Path(args.project_dir) if args.project_dir else manifest_path.parent
    res = compile_storyboard(
        storyboard_path=Path(args.storyboard),
        manifest_path=manifest_path,
        project_dir=proj_dir,
        skip_existing=bool(args.skip_existing),
        emit_sfx_json=Path(args.emit_sfx_json) if args.emit_sfx_json else None,
        strict_audit=not bool(args.no_strict_audit),
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

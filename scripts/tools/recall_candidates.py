#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""recall_candidates.py — 防乌龙视觉召回与候选图板拼图器（Visual-in-the-Loop）

定位：
  脚本只做“找候选 + 拼 1 张带编号的 candidate_sheet.jpg + 给缺口打包 2x2 生图提示词”，
  绝不擅自做自动替换决策；由 AI 导演 1 次读图肉眼选定编号，眼见为实再写入 storyboard.json。

两条硬分流（彻底杜绝关键词碰瓷）：
  1. kind == "scene"（专属剧情情景贴纸）：仅精确匹配历史已入库的 scene_sticker 分类，
     绝不拿零散道具或普通立绘凑数；未命中直接标 NEW 并打包 2x2 情景生图提示词。
  2. kind in ("prop", "character", "background")：调用 build_asset_catalog.query_catalog
     召回 Top N 非黑名单候选，拼进 candidate_sheet.jpg 供 AI 肉眼拍板。

用法示例：
  python scripts/tools/recall_candidates.py \
    --requests-json "output/2026-12-07-选题/asset_requests.json" \
    --out-dir "output/2026-12-07-选题/recall"
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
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
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from build_asset_catalog import CATALOG_PATH, MANIFEST_PATH, build_catalog, query_catalog  # noqa: E402
from sticker_ingest import build_scene_sheet_prompt  # noqa: E402

# 已知服装/画风与新一代 1024px 白衣情景贴纸冲突的旧库文件（召回降权 + 红标警示）
LEGACY_COSTUME_RISK_FILES = {
    "sandy_cheeks_explaining_discovery.png",
}


def _classify_tier(rel_path: str) -> str:
    norm = (rel_path or "").replace("\\", "/").lower()
    if any(norm.endswith(f) for f in LEGACY_COSTUME_RISK_FILES):
        return "LEGACY-RISK"
    if "props/scene_stickers/" in norm:
        return "SCENE-HD"
    return "LEGACY"


def _load_font(size: int = 18) -> ImageFont.FreeTypeFont:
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


def _load_catalog_and_manifest(
    catalog_path: Optional[Path] = None,
    manifest_path: Optional[Path] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    c_path = catalog_path or Path(CATALOG_PATH)
    m_path = manifest_path or Path(MANIFEST_PATH)
    manifest: Dict[str, Any] = {}
    if m_path.exists():
        manifest = json.loads(m_path.read_text(encoding="utf-8-sig"))
    if c_path.exists():
        catalog = json.loads(c_path.read_text(encoding="utf-8-sig"))
    elif m_path.exists():
        catalog, _w, _u = build_catalog()
    else:
        raise FileNotFoundError(f"资产目录与清单均不存在: {c_path}")
    return catalog, manifest


def _resolve_disk_path(rel_path: str, root_dir: Path = ROOT_DIR) -> Optional[Path]:
    if not rel_path:
        return None
    norm = rel_path.replace("\\", "/").lstrip("/")
    candidates = [
        root_dir / norm,
        root_dir / "assets" / "bikini-bottom" / norm,
    ]
    for p in candidates:
        if p.exists() and p.is_file():
            return p
    return None


def _normalize_rel_path(disk_path: Path, root_dir: Path = ROOT_DIR) -> str:
    try:
        return disk_path.resolve().relative_to(root_dir.resolve()).as_posix()
    except ValueError:
        return disk_path.as_posix()


def _recall_one(
    req: Dict[str, Any],
    catalog: Dict[str, Any],
    manifest: Dict[str, Any],
    *,
    max_per_slot: int = 4,
    root_dir: Path = ROOT_DIR,
) -> Dict[str, Any]:
    slot_id = str(req.get("id") or "").strip()
    kind = str(req.get("kind") or "prop").strip().lower()
    query = str(req.get("query") or "").strip()
    character = str(req.get("character") or "").strip()
    desc = str(req.get("desc") or query or slot_id).strip()

    blacklist = set(catalog.get("blacklist") or [])
    prop_index = catalog.get("prop_index") or {}
    hits: List[Dict[str, str]] = []
    seen_paths: set[str] = set()

    def _add_hit(asset_id: str, rel_path: str, label: str = "") -> None:
        if len(hits) >= max_per_slot:
            return
        disk = _resolve_disk_path(rel_path, root_dir)
        if disk is None:
            return
        norm = _normalize_rel_path(disk, root_dir)
        if norm in seen_paths:
            return
        seen_paths.add(norm)
        tier = _classify_tier(norm)
        hits.append({
            "id": asset_id,
            "path": norm,
            "diskPath": str(disk),
            "label": label or asset_id,
            "tier": tier,
        })

    if kind == "scene":
        # 严格防乌龙：情景贴纸只精确匹配历史已入库的 scene_sticker，绝不拿零散道具/立绘碰瓷
        q_low = query.lower()
        for pid, meta in prop_index.items():
            if pid in blacklist or meta.get("blacklisted"):
                continue
            if meta.get("category") != "scene_sticker":
                continue
            name_zh = str(meta.get("name_zh") or "").lower()
            tags = [str(t).lower() for t in (meta.get("tags_zh") or [])]
            if q_low and (q_low == name_zh or q_low in tags or (len(q_low) >= 4 and q_low in name_zh)):
                _add_hit(pid, meta.get("assetPath") or meta.get("path", ""), meta.get("name_zh") or pid)
        return {
            "id": slot_id,
            "kind": kind,
            "query": query,
            "desc": desc,
            "decision_hint": "PICK_OR_NEW" if hits else "NEW",
            "candidates": hits,
        }

    terms = [t.strip() for t in re.split(r"[,，\s]+", query) if t.strip()]

    if kind == "background":
        res = query_catalog(catalog, terms, include_backgrounds=not bool(terms), limit=max_per_slot)
        bgs = res.get("backgrounds") or {}
        bg_manifest = manifest.get("backgrounds") or {}
        for bk, binfo in bgs.items():
            ap = binfo.get("assetPath") or ""
            if ap:
                _add_hit(bk, ap, bk)
            for pid in binfo.get("pool") or []:
                if pid in bg_manifest:
                    _add_hit(f"{bk}/{pid}", bg_manifest[pid], f"{bk}:{pid}")
    elif kind == "character":
        res = query_catalog(catalog, terms, character=character or None, limit=max_per_slot)
        chars = res.get("characters") or {}
        char_manifest = manifest.get("characters") or {}
        for cid, grp in chars.items():
            c_files = char_manifest.get(cid) or {}
            # 优先匹配语义姿态簇名包含 query 关键词的姿态
            ordered_groups = sorted(
                grp.items(),
                key=lambda kv: (0 if any(t.lower() in kv[0].lower() for t in terms) else 1, kv[0]),
            )
            for grp_name, pose_list in ordered_groups:
                for pose_id in pose_list:
                    if f"{cid}/{pose_id}" in blacklist:
                        continue
                    rel = c_files.get(pose_id) or f"assets/bikini-bottom/characters/{cid}/{pose_id}.png"
                    _add_hit(f"{cid}/{pose_id}", rel, f"{cid}:{grp_name}/{pose_id}")
                    if len(hits) >= max_per_slot:
                        break
                if len(hits) >= max_per_slot:
                    break
    else:
        # prop 常规道具召回
        res = query_catalog(catalog, terms, limit=max_per_slot * 2)
        for pgroup in res.get("props") or []:
            gname = pgroup.get("name", "")
            for cand in pgroup.get("candidates") or []:
                _add_hit(cand.get("id", ""), cand.get("path", ""), f"{gname}:{cand.get('id', '')}")
                if len(hits) >= max_per_slot:
                    break
            if len(hits) >= max_per_slot:
                break
        if len(hits) < max_per_slot:
            for ih in res.get("index_hits") or []:
                _add_hit(ih.get("id", ""), ih.get("path", ""), ih.get("id", ""))

    # 新一代 1024px 情景贴纸优先，常规旧库次之，已知服装冲突旧图垫底
    tier_order = {"SCENE-HD": 0, "LEGACY": 1, "LEGACY-RISK": 2}
    hits.sort(key=lambda h: tier_order.get(h.get("tier", "LEGACY"), 1))

    return {
        "id": slot_id,
        "kind": kind,
        "query": query,
        "character": character,
        "desc": desc,
        "decision_hint": "PICK_OR_NEW" if hits else "NEW",
        "candidates": hits,
    }


def build_candidate_sheet(
    recalled: Sequence[Dict[str, Any]],
    out_path: Path,
    *,
    tile_size: int = 240,
    max_cols: int = 4,
) -> Optional[Path]:
    """把所有有候选的槽位拼成 1 张带编号标签（如 S02-1）的候选缩略图拼板，供 AI 一次看图选定。"""
    rows_with_hits = [r for r in recalled if r.get("candidates")]
    if not rows_with_hits:
        return None

    left_label_w = 220
    pad = 12
    caption_h = 34
    cell_h = tile_size + caption_h
    cols = max(1, min(max_cols, max(len(r["candidates"]) for r in rows_with_hits)))
    width = left_label_w + cols * (tile_size + pad) + pad
    height = pad + len(rows_with_hits) * (cell_h + pad)

    sheet = Image.new("RGB", (width, height), (236, 244, 248))
    draw = ImageDraw.Draw(sheet)
    title_font = _load_font(17)
    code_font = _load_font(15)
    small_font = _load_font(13)

    # 浅海底蓝底衬托透明贴纸，既能看清白描边/白衣服也能看出脏白边
    tile_bg = (126, 200, 227)

    for row_idx, slot in enumerate(rows_with_hits):
        y0 = pad + row_idx * (cell_h + pad)
        # 左侧槽位信息栏
        draw.rectangle([pad, y0, left_label_w - pad, y0 + cell_h], fill=(24, 38, 56))
        draw.text((pad + 10, y0 + 12), f"{slot['id']} [{slot['kind']}]", fill=(255, 230, 0), font=title_font)
        desc_text = slot["desc"]
        # 简单两行折行
        line1 = desc_text[:12]
        line2 = desc_text[12:24]
        draw.text((pad + 10, y0 + 44), line1, fill=(240, 248, 255), font=small_font)
        if line2:
            draw.text((pad + 10, y0 + 66), line2, fill=(200, 224, 240), font=small_font)
        q_lbl = f"词: {slot.get('query', '')[:12]}"
        draw.text((pad + 10, y0 + 100), q_lbl, fill=(148, 198, 224), font=small_font)

        for col_idx, cand in enumerate(slot["candidates"][:cols]):
            code = f"{slot['id']}-{col_idx + 1}"
            cand["code"] = code
            x0 = left_label_w + col_idx * (tile_size + pad)
            draw.rectangle([x0, y0, x0 + tile_size, y0 + tile_size], fill=tile_bg, outline=(40, 70, 95), width=2)
            try:
                im = Image.open(cand["diskPath"]).convert("RGBA")
                box = tile_size - 16
                ratio = min(box / max(1, im.width), box / max(1, im.height))
                nw, nh = max(1, int(round(im.width * ratio))), max(1, int(round(im.height * ratio)))
                resized = im.resize((nw, nh), Image.LANCZOS)
                ox = x0 + (tile_size - nw) // 2
                oy = y0 + (tile_size - nh) // 2
                sheet.paste(resized, (ox, oy), resized)
            except Exception:
                draw.text((x0 + 14, y0 + tile_size // 2 - 10), "LOAD ERR", fill=(220, 40, 40), font=code_font)

            # 左上角高对比编号徽章
            draw.rectangle([x0, y0, x0 + 84, y0 + 26], fill=(15, 23, 42))
            draw.text((x0 + 8, y0 + 4), code, fill=(255, 230, 0), font=code_font)

            # 右上角新旧资产分级标牌（HD=新一代1024情景 | OLD=历史旧库 | RISK=换装冲突警示）
            tier = cand.get("tier", "LEGACY")
            if tier == "SCENE-HD":
                t_txt, t_bg = "HD", (34, 197, 94)
            elif tier == "LEGACY-RISK":
                t_txt, t_bg = "RISK", (239, 68, 68)
            else:
                t_txt, t_bg = "OLD", (245, 158, 11)
            badge_w = 54 if len(t_txt) > 3 else 44
            draw.rectangle([x0 + tile_size - badge_w, y0, x0 + tile_size, y0 + 26], fill=t_bg)
            draw.text((x0 + tile_size - badge_w + 7, y0 + 4), t_txt, fill=(10, 15, 25), font=code_font)

            # 底部文件名标签
            draw.rectangle([x0, y0 + tile_size, x0 + tile_size, y0 + cell_h], fill=(248, 250, 252))
            short_lbl = cand["label"][-26:]
            draw.text((x0 + 6, y0 + tile_size + 8), short_lbl, fill=(30, 41, 59), font=small_font)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, format="JPEG", quality=88)
    return out_path


def extract_requests_from_storyboard(sb_data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """兼容直接传入 storyboard.json：自动提取未绑定本地路径的 asset/query 需求。"""
    reqs: List[Dict[str, Any]] = []
    if isinstance(sb_data.get("requests"), list):
        return sb_data["requests"]
    for sc_idx, sc in enumerate(sb_data.get("scenes") or [], start=1):
        for b_idx, beat in enumerate(sc.get("beats") or [], start=1):
            bid = str(beat.get("id") or f"S{sc_idx:02d}B{b_idx:02d}")
            # 主贴纸未绑定路径时加入召回
            if not beat.get("asset") and (beat.get("need") or beat.get("query")):
                reqs.append({
                    "id": bid,
                    "kind": beat.get("assetKind") or ("scene" if beat.get("mode") == "center_sticker" else "prop"),
                    "query": beat.get("query") or beat.get("need") or "",
                    "character": beat.get("character") or "",
                    "desc": beat.get("need") or beat.get("query") or bid,
                })
            # dual_interact 左右槽位
            for side in ("left", "right"):
                sub = beat.get(side)
                if isinstance(sub, dict) and not sub.get("asset") and (sub.get("need") or sub.get("query")):
                    reqs.append({
                        "id": f"{bid}_{side[0].upper()}",
                        "kind": sub.get("assetKind") or "prop",
                        "query": sub.get("query") or sub.get("need") or "",
                        "character": sub.get("character") or "",
                        "desc": sub.get("need") or sub.get("query") or f"{bid}_{side}",
                    })
    return reqs


def recall_candidates(
    requests: Sequence[Dict[str, Any]],
    out_dir: Path,
    *,
    max_per_slot: int = 4,
    batch_mode: str = "auto",
    catalog_path: Optional[Path] = None,
    manifest_path: Optional[Path] = None,
    root_dir: Path = ROOT_DIR,
) -> Dict[str, Any]:
    """执行全量候选召回、生成 1 张 candidate_sheet.jpg，并按 Agent 选定的 2x2(4格方图)/2x3(6格3:2横图) 打包生图提示词。"""
    catalog, manifest = _load_catalog_and_manifest(catalog_path, manifest_path)
    recalled: List[Dict[str, Any]] = []
    for idx, req in enumerate(requests, start=1):
        norm_req = dict(req)
        if not norm_req.get("id"):
            norm_req["id"] = f"R{idx:02d}"
        recalled.append(
            _recall_one(norm_req, catalog, manifest, max_per_slot=max_per_slot, root_dir=root_dir)
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    sheet_path = build_candidate_sheet(recalled, out_dir / "candidate_sheet.jpg", max_cols=max_per_slot)

    code_map: Dict[str, str] = {}
    new_scenes: List[Dict[str, str]] = []
    for slot in recalled:
        for cand in slot["candidates"]:
            if cand.get("code"):
                code_map[cand["code"]] = cand["path"]
            cand.pop("diskPath", None)
        if slot["decision_hint"] == "NEW":
            new_scenes.append({
                "id": slot["id"],
                "kind": slot["kind"],
                "desc": slot["desc"],
            })

    # 把 NEW 缺口按 2x2（4 格 1:1 方图）或 2x3（6 格 3:2 横图，2 行×3 列）打包情景贴纸提示词
    # batch_mode="auto": 缺口 <=4 走 2x2；缺口 >=5 默认按 6 格一批走 2x3 省额度（Agent 可随时显式切 2x2 或 2x3）
    mode_norm = (batch_mode or "auto").strip().lower()
    if mode_norm in ("3x2", "2x3"):
        chunk_size = 6
    elif mode_norm == "2x2":
        chunk_size = 4
    else:
        chunk_size = 6 if len(new_scenes) >= 5 else 4

    generate_batches: List[Dict[str, Any]] = []
    for i in range(0, len(new_scenes), chunk_size):
        chunk = new_scenes[i : i + chunk_size]
        descs = [c["desc"] for c in chunk]
        ids = [c["id"] for c in chunk]
        if len(chunk) == 1:
            grid_spec, aspect = "1x1", "1:1"
        elif len(chunk) <= 4:
            grid_spec, aspect = "2x2", "1:1"
        else:
            grid_spec, aspect = "2x3", "3:2"
        batch_num = len(generate_batches) + 1
        generate_batches.append({
            "batch": batch_num,
            "grid": grid_spec,
            "aspectRatio": aspect,
            "slotIds": ids,
            "items": descs,
            "prompt": build_scene_sheet_prompt(descs, grid=grid_spec),
            "ingestCommand": (
                f'python scripts/tools/sticker_ingest.py --asset-type scene '
                f'--grid {grid_spec} '
                f'--image "<生成图_{batch_num}.png>" '
                f'--keywords "{",".join(descs)}"'
            ),
        })

    payload = {
        "ok": True,
        "totalRequests": len(recalled),
        "withCandidates": sum(1 for r in recalled if r["candidates"]),
        "directNewCount": len(new_scenes),
        "batchMode": mode_norm,
        "candidateSheet": str(sheet_path.resolve()) if sheet_path else None,
        "codeToPath": code_map,
        "slots": recalled,
        "generateBatches": generate_batches,
        "selectionRule": (
            "三要素硬标准：角色 + 表情动作 + 核心道具 三者必须同时吻合才准复用旧库；"
            "缺任意一项或见红标 RISK 一律标 NEW，由 Agent 自主决策走 2x2（4格1:1方图，复杂高细节）或 2x3（6格3:2横图，省生图额度）。"
        ),
        "nextStep": (
            "用读图工具看 1 张 candidate_sheet.jpg，优先选绿标 HD；旧库 OLD 必须满足三要素全吻合才准复用，"
            "红标 RISK 严禁与新一代白衣情景贴纸混用；不满意或标为 NEW 的项直接走 generateBatches（支持 2x2/2x3 双模式）生图并调用 sticker_ingest.py --asset-type scene 入库。"
        ),
    }
    json_out = out_dir / "candidates.json"
    json_out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    payload["candidatesJson"] = str(json_out.resolve())
    return payload


def _parse_cli_queries(raw: str) -> List[Dict[str, Any]]:
    reqs: List[Dict[str, Any]] = []
    for idx, chunk in enumerate(re.split(r"[,，;；]+", raw), start=1):
        tok = chunk.strip()
        if not tok:
            continue
        parts = [p.strip() for p in tok.split(":")]
        if len(parts) == 1:
            reqs.append({"id": f"Q{idx:02d}", "kind": "prop", "query": parts[0], "desc": parts[0]})
        elif len(parts) == 2:
            reqs.append({"id": parts[0] or f"Q{idx:02d}", "kind": "prop", "query": parts[1], "desc": parts[1]})
        else:
            reqs.append({
                "id": parts[0] or f"Q{idx:02d}",
                "kind": parts[1] if parts[1] in ("prop", "character", "background", "scene") else "character",
                "character": parts[1] if parts[1] not in ("prop", "character", "background", "scene") else "",
                "query": parts[2],
                "desc": parts[2],
            })
    return reqs


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="防乌龙视觉召回与候选缩略图拼板生成器")
    ap.add_argument("--requests-json", default="", help="需求列表 JSON 或 storyboard.json 路径")
    ap.add_argument("--queries", default="", help="轻量命令行查询，如 'S02:银行,S04:spongebob:shocked'")
    ap.add_argument("--out-dir", required=True, help="输出目录（写入 candidate_sheet.jpg 与 candidates.json）")
    ap.add_argument("--max-per-slot", type=int, default=4, help="每个槽位最多召回几张候选（默认 4）")
    ap.add_argument("--batch-mode", choices=("auto", "2x2", "2x3", "3x2"), default="auto",
                    help="缺口情景贴纸拼板模式：auto（默认按缺口智能选）| 2x2（4格1:1方图）| 2x3/3x2（6格3:2横图，2行×3列）")
    args = ap.parse_args(argv)

    reqs: List[Dict[str, Any]] = []
    if args.requests_json:
        raw = json.loads(Path(args.requests_json).read_text(encoding="utf-8-sig"))
        reqs = raw if isinstance(raw, list) else extract_requests_from_storyboard(raw)
    elif args.queries:
        reqs = _parse_cli_queries(args.queries)
    else:
        ap.error("请提供 --requests-json 或 --queries")

    result = recall_candidates(
        reqs,
        Path(args.out_dir),
        max_per_slot=max(1, args.max_per_slot),
        batch_mode=args.batch_mode,
    )
    print(json.dumps(
        {
            "ok": result["ok"],
            "totalRequests": result["totalRequests"],
            "withCandidates": result["withCandidates"],
            "directNewCount": result["directNewCount"],
            "candidateSheet": result["candidateSheet"],
            "candidatesJson": result["candidatesJson"],
            "batchCount": len(result["generateBatches"]),
        },
        ensure_ascii=False,
        indent=2,
    ))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

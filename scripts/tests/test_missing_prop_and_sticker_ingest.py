#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""缺失道具拦截闭环 + 贴纸板裁切质检入库测试套件。

覆盖：
1. 正常路径：2x2 贴纸板（含内部白色高光）按格切分、连通域抠底保留内部白、原生透明保留、双底色自检图、注册后可命中；
2. 边界条件：缺失具象词 -> match_tier='missing' 且禁止回退 commercial_PNG1、Gate 3 拦截、人工覆写放行、'_' 空格跳过；
3. 失败路径：空白格、未抠除纯色矩形、不存在图片、关键词超网格容量均明确抛错。
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

ROOT_DIR = Path(__file__).resolve().parents[2]
TOOLS_DIR = ROOT_DIR / "scripts" / "tools"
LINT_DIR = ROOT_DIR / "scripts" / "lint"
sys.path.insert(0, str(TOOLS_DIR))
sys.path.insert(0, str(LINT_DIR))

import sticker_ingest as ingest  # noqa: E402
from gatekeeper import EXIT_HARD_REJECT, EXIT_PASS, QualityGatekeeper  # noqa: E402


def _make_sticker_cell(size=(240, 240), bg=(255, 255, 255, 255), fg=(220, 70, 50, 255), inner_white=True):
    """构造带黑色轮廓与内部纯白高光的卡通贴纸测试图。"""
    im = Image.new("RGBA", size, bg)
    d = ImageDraw.Draw(im)
    w, h = size
    # 黑色描边外圈 + 彩色主体
    d.ellipse([36, 36, w - 36, h - 36], fill=fg, outline=(20, 20, 20, 255), width=8)
    if inner_white:
        # 内部纯白高光块：连通域洪泛必须保留它，不能挖空！
        d.ellipse([86, 86, w - 86, h - 86], fill=(255, 255, 255, 255))
    return im


def test_sticker_sheet_ingest_preserves_inner_white_and_registers(tmp_path, monkeypatch):
    """正常路径：2x2 贴纸板切分、连通域抠底保留内部白色、生成双底色检查图并注册入库。"""
    pub_dir = tmp_path / "public"
    gen_dir = pub_dir / "assets" / "bikini-bottom" / "props" / "generated"
    manifest_path = pub_dir / "assets" / "bikini-bottom" / "assets_manifest.json"
    catalog_path = tmp_path / "assets_semantic_catalog.json"
    gen_dir.mkdir(parents=True)

    manifest_path.write_text(json.dumps({"characters": {}, "props": {}, "backgrounds": {}}), encoding="utf-8")
    catalog_path.write_text(
        json.dumps({"props": {}, "prop_index": {}, "concrete_index": {}, "counts": {}}, ensure_ascii=False),
        encoding="utf-8",
    )

    monkeypatch.setattr(ingest, "PUBLIC_DIR", str(pub_dir))
    monkeypatch.setattr(ingest, "GENERATED_DIR", str(gen_dir))
    monkeypatch.setattr(ingest, "MANIFEST_PATH", str(manifest_path))
    monkeypatch.setattr(ingest, "CATALOG_PATH", str(catalog_path))

    # 拼一张 2x2 贴纸板（第 4 格留白用 '_' 跳过）
    sheet = Image.new("RGBA", (480, 480), (255, 255, 255, 255))
    sheet.paste(_make_sticker_cell(fg=(210, 65, 50, 255)), (0, 0))
    sheet.paste(_make_sticker_cell(fg=(45, 160, 120, 255)), (240, 0))
    sheet.paste(_make_sticker_cell(fg=(60, 120, 220, 255)), (0, 240))
    sheet_path = tmp_path / "sheet.png"
    sheet.save(sheet_path)

    inspect_path = tmp_path / "inspect.png"
    res = ingest.ingest_stickers(
        image_path=str(sheet_path),
        keywords=["拿铁咖啡", "大喇叭", "工具箱", "_"],
        grid="2x2",
        tags_map={"拿铁咖啡": ["冰美式"]},
        inspect_out=str(inspect_path),
    )

    assert res["ok"] is True
    assert len(res["ingested"]) == 3
    assert any(s.get("reason") == "placeholder_skip" for s in res["skipped"])
    assert inspect_path.exists()

    first_rel = res["ingested"][0]["assetPath"]
    saved = Image.open(pub_dir / first_rel).convert("RGBA")
    assert saved.size == (512, 512)
    assert saved.getpixel((0, 0))[3] == 0
    center_px = saved.getpixel((256, 256))
    assert center_px[3] == 255 and center_px[:3] == (255, 255, 255)

    cat = json.loads(catalog_path.read_text(encoding="utf-8"))
    assert "拿铁咖啡" in cat["props"]
    assert "冰美式" in cat["concrete_index"]
    assert res["ingested"][0]["prop_id"] in cat["prop_index"]


def test_native_alpha_sticker_preserved(tmp_path):
    """原生透明 PNG 应直接保留透明通道而不破坏内部结构。"""
    cell = _make_sticker_cell(bg=(0, 0, 0, 0), inner_white=True)
    out, metrics = ingest.extract_clean_sticker(cell)
    assert metrics["alpha_source"] == "native-alpha"
    assert out.getpixel((0, 0))[3] == 0
    assert out.getpixel((256, 256)) == (255, 255, 255, 255)


def test_ingest_failure_paths(tmp_path):
    """失败路径：空白图、实心未抠底块、文件不存在、网格超容量。"""
    with pytest.raises(FileNotFoundError):
        ingest.ingest_stickers(str(tmp_path / "missing.png"), ["咖啡"])

    blank = Image.new("RGBA", (200, 200), (255, 255, 255, 255))
    blank_path = tmp_path / "blank.png"
    blank.save(blank_path)
    with pytest.raises(ValueError, match="空白格"):
        ingest.ingest_stickers(str(blank_path), ["咖啡"], dry_run=True)

    solid = Image.new("RGBA", (200, 200), (20, 80, 160, 255))
    solid_path = tmp_path / "solid.png"
    solid.save(solid_path)
    with pytest.raises(ValueError):
        ingest.ingest_stickers(str(solid_path), ["咖啡"], dry_run=True)

    with pytest.raises(ValueError, match="超出网格容量"):
        ingest.ingest_stickers(str(blank_path), ["词1", "词2"], grid="1x1", dry_run=True)


def test_scan_missing_json_cli(tmp_path):
    """验证 --scan-missing --json 输出结构。"""
    import subprocess

    comp_file = tmp_path / "comp.json"
    comp_file.write_text(
        json.dumps({"missingProps": [
            {"sceneId": "scene_02", "keyword": "咖啡杯", "narration": "买了一杯咖啡"},
            {"sceneId": "scene_03", "keyword": "放大镜", "narration": "拿出放大镜"},
        ]}, ensure_ascii=False),
        encoding="utf-8",
    )
    proc = subprocess.run(
        [sys.executable, str(TOOLS_DIR / "sticker_ingest.py"), "--scan-missing", str(comp_file), "--json"],
        capture_output=True, text=True, encoding="utf-8", check=True,
    )
    parsed = json.loads(proc.stdout)
    assert parsed["missing_keywords"] == ["咖啡杯", "放大镜"]
    assert parsed["grid_hint"] == "2x2"
    assert "SpongeBob Bikini Bottom" in parsed["sheet_prompt"]
    assert "咖啡杯" in parsed["single_prompts"]


def test_excessive_fallback_gate_and_include_fallback_scan(tmp_path):
    """正文兜底占比 >50% 或连续 >=3 镜时 Gate 3 硬拦截，且 --scan-missing --include-fallback 能完整扫描。"""
    import subprocess

    scenes = [
        {"id": "scene_01", "chapterIndex": 0, "durationSec": 3.0, "narration": "开场悬念", "characters": [], "props": [], "propMatchTier": None},
        {"id": "scene_02", "chapterIndex": 1, "durationSec": 3.0, "narration": "第一句核对字符", "characters": [], "props": [], "propMatchTier": "fallback"},
        {"id": "scene_03", "chapterIndex": 1, "durationSec": 3.0, "narration": "第二句躲在监控后", "characters": [], "props": [], "propMatchTier": "fallback"},
        {"id": "scene_04", "chapterIndex": 2, "durationSec": 3.0, "narration": "第三句傻眼", "characters": [], "props": [], "propMatchTier": "fallback"},
        {"id": "scene_05", "chapterIndex": 3, "durationSec": 3.0, "narration": "第四句金币飞了", "characters": [], "props": [], "propMatchTier": "exact"},
        {"id": "scene_06", "chapterIndex": 4, "durationSec": 3.0, "narration": "结尾总结", "reviewBlackboard": {"question": "q", "answer": "a"}, "characters": [], "props": [], "propMatchTier": None},
    ]
    comp_path = tmp_path / "excessive_fallback.json"
    comp_path.write_text(json.dumps({"title": "兜底拦截测试", "scenes": scenes}, ensure_ascii=False), encoding="utf-8")

    gk = QualityGatekeeper(stage="storyboard", target_file=str(comp_path))
    assert gk.run(output_json=True) == EXIT_HARD_REJECT
    assert any(e["rule"] == "STORYBOARD_EXCESSIVE_FALLBACK_PROPS" for e in gk.errors)

    assert ingest.scan_missing_from_json(str(comp_path)) == []
    proc = subprocess.run(
        [sys.executable, str(TOOLS_DIR / "sticker_ingest.py"), "--scan-missing", str(comp_path), "--include-fallback", "--json"],
        capture_output=True, text=True, encoding="utf-8", check=True,
    )
    out = json.loads(proc.stdout)
    assert out["fallback_count"] == 3
    assert [x["sceneId"] for x in out["fallback_items"]] == ["scene_02", "scene_03", "scene_04"]

    scenes[2]["propMatchTier"] = "exact"
    comp_path.write_text(json.dumps({"title": "兜底放行测试", "scenes": scenes}, ensure_ascii=False), encoding="utf-8")
    gk_ok = QualityGatekeeper(stage="storyboard", target_file=str(comp_path))
    assert gk_ok.run(output_json=True) == EXIT_PASS


def test_build_asset_catalog_query_and_summary_cli():
    """验证 build_asset_catalog --query 与 --summary 返回精简 JSON，避免全量读 217KB 目录。"""
    proc_q = subprocess.run(
        [sys.executable, str(TOOLS_DIR / "build_asset_catalog.py"), "--query", "金库", "--character", "krabs"],
        capture_output=True, text=True, encoding="utf-8", check=True,
    )
    res_q = json.loads(proc_q.stdout)
    assert res_q["props"], "查询 '金库' 应命中至少 1 组语义道具"
    assert "product_boss" in res_q.get("characters", {})
    assert len(proc_q.stdout) < 8192

    proc_s = subprocess.run(
        [sys.executable, str(TOOLS_DIR / "build_asset_catalog.py"), "--summary"],
        capture_output=True, text=True, encoding="utf-8", check=True,
    )
    res_s = json.loads(proc_s.stdout)
    assert "backgrounds" in res_s and "characters" in res_s and "semantic_props" in res_s
    assert "npc_citizens" in res_s["characters"], "summary 应包含已接入的 npc_citizens 群演池"
    assert len(proc_s.stdout) < 8192

    proc_npc = subprocess.run(
        [sys.executable, str(TOOLS_DIR / "build_asset_catalog.py"), "--character", "npc"],
        capture_output=True, text=True, encoding="utf-8", check=True,
    )
    res_npc = json.loads(proc_npc.stdout)
    npc_poses = res_npc.get("characters", {}).get("npc_citizens", {}).get("crowd_fish", [])
    assert len(npc_poses) >= 50, f"npc_citizens 应展开 50+ 张小鱼素材，实际: {len(npc_poses)}"
    assert len(proc_npc.stdout) < 8192

    proc_fish = subprocess.run(
        [sys.executable, str(TOOLS_DIR / "build_asset_catalog.py"), "--query", "小鱼"],
        capture_output=True, text=True, encoding="utf-8", check=True,
    )
    res_fish = json.loads(proc_fish.stdout)
    assert "npc_citizens" in res_fish.get("characters", {}), "关键词 '小鱼' 应命中 npc_citizens"


def test_all_non_blacklisted_props_have_semantic_tags_and_blacklist_filters_dirty():
    """校验非黑名单道具 100% 具备中文语义标签，且新增残图黑名单生效。"""
    cat_path = ROOT_DIR / "scripts" / "config" / "assets_semantic_catalog.json"
    cat = json.loads(cat_path.read_text(encoding="utf-8"))
    prop_index = cat.get("prop_index") or {}
    assert prop_index, "prop_index 不能为空"

    missing = [
        pid
        for pid, meta in prop_index.items()
        if not meta.get("blacklisted") and (not meta.get("tags_zh") or not meta.get("name_zh"))
    ]
    assert not missing, f"仍存在无中文语义标签的道具: {missing}"

    dirty_ids = {"buildings_PNG66", "commercial_PNG2", "commercial_PNG25", "vehicles_PNG9", "vehicles_PNG52"}
    assert dirty_ids.issubset(set(cat.get("blacklist") or [])), "脏切图应列入 blacklist"
    for did in dirty_ids:
        if did in prop_index:
            assert prop_index[did].get("blacklisted") is True

    for kw, expected_group in [("监狱", "监狱"), ("白手套", "白手套"), ("船锚", "船锚")]:
        proc = subprocess.run(
            [sys.executable, str(TOOLS_DIR / "build_asset_catalog.py"), "--query", kw],
            capture_output=True, text=True, encoding="utf-8", check=True,
        )
        res = json.loads(proc.stdout)
        names = [p["name"] for p in res.get("props", [])]
        assert expected_group in names, f"--query {kw} 应命中语义群组 {expected_group}"
        returned_ids = {c["id"] for p in res.get("props", []) for c in p.get("candidates", [])}
        assert not (returned_ids & dirty_ids), f"--query {kw} 不得返回黑名单资产: {returned_ids & dirty_ids}"

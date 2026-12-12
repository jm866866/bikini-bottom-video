# -*- coding: utf-8 -*-
"""test_sticker_stage_pipeline.py — 新一代亮色大贴纸舞台流水线端到端单元测试。

覆盖：
1. sticker_ingest.py: 1024px 保比例情景贴纸入库、无白边提示词、封闭白洞清理；
2. recall_candidates.py: 防乌龙双分流（scene 不碰瓷普通道具）、1 张 candidate_sheet.jpg 拼板与 2x2 缺口批次；
3. compile_sticker_scenes.py: 7 种演出模式（black_hook / center_sticker / dual_interact / chart_line / blur_impact / coin_rain / blackboard）、
   6 种动效预设（含单轴运动模糊滤镜）、sfx-plan.json 导出、缺文件失败拦截；
4. build_hf_chassis.py: 默认 outline 无底框粗黑描边字幕、pill 兼容、startSec 音效字段兼容。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

ROOT_DIR = Path(__file__).resolve().parents[2]
TOOLS_DIR = ROOT_DIR / "scripts" / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

# 仅对依赖本机视觉资产（assets/bikini-bottom/）的集成测试按需跳过，其余纯单元测试在无资产 CI 中照常执行。
_ASSETS = ROOT_DIR / "assets" / "bikini-bottom"
_REQUIRES_ASSETS = pytest.mark.skipif(
    not _ASSETS.is_dir(), reason="local media assets (assets/bikini-bottom) not provided"
)

import build_beat_audit_sheet as beat_audit  # noqa: E402
import build_hf_chassis as chassis  # noqa: E402
import compile_sticker_scenes as compiler  # noqa: E402
import recall_candidates as recall  # noqa: E402
import sticker_ingest as ingest  # noqa: E402


def _make_wide_scene_with_hole() -> Image.Image:
    """构造宽幅纯白底卡通情景图（含黑描边包围的封闭白洞，模拟人物双腿间空隙）。"""
    im = Image.new("RGBA", (640, 400), (255, 255, 255, 255))
    d = ImageDraw.Draw(im)
    # 黑色外框主体（宽幅矩形 + 拱门腿间洞）
    d.rectangle([80, 60, 560, 340], fill=(245, 200, 50, 255), outline=(15, 15, 15, 255), width=12)
    # 腿间封闭纯白洞（被黑色粗描边包围）
    d.rectangle([260, 150, 380, 290], fill=(255, 255, 255, 255), outline=(15, 15, 15, 255), width=10)
    return im


def test_scene_sticker_1024_preserve_aspect_and_clean_holes(tmp_path: Path, monkeypatch):
    """正常路径：scene 模式输出 1024px 保比例透明图、清理封闭腿间白洞、无白刀模边提示词。"""
    pub_dir = tmp_path / "pub"
    manifest_path = pub_dir / "assets" / "bikini-bottom" / "assets_manifest.json"
    catalog_path = tmp_path / "catalog.json"
    manifest_path.parent.mkdir(parents=True)
    manifest_path.write_text(json.dumps({"characters": {}, "props": {}, "backgrounds": {}}), encoding="utf-8")
    catalog_path.write_text(json.dumps({"props": {}, "prop_index": {}, "concrete_index": {}, "counts": {}}), encoding="utf-8")

    monkeypatch.setattr(ingest, "PUBLIC_DIR", str(pub_dir))
    monkeypatch.setattr(ingest, "MANIFEST_PATH", str(manifest_path))
    monkeypatch.setattr(ingest, "CATALOG_PATH", str(catalog_path))

    src_path = tmp_path / "scene_wide.png"
    _make_wide_scene_with_hole().save(src_path)

    res = ingest.ingest_stickers(
        image_path=str(src_path),
        keywords=["海绵宝宝躺金山"],
        asset_type="scene",
        clean_inner_holes=True,
        inspect_out=str(tmp_path / "inspect_scene.png"),
    )
    assert res["ok"] is True
    assert res["asset_type"] == "scene"
    item = res["ingested"][0]
    assert item["assetPath"].startswith("assets/bikini-bottom/props/scene_stickers/scene_")
    assert item["metrics"]["holes_cleaned"] >= 1

    saved = Image.open(pub_dir / item["assetPath"]).convert("RGBA")
    # 宽幅图保比例，宽度应明显大于高度且长边接近 1024
    assert saved.width > saved.height
    assert 980 <= saved.width <= 1160
    # 中心被黑描边包围的纯白洞应已被抠透
    assert saved.getpixel((saved.width // 2, int(saved.height * 0.6)))[3] == 0

    prompt = ingest.build_scene_sheet_prompt(["海绵宝宝躺床失眠", "蟹老板开卡车卖金"])
    assert "NO white die-cut sticker border" in prompt
    assert "2x2 grid" in prompt

    prompt_6 = ingest.build_scene_sheet_prompt(["格1", "格2", "格3", "格4", "格5", "格6"])
    assert "3:2 landscape" in prompt_6
    assert "2-row by 3-column" in prompt_6


@_REQUIRES_ASSETS
def test_recall_candidates_prevents_scene_misroute_and_builds_sheet(tmp_path: Path):
    """边界条件：scene 槽位绝不拿零散道具碰瓷直接进 NEW 批次；prop/character 拼 1 张 candidate_sheet.jpg。"""
    res = recall.recall_candidates(
        requests=[
            {"id": "S02", "kind": "prop", "query": "银行", "desc": "比奇堡银行"},
            {"id": "S04", "kind": "character", "character": "spongebob", "query": "shocked", "desc": "海绵宝宝震惊"},
            {"id": "S09", "kind": "scene", "query": "从未存在过的独特躺金山剧情帧", "desc": "海绵宝宝躺金山大笑"},
        ],
        out_dir=tmp_path / "recall",
        max_per_slot=3,
    )
    assert res["ok"] is True
    assert res["withCandidates"] == 2
    assert res["directNewCount"] == 1
    assert res["candidateSheet"] and Path(res["candidateSheet"]).exists()
    assert len(res["generateBatches"]) == 1
    assert res["generateBatches"][0]["slotIds"] == ["S09"]
    # 验证 S09 严格为 NEW、0 候选，未拿普通海绵宝宝或金币凑数
    s09 = [s for s in res["slots"] if s["id"] == "S09"][0]
    assert s09["decision_hint"] == "NEW"
    assert s09["candidates"] == []


@_REQUIRES_ASSETS
def test_compile_sticker_scenes_end_to_end_and_outline_captions(tmp_path: Path):
    """正常路径 + 失败路径：chassis(outline) + storyboard 编译全模式 + sfx 导出 + 缺图报错。"""
    # 1. 准备 8 句 timeline.json
    rows = []
    t = 0.0
    for i in range(1, 9):
        rows.append({
            "index": i,
            "id": f"scene_{i:02d}",
            "narration": f"第{i}句，加息后利息涨到10%，金价暴跌。",
            "startSec": round(t, 2),
            "durationSec": 2.5,
            "audioPath": f"audio/scene_{i:03d}.mp3",
        })
        t += 2.6
    tl_path = tmp_path / "timeline.json"
    tl_path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")

    # 2. 准备真实本地贴纸与背景夹具
    bg_img = tmp_path / "bg.png"
    sticker_a = tmp_path / "a.png"
    sticker_b = tmp_path / "b.png"
    sticker_c = tmp_path / "c.png"
    sticker_d = tmp_path / "d.png"
    Image.new("RGB", (640, 360), (90, 195, 225)).save(bg_img)
    Image.new("RGBA", (200, 200), (255, 215, 0, 255)).save(sticker_a)
    Image.new("RGBA", (200, 200), (230, 80, 60, 255)).save(sticker_b)
    Image.new("RGBA", (200, 200), (60, 190, 120, 255)).save(sticker_c)
    Image.new("RGBA", (200, 200), (140, 120, 240, 255)).save(sticker_d)

    proj = tmp_path / "project"
    manifest = chassis.build_chassis(
        timeline_path=tl_path,
        project_dir=proj,
        scenes_spec="scene-01-hook:1-2,scene-02-story:3-5,scene-03-logic:6-7,scene-04-end:8-8",
        chapters=["前言", "故事", "底层逻辑", "结语"],
        orientation="landscape",
    )
    assert manifest["captionStyle"] == "outline"
    cap_html = (proj / "compositions" / "captions.html").read_text(encoding="utf-8")
    assert "background: transparent" in cap_html
    assert "-webkit-text-stroke: 9px #0B0F17" in cap_html
    assert "font-size: 56px" in cap_html
    assert "caption-scrim" in cap_html

    # 验证 --caption-style pill 向后兼容
    proj_pill = tmp_path / "project_pill"
    chassis.build_chassis(timeline_path=tl_path, project_dir=proj_pill, caption_style="pill")
    cap_pill = (proj_pill / "compositions" / "captions.html").read_text(encoding="utf-8")
    assert "rgba(5, 10, 20, 0.90)" in cap_pill

    # 3. 写一份覆盖全部模式的合规 storyboard.json 并编译
    sb_path = tmp_path / "storyboard.json"
    sb = {
        "schemaVersion": "2.0-sticker-stage",
        "scenes": [
            {
                "id": "scene-01-hook",
                "background": "",
                "beats": [{"fromLine": 1, "toLine": 2, "mode": "black_hook", "quotes": ["为什么加息", "黄金会大跌"]}],
            },
            {
                "id": "scene-02-story",
                "background": str(bg_img),
                "beats": [
                    {"fromLine": 3, "toLine": 3, "mode": "center_sticker", "motion": "slide_blur", "asset": str(sticker_a), "bubble": "现在不上车"},
                    {"fromLine": 4, "toLine": 4, "mode": "dual_interact", "left": {"asset": str(sticker_b), "label": "150块"}, "right": {"asset": str(sticker_c), "label": "80块"}, "arrow": "vs"},
                    {"fromLine": 5, "toLine": 5, "mode": "chart_line", "direction": "up", "startLabel": "50块", "endLabel": "150块"},
                ],
            },
            {
                "id": "scene-03-logic",
                "background": str(bg_img),
                "beats": [
                    {"fromLine": 6, "toLine": 6, "mode": "blur_impact", "backdrop": "blur", "style": "brush", "lines": ["抬升无风险收益", "倒逼资金流出"]},
                    {"fromLine": 7, "toLine": 7, "mode": "coin_rain", "asset": str(sticker_d), "count": 10},
                ],
            },
            {
                "id": "scene-04-end",
                "background": "",
                "beats": [{"fromLine": 8, "toLine": 8, "mode": "black_hook", "tone": "white", "quotes": ["不再做盲目跟风的局中人"]}],
            },
        ],
    }
    sb_path.write_text(json.dumps(sb, ensure_ascii=False, indent=2), encoding="utf-8")

    sfx_out = tmp_path / "sfx-plan.json"
    comp_res = compiler.compile_storyboard(
        storyboard_path=sb_path,
        manifest_path=Path(manifest["manifestPath"]),
        project_dir=proj,
        emit_sfx_json=sfx_out,
    )
    assert comp_res["ok"] is True
    assert comp_res["qualityAudit"]["ok"] is True
    assert len(comp_res["writtenScenes"]) == 4
    assert len(comp_res["stagedAssets"]) == 5
    assert sfx_out.exists()
    assert comp_res["sfxCount"] >= 2

    # 检查生成的 scene-02-story.html 包含亮色背景、动态模糊滑入、VS 徽章且片头移除了发糊位移滤镜
    s1_html = (proj / "compositions" / "scene-01-hook.html").read_text(encoding="utf-8")
    assert "hf-brush-grunge" not in s1_html.split(".hook-main")[1].split("}")[0]
    s2_html = (proj / "compositions" / "scene-02-story.html").read_text(encoding="utf-8")
    assert 'filter: "blur(12px)"' in s2_html
    assert 'window.__timelines["scene-02"] = tl;' in s2_html
    assert "brightness(1.0)" in s2_html
    assert "现在不上车" in s2_html
    assert 'class="dual-vs"' in s2_html

    # 验证把 sfx-plan.json 回灌 build_hf_chassis（含 startSec 兼容）且不覆盖已编译的 scene-*.html
    sfx_plan = json.loads(sfx_out.read_text(encoding="utf-8"))
    sfx_plan.append({"startSec": 1.0, "file": "pop.wav", "volume": 0.25})
    m2 = chassis.build_chassis(
        timeline_path=tl_path,
        project_dir=proj,
        scenes_spec="scene-01-hook:1-2,scene-02-story:3-5,scene-03-logic:6-7,scene-04-end:8-8",
        sfx_plan=sfx_plan,
    )
    assert len(m2["skippedExistingScenes"]) == 4

    # 失败路径：引用不存在的贴纸文件必须直接抛 FileNotFoundError（确保 0 404）
    bad_sb = tmp_path / "bad_sb.json"
    bad_sb.write_text(json.dumps({
        "scenes": [{"id": "scene-01-hook", "beats": [{"fromLine": 1, "toLine": 2, "mode": "center_sticker", "asset": "assets/not_exist_999.png"}]}]
    }), encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        compiler.compile_storyboard(
            storyboard_path=bad_sb,
            manifest_path=Path(manifest["manifestPath"]),
            project_dir=proj,
        )


def test_print_schema_cli_exits_zero_without_manifest_or_storyboard(capsys):
    """CLI：--print-schema 不需要 --manifest / --storyboard，打印结构说明后 exit 0。"""
    rc = compiler.main(["--print-schema"])
    assert rc == 0

    payload = json.loads(capsys.readouterr().out)

    # 合法取值必须与编译器真身完全一致（防止文档与实现漂移）
    assert payload["allowedModes"] == sorted(compiler.VALID_MODES)
    assert payload["allowedMotions"] == sorted(compiler.VALID_MOTIONS)

    # 关键字段说明齐全
    for key in ("schemaVersion", "topLevel", "scene", "beat", "minimalExample", "notes"):
        assert key in payload, key
    for field in ("fromLine", "toLine", "mode", "motion", "asset"):
        assert field in payload["beat"], field

    # 最小示例必须能被静态门禁吃下（真正的 2 场景最小可用样例）
    example = payload["minimalExample"]
    assert len(example["scenes"]) == 2
    audit = compiler.validate_storyboard_quality(example, {"scenes": []})
    assert audit["ok"] is True, audit["errors"]


def test_print_schema_does_not_relax_manifest_requirement(capsys):
    """回归：不带 --print-schema 时缺 --manifest 仍必须报错（不能被新开关放宽）。"""
    with pytest.raises(SystemExit):
        compiler.main([])
    with pytest.raises(SystemExit):
        compiler.main(["--storyboard", "x.json"])


def test_storyboard_quality_guards_block_lazy_and_mismatched_beats():
    """失败路径：验证 4 项防偷懒/防跑题/防换装静态硬门禁能精准拦下所有真实缺陷。"""
    manifest = {
        "scenes": [
            {
                "id": "scene-02-body",
                "lines": [
                    {"index": 1, "narration": "珊迪打开大厅记账屏。"},
                    {"index": 2, "narration": "珊迪给保险箱上锁。"},
                    {"index": 3, "narration": "这怎么防？"},
                    {"index": 4, "narration": "只收乱码指纹。"},
                    {"index": 5, "narration": "钟声一响亮原价。"},
                    {"index": 6, "narration": "谁敢半路改价赖账，指纹立马对不上，直接作废！"},
                ],
            }
        ]
    }
    bad_sb = {
        "scenes": [
            {
                "id": "scene-02-body",
                "beats": [
                    {"id": "B01", "fromLine": 1, "toLine": 1, "mode": "center_sticker", "asset": "assets/bikini-bottom/characters/architect/sandy_cheeks_explaining_discovery.png"},
                    {"id": "B02", "fromLine": 2, "toLine": 2, "mode": "center_sticker", "asset": "assets/bikini-bottom/props/scene_stickers/scene_f64c50e8.png"},
                    {"id": "B03", "fromLine": 3, "toLine": 3, "mode": "blur_impact", "lines": ["这怎么防？"]},
                    {"id": "B04", "fromLine": 4, "toLine": 4, "mode": "blur_impact", "lines": ["只收乱码指纹"]},
                    {"id": "B05", "fromLine": 5, "toLine": 5, "mode": "center_sticker", "asset": "assets/bikini-bottom/props/scene_stickers/scene_f64c50e8.png"},
                    {"id": "B06", "fromLine": 6, "toLine": 6, "mode": "coin_rain", "asset": "assets/bikini-bottom/props/classic/PNG3.png"},
                ],
            }
        ]
    }
    audit = compiler.validate_storyboard_quality(bad_sb, manifest)
    assert audit["ok"] is False
    joined = "\n".join(audit["errors"])
    assert "[BLUR_IMPACT_OVERUSE]" in joined
    assert "[BLUR_IMPACT_CLUSTER]" in joined
    assert "[COIN_RAIN_SEMANTIC_MISMATCH]" in joined
    assert "[COSTUME_CONSISTENCY_CONFLICT]" in joined

    # 边界：验证相邻贴纸复用拦截
    adj_sb = {
        "scenes": [
            {
                "id": "scene-02-body",
                "beats": [
                    {"id": "B01", "fromLine": 1, "toLine": 1, "mode": "center_sticker", "asset": "a.png"},
                    {"id": "B02", "fromLine": 2, "toLine": 2, "mode": "center_sticker", "asset": "a.png"},
                ],
            }
        ]
    }
    adj_audit = compiler.validate_storyboard_quality(adj_sb, manifest)
    assert any("[ADJACENT_ASSET_REPEAT]" in e for e in adj_audit["errors"])


@_REQUIRES_ASSETS
def test_preflight_beat_audit_sheet_and_recall_tier_badges(tmp_path: Path):
    """正常路径 + 边界：验证全句图文对照预审拼版 100% 覆盖与 recall 新旧分级标牌。"""
    bg = tmp_path / "bg.png"
    st1 = tmp_path / "scene_demo.png"
    Image.new("RGB", (400, 240), (80, 190, 220)).save(bg)
    Image.new("RGBA", (200, 200), (255, 220, 40, 255)).save(st1)

    tl_path = tmp_path / "timeline.json"
    tl_path.write_text(json.dumps([
        {"index": 1, "narration": "开场悬疑钩子句。", "startSec": 0.0, "durationSec": 3.0},
        {"index": 2, "narration": "第二句主角亮出道具。", "startSec": 3.1, "durationSec": 3.2},
    ], ensure_ascii=False), encoding="utf-8")

    sb_path = tmp_path / "storyboard.json"
    sb_path.write_text(json.dumps({
        "scenes": [
            {"id": "s1", "background": "", "beats": [{"fromLine": 1, "toLine": 1, "mode": "black_hook", "quotes": ["开场悬疑钩子句。"]}]},
            {"id": "s2", "background": str(bg), "beats": [{"fromLine": 2, "toLine": 2, "mode": "center_sticker", "asset": str(st1)}]},
        ]
    }, ensure_ascii=False), encoding="utf-8")

    out_jpg = tmp_path / "preflight.jpg"
    res = beat_audit.build_preflight_audit_sheet(
        storyboard_path=sb_path,
        timeline_path=tl_path,
        out_path=out_jpg,
        cols=2,
    )
    assert res["ok"] is True
    assert res["lineCount"] == 2
    assert res["missingLines"] == []
    assert out_jpg.exists() and out_jpg.stat().st_size > 2000

    # 验证 recall_candidates 分级函数与冲突旧图打标
    assert recall._classify_tier("assets/bikini-bottom/props/scene_stickers/scene_abc.png") == "SCENE-HD"
    assert recall._classify_tier("assets/bikini-bottom/characters/architect/sandy_cheeks_explaining_discovery.png") == "LEGACY-RISK"
    assert recall._classify_tier("assets/bikini-bottom/props/classic/PNG3.png") == "LEGACY"

    # 验证 2x2 与 2x3（6格3:2横图）双模式打包
    six_reqs = [
        {"id": f"N{i:02d}", "kind": "scene", "query": f"不存在的独特情景{i}", "desc": f"独特情景描述{i}"}
        for i in range(1, 7)
    ]
    res_auto = recall.recall_candidates(six_reqs, tmp_path / "r_auto", batch_mode="auto")
    assert len(res_auto["generateBatches"]) == 1
    assert res_auto["generateBatches"][0]["grid"] == "2x3"
    assert res_auto["generateBatches"][0]["aspectRatio"] == "3:2"
    assert "--grid 2x3" in res_auto["generateBatches"][0]["ingestCommand"]

    res_2x2 = recall.recall_candidates(six_reqs, tmp_path / "r_2x2", batch_mode="2x2")
    assert len(res_2x2["generateBatches"]) == 2
    assert res_2x2["generateBatches"][0]["grid"] == "2x2"
    assert res_2x2["generateBatches"][0]["aspectRatio"] == "1:1"


def test_dual_interact_center_prop_and_stage_group_multicharacter(tmp_path: Path):
    """正常路径 + 边界 + 失败路径：验证 dual_interact.centerProp 与 stage_group 多角色+道具同框编译、预审拼版及门禁。"""
    bg = tmp_path / "bg.png"
    char_a = tmp_path / "char_a.png"
    char_b = tmp_path / "char_b.png"
    prop_mid = tmp_path / "prop_mid.png"
    prop_alt = tmp_path / "prop_alt.png"
    Image.new("RGB", (640, 360), (90, 195, 225)).save(bg)
    Image.new("RGBA", (220, 220), (255, 220, 40, 255)).save(char_a)
    Image.new("RGBA", (220, 220), (60, 200, 120, 255)).save(char_b)
    Image.new("RGBA", (180, 180), (255, 110, 70, 255)).save(prop_mid)
    Image.new("RGBA", (180, 180), (140, 120, 255, 255)).save(prop_alt)

    tl_rows = [
        {"index": 1, "narration": "痞老板举着假凭证找海绵宝宝换金币。", "startSec": 0.0, "durationSec": 3.0},
        {"index": 2, "narration": "中间这块虚高单价牌把两人都骗了。", "startSec": 3.1, "durationSec": 3.0},
    ]
    tl_path = tmp_path / "timeline.json"
    tl_path.write_text(json.dumps(tl_rows, ensure_ascii=False), encoding="utf-8")

    manifest_path = tmp_path / "chassis-manifest.json"
    manifest = {
        "width": 1920,
        "height": 1080,
        "orientation": "landscape",
        "staticAssets": {"fontFile": "assets/fonts/font_0.woff2"},
        "scenes": [
            {
                "id": "scene-01-interact",
                "domId": "scene-01-interact",
                "compositionSrc": "compositions/scene-01-interact.html",
                "startSec": 0.0,
                "durationSec": 6.2,
                "fromLine": 1,
                "toLine": 2,
                "lines": [
                    {"index": 1, "narration": tl_rows[0]["narration"], "offsetSec": 0.0, "durationSec": 3.0},
                    {"index": 2, "narration": tl_rows[1]["narration"], "offsetSec": 3.1, "durationSec": 3.0},
                ],
            }
        ],
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    sb = {
        "schemaVersion": "2.0-sticker-stage",
        "orientation": "landscape",
        "scenes": [
            {
                "id": "scene-01-interact",
                "background": str(bg),
                "beats": [
                    {
                        "id": "B01",
                        "fromLine": 1,
                        "toLine": 1,
                        "mode": "dual_interact",
                        "left": {"asset": str(char_a), "label": "痞老板"},
                        "centerProp": {"asset": str(prop_mid), "label": "假单价牌", "scale": 0.95},
                        "right": {"asset": str(char_b), "label": "海绵宝宝"},
                        "arrow": "right",
                    },
                    {
                        "id": "B02",
                        "fromLine": 2,
                        "toLine": 2,
                        "mode": "stage_group",
                        "badge": "三方同框对质",
                        "items": [
                            {"asset": str(char_a), "label": "买方"},
                            {"asset": str(prop_alt), "label": "凭证", "role": "prop", "scale": 0.85},
                            {"asset": str(char_b), "label": "典当行"},
                        ],
                    },
                ],
            }
        ],
    }
    # 故意错开相邻复用：B01 与 B02 都用 char_a/char_b 时门禁必须拦截；换不同图可放行
    audit_adj = compiler.validate_storyboard_quality(sb, manifest)
    assert any("[ADJACENT_ASSET_REPEAT]" in e for e in audit_adj["errors"])

    # 换独立素材后通过门禁并完成编译 + 预审拼版
    char_c = tmp_path / "char_c.png"
    char_d = tmp_path / "char_d.png"
    Image.new("RGBA", (220, 220), (240, 160, 40, 255)).save(char_c)
    Image.new("RGBA", (220, 220), (80, 140, 240, 255)).save(char_d)
    sb["scenes"][0]["beats"][1]["items"][0]["asset"] = str(char_c)
    sb["scenes"][0]["beats"][1]["items"][2]["asset"] = str(char_d)

    sb_path = tmp_path / "storyboard.json"
    sb_path.write_text(json.dumps(sb, ensure_ascii=False), encoding="utf-8")

    proj_dir = tmp_path / "project"
    res = compiler.compile_storyboard(
        storyboard_path=sb_path,
        manifest_path=manifest_path,
        project_dir=proj_dir,
        root_dir=tmp_path,
    )
    assert res["ok"] is True
    assert res["qualityAudit"]["multiSubjectBeatCount"] == 2
    scene_html = (proj_dir / "compositions" / "scene-01-interact.html").read_text(encoding="utf-8")
    assert "dual-with-center" in scene_html
    assert "dual-center-prop" in scene_html
    assert "group-wrap-n3" in scene_html
    assert "group-slot-prop" in scene_html

    # 预审拼版正常渲染不报错
    audit_jpg = tmp_path / "multi_preflight.jpg"
    sheet_res = beat_audit.build_preflight_audit_sheet(
        storyboard_path=sb_path,
        timeline_path=tl_path,
        out_path=audit_jpg,
        cols=2,
        root_dir=tmp_path,
    )
    assert sheet_res["ok"] is True
    assert audit_jpg.exists() and audit_jpg.stat().st_size > 2000

    # 失败路径：stage_group items 不足 2 项必须被静态门禁拦截
    bad_group_sb = {
        "scenes": [
            {
                "id": "scene-01-interact",
                "beats": [
                    {"id": "BAD1", "fromLine": 1, "toLine": 1, "mode": "stage_group", "items": [{"asset": str(char_a)}]},
                ],
            }
        ]
    }
    bad_audit = compiler.validate_storyboard_quality(bad_group_sb, manifest)
    assert bad_audit["ok"] is False
    assert any("[STAGE_GROUP_INVALID_ITEMS]" in e for e in bad_audit["errors"])

    # 边界：长剧情 (>=6 正文镜) 全程无 dual_interact / stage_group 发出非阻断告警
    solo_sb = {
        "scenes": [
            {
                "id": "scene-01-interact",
                "beats": [
                    {"id": f"S{i}", "fromLine": 1, "toLine": 1, "mode": "center_sticker", "asset": f"u_{i}.png"}
                    for i in range(1, 7)
                ],
            }
        ]
    }
    solo_audit = compiler.validate_storyboard_quality(solo_sb, manifest)
    assert solo_audit["ok"] is True
    assert any("[NO_MULTI_SUBJECT_BEAT]" in w for w in solo_audit["warnings"])

    # Schema 同步声明新模式与字段
    schema = compiler.build_storyboard_schema()
    assert "stage_group" in schema["allowedModes"]
    assert "centerProp" in schema["beat"]
    assert "items" in schema["beat"]

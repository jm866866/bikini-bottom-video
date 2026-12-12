# -*- coding: utf-8 -*-
"""test_build_hf_chassis.py — 比奇堡 HyperFrames 底盘生成器单元测试。"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

TOOLS_DIR = Path(__file__).resolve().parents[1] / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

# 依赖本机自备的视觉资产（assets/bikini-bottom/）；纯开源仓库未附带资产时整组跳过。
_ASSETS = Path(__file__).resolve().parents[2] / "assets" / "bikini-bottom"
pytestmark = pytest.mark.skipif(
    not _ASSETS.is_dir(), reason="local media assets (assets/bikini-bottom) not provided"
)

from build_hf_chassis import (  # noqa: E402
    DEFAULT_DISCLAIMER,
    MAX_HOOK_BGM_SEC,
    MIN_BUILTIN_BGM_VOLUME,
    build_chassis,
    compute_bgm_clips,
    highlight_dual_keywords_html,
    main,
    parse_scenes_spec,
)


def _sample_timeline(n: int = 12) -> list[dict]:
    rows = []
    cur = 0.0
    for i in range(1, n + 1):
        dur = 3.0
        rows.append(
            {
                "index": i,
                "id": f"scene_{i:02d}",
                "narration": f"第{i}句，海绵宝宝用智能合约防假合约重放。",
                "startSec": round(cur, 2),
                "durationSec": dur,
                "audioPath": f"output/current/audio/scene_{i:03d}.mp3",
            }
        )
        cur += dur + 0.08
    return rows


def _write_timeline(tmp_path: Path, n: int = 12, gap: float = 0.08) -> Path:
    tl_path = tmp_path / "timeline.json"
    tl_path.write_text(json.dumps(_sample_timeline(n), ensure_ascii=False), encoding="utf-8")
    return tl_path


def _seed_builtin_bgm(proj: Path) -> None:
    """在 project/assets/audio/ 放两个占位文件，让 compute_bgm_clips 走内置 BGM 分支。"""
    audio = proj / "assets" / "audio"
    audio.mkdir(parents=True, exist_ok=True)
    for name in ("bgm_hook_suspense.wav", "bgm_main_bikini.wav"):
        (audio / name).write_bytes(b"RIFF0000WAVEfmt ")


# ---------------------------------------------------------------- 三道新增防线

def test_hook_bgm_explicit_over_limit_is_rejected(tmp_path: Path) -> None:
    """失败路径：显式 hook_end_sec > 10.5 必须 raise（10.74s BGM 的尾部静音风险）。"""
    lines = [
        {"index": i, "startSec": round((i - 1) * 3.08, 2), "durationSec": 3.0,
         "endSec": round((i - 1) * 3.08 + 3.0, 2), "audioFile": f"scene_{i:03d}.mp3",
         "narration": f"第{i}句"}
        for i in range(1, 13)
    ]
    proj = tmp_path / "proj"
    _seed_builtin_bgm(proj)

    with pytest.raises(ValueError, match="超过安全上限"):
        compute_bgm_clips(
            lines, 37.0, proj,
            hook_end_line=1,
            hook_end_sec=MAX_HOOK_BGM_SEC + 0.24,
        )


def test_hook_bgm_explicit_over_limit_is_rejected_without_hook_wav(tmp_path: Path) -> None:
    """失败路径（QA 缺陷 3）：hook_wav 不存在时，显式超限值同样必须 raise。

    旧实现把校验嵌在 `hook_wav.exists()` 分支里，缺文件时 12.0s 会被静默接受。
    """
    lines = [
        {"index": i, "startSec": round((i - 1) * 3.08, 2), "durationSec": 3.0,
         "endSec": round((i - 1) * 3.08 + 3.0, 2), "audioFile": f"scene_{i:03d}.mp3",
         "narration": f"第{i}句"}
        for i in range(1, 13)
    ]
    proj = tmp_path / "proj-no-bgm"
    (proj / "assets" / "audio").mkdir(parents=True)

    with pytest.raises(ValueError, match="超过安全上限"):
        compute_bgm_clips(
            lines, 37.0, proj,
            hook_end_line=1,
            hook_end_sec=MAX_HOOK_BGM_SEC + 1.5,
        )


def test_hook_bgm_explicit_over_limit_is_rejected_when_hook_end_line_zero(tmp_path: Path) -> None:
    """失败路径（QA 缺陷 3 边界）：hook_end_line=0（不生成 hook 段）时超限值也必须 raise。"""
    lines = [
        {"index": i, "startSec": round((i - 1) * 3.08, 2), "durationSec": 3.0,
         "endSec": round((i - 1) * 3.08 + 3.0, 2), "audioFile": f"scene_{i:03d}.mp3",
         "narration": f"第{i}句"}
        for i in range(1, 13)
    ]
    proj = tmp_path / "proj"
    _seed_builtin_bgm(proj)

    with pytest.raises(ValueError, match="超过安全上限"):
        compute_bgm_clips(
            lines, 37.0, proj,
            hook_end_line=0,
            hook_end_sec=12.0,
        )


def test_hook_bgm_explicit_at_limit_is_accepted(tmp_path: Path) -> None:
    """边界：恰好等于 10.5 合法（上限是闭区间）。"""
    lines = [
        {"index": i, "startSec": round((i - 1) * 3.08, 2), "durationSec": 3.0,
         "endSec": round((i - 1) * 3.08 + 3.0, 2), "audioFile": f"scene_{i:03d}.mp3",
         "narration": f"第{i}句"}
        for i in range(1, 13)
    ]
    proj = tmp_path / "proj"
    _seed_builtin_bgm(proj)

    clips = compute_bgm_clips(lines, 37.0, proj, hook_end_line=1, hook_end_sec=MAX_HOOK_BGM_SEC)
    hook = next(c for c in clips if c["id"] == "bgm-hook")
    assert hook["duration"] <= MAX_HOOK_BGM_SEC


def test_hook_bgm_auto_inferred_is_clamped(tmp_path: Path) -> None:
    """通过路径：自动推断的 hook 结束点超过 10.5 时静默钳制，不 raise。"""
    # 第 5 句起点 12.32s > 10.5 → hook_end_line=4 会推断出超限的 hook
    lines = [
        {"index": i, "startSec": round((i - 1) * 3.08, 2), "durationSec": 3.0,
         "endSec": round((i - 1) * 3.08 + 3.0, 2), "audioFile": f"scene_{i:03d}.mp3",
         "narration": f"第{i}句"}
        for i in range(1, 13)
    ]
    proj = tmp_path / "proj"
    _seed_builtin_bgm(proj)

    clips = compute_bgm_clips(lines, 37.0, proj, hook_end_line=4)
    hook = next(c for c in clips if c["id"] == "bgm-hook")
    assert hook["duration"] <= MAX_HOOK_BGM_SEC


def test_bgm_double_attenuation_is_rejected(tmp_path: Path) -> None:
    """失败路径：内置 BGM 音量 < 0.5 且未显式放行时必须 raise（防二次衰减）。"""
    lines = [
        {"index": i, "startSec": round((i - 1) * 3.08, 2), "durationSec": 3.0,
         "endSec": round((i - 1) * 3.08 + 3.0, 2), "audioFile": f"scene_{i:03d}.mp3",
         "narration": f"第{i}句"}
        for i in range(1, 13)
    ]
    proj = tmp_path / "proj"
    _seed_builtin_bgm(proj)

    with pytest.raises(ValueError, match="二次衰减"):
        compute_bgm_clips(lines, 37.0, proj, hook_end_line=1, bgm_volume=0.3)


def test_bgm_attenuation_boundary_and_override(tmp_path: Path) -> None:
    """边界：恰好 0.5 合法；低于 0.5 但显式放行也合法。"""
    lines = [
        {"index": i, "startSec": round((i - 1) * 3.08, 2), "durationSec": 3.0,
         "endSec": round((i - 1) * 3.08 + 3.0, 2), "audioFile": f"scene_{i:03d}.mp3",
         "narration": f"第{i}句"}
        for i in range(1, 13)
    ]
    proj = tmp_path / "proj"
    _seed_builtin_bgm(proj)

    assert compute_bgm_clips(lines, 37.0, proj, hook_end_line=1, bgm_volume=MIN_BUILTIN_BGM_VOLUME)
    clips = compute_bgm_clips(
        lines, 37.0, proj, hook_end_line=1, bgm_volume=0.3, allow_bgm_attenuation=True
    )
    assert all(c["volume"] == 0.3 for c in clips)


def test_bgm_attenuation_guard_skipped_without_builtin_bgm(tmp_path: Path) -> None:
    """边界：工程里没有内置 BGM 时不做二次衰减判定（不误伤自定义 BGM 流程）。"""
    lines = [
        {"index": i, "startSec": round((i - 1) * 3.08, 2), "durationSec": 3.0,
         "endSec": round((i - 1) * 3.08 + 3.0, 2), "audioFile": f"scene_{i:03d}.mp3",
         "narration": f"第{i}句"}
        for i in range(1, 13)
    ]
    proj = tmp_path / "proj_empty"
    (proj / "assets" / "audio").mkdir(parents=True)
    assert compute_bgm_clips(lines, 37.0, proj, hook_end_line=1, bgm_volume=0.1) == []


@pytest.mark.parametrize(
    "bad_disclaimer",
    ["Web3 科普，不构成投资建议", "web3 内容仅作科普", "本视频讲解区块链知识", "链上数据仅作科普"],
)
def test_disclaimer_web3_words_rejected(tmp_path: Path, bad_disclaimer: str) -> None:
    """失败路径：免责声明含 Web3 / 区块链 / 链上 必须 raise（国内防限流铁律）。"""
    tl_path = _write_timeline(tmp_path, 6)
    with pytest.raises(ValueError, match="--allow-web3"):
        build_chassis(
            timeline_path=tl_path,
            project_dir=tmp_path / "p_bad_disc",
            disclaimer=bad_disclaimer,
        )


def test_disclaimer_default_and_allow_web3_override(tmp_path: Path) -> None:
    """通过路径：默认免责声明合法；显式 allow_web3 时放行。"""
    tl_path = _write_timeline(tmp_path, 6)
    assert build_chassis(
        timeline_path=tl_path, project_dir=tmp_path / "p_ok"
    )["disclaimer"] == DEFAULT_DISCLAIMER

    manifest = build_chassis(
        timeline_path=tl_path,
        project_dir=tmp_path / "p_allow",
        disclaimer="Web3 内容仅作科普，不构成任何投资建议",
        allow_web3=True,
    )
    assert manifest["ok"] is True


def test_cli_flags_for_new_guards(tmp_path: Path) -> None:
    """CLI：--allow-web3 / --allow-bgm-attenuation / --hook-end-sec 三个新开关真实生效。"""
    tl_path = _write_timeline(tmp_path, 6)

    # 1) --allow-web3 放行
    assert main([
        "--timeline", str(tl_path),
        "--project-dir", str(tmp_path / "cli_allow"),
        "--disclaimer", "Web3 内容仅作科普，不构成任何投资建议",
        "--allow-web3",
    ]) == 0

    # 2) 不传 --allow-web3 时被拦
    assert main([
        "--timeline", str(tl_path),
        "--project-dir", str(tmp_path / "cli_block"),
        "--disclaimer", "Web3 内容仅作科普，不构成任何投资建议",
    ]) == 1

    # 3) --hook-end-sec 超过上限被拦
    assert main([
        "--timeline", str(tl_path),
        "--project-dir", str(tmp_path / "cli_hook"),
        "--hook-end-sec", "12.0",
    ]) == 1

    # 4) --allow-bgm-attenuation 放行低音量
    assert main([
        "--timeline", str(tl_path),
        "--project-dir", str(tmp_path / "cli_atten"),
        "--bgm-volume", "0.3",
        "--allow-bgm-attenuation",
    ]) == 0


def test_landscape_normal_non_overwrite_and_dual_keywords(tmp_path: Path) -> None:
    """正常路径：横屏生成 + 双色高亮 + 免责胶囊 + 绝不覆盖已有 scene-*.html + 精确 offsetSec。"""
    tl_path = tmp_path / "timeline.json"
    tl_path.write_text(json.dumps(_sample_timeline(12), ensure_ascii=False), encoding="utf-8")
    proj = tmp_path / "project"
    comp = proj / "compositions"
    comp.mkdir(parents=True)

    custom = "<template><!-- CUSTOM_BIKINI_HOOK_KEEP --></template>"
    (comp / "scene-01-hook.html").write_text(custom, encoding="utf-8")

    manifest = build_chassis(
        timeline_path=tl_path,
        project_dir=proj,
        scenes_spec="scene-01-hook:1-3,scene-02-explain:4-8,scene-03-blackboard:9-12",
        orientation="landscape",
        keywords=["智能合约"],
        red_keywords=["假合约", "重放"],
        emit_stubs=True,
    )

    assert manifest["ok"] is True
    assert manifest["width"] == 1920
    assert manifest["height"] == 1080
    assert "compositions/scene-01-hook.html" in manifest["skippedExistingScenes"]
    assert "compositions/scene-02-explain.html" in manifest["stubbedScenes"]
    assert (comp / "scene-01-hook.html").read_text(encoding="utf-8") == custom

    # 验证 index.html 挂载 3 场 + 12 VO + BGM
    idx_html = (proj / "index.html").read_text(encoding="utf-8")
    assert 'data-composition-src="compositions/scene-01-hook.html"' in idx_html
    assert 'id="vo-12"' in idx_html
    assert 'id="bgm-hook"' in idx_html
    assert 'id="bgm-main"' in idx_html

    # 验证 captions.html 含合规免责声明、双色关键词且 12 句字幕严格零重叠
    cap_html = (comp / "captions.html").read_text(encoding="utf-8")
    assert DEFAULT_DISCLAIMER in cap_html
    assert '<span class="hl">智能合约</span>' in cap_html
    assert '<span class="red">假合约</span>' in cap_html

    caps = re.findall(r'id:\s*"#cap-\d+",\s*s:\s*([0-9.]+),\s*e:\s*([0-9.]+)', cap_html)
    assert len(caps) == 12
    for (s1, e1), (s2, _) in zip(caps, caps[1:]):
        assert float(e1) <= float(s2) + 1e-6

    # 验证每场首句 offsetSec == 0.0
    for sc in manifest["scenes"]:
        assert sc["lines"][0]["offsetSec"] == 0.0


def test_portrait_and_auto_scene_split(tmp_path: Path) -> None:
    """边界条件：竖屏 1080×1920 + 留空 --scenes 自动分段 + 右侧留白 ≥140px。"""
    tl_path = tmp_path / "timeline.json"
    tl_path.write_text(json.dumps(_sample_timeline(18), ensure_ascii=False), encoding="utf-8")
    proj = tmp_path / "proj_portrait"

    manifest = build_chassis(
        timeline_path=tl_path,
        project_dir=proj,
        orientation="portrait",
    )

    assert manifest["width"] == 1080
    assert manifest["height"] == 1920
    assert manifest["scenes"][0]["id"] == "scene-01-hook"
    assert manifest["scenes"][-1]["id"].endswith("-blackboard")
    cap_html = (proj / "compositions" / "captions.html").read_text(encoding="utf-8")
    assert "right: 140px" in cap_html
    assert "bottom: 360px" in cap_html


def test_failure_paths_bad_scenes_and_empty_disclaimer(tmp_path: Path) -> None:
    """失败路径：非连续场次行号、空免责声明必须拒绝。"""
    tl_path = tmp_path / "timeline.json"
    tl_path.write_text(json.dumps(_sample_timeline(6), ensure_ascii=False), encoding="utf-8")

    # 1. 漏覆盖行号 -> 报错
    with pytest.raises(ValueError, match="连续覆盖"):
        parse_scenes_spec("scene-01-hook:1-2,scene-02-end:4-6", 6)

    # 2. 清空免责声明 -> CLI 返回 1
    rc = main(
        [
            "--timeline",
            str(tl_path),
            "--project-dir",
            str(tmp_path / "p_bad"),
            "--disclaimer",
            "",
        ]
    )
    assert rc == 1

    # 3. 关键词转义且红色优先于黄色
    out = highlight_dual_keywords_html("<假合约>&安全", ["假合约", "安全"], ["假合约"])
    assert out == '&lt;<span class="red">假合约</span>&gt;&amp;<span class="hl">安全</span>'


def test_chapter_bar_landscape_custom_and_shorthand(tmp_path: Path) -> None:
    """顶部章节进度条：横屏默认开启 + 自定义标题 + 按时长比例 flex + 避让免责声明。"""
    tl_path = tmp_path / "timeline.json"
    tl_path.write_text(json.dumps(_sample_timeline(12), ensure_ascii=False), encoding="utf-8")

    # 1. --chapters 显式中文标题
    proj1 = tmp_path / "proj_ch_custom"
    m1 = build_chassis(
        timeline_path=tl_path,
        project_dir=proj1,
        scenes_spec="scene-01-hook:1-2,scene-02-trap:3-8,scene-03-blackboard:9-12",
        orientation="landscape",
        chapters=["前言", "核心拆解", "结语"],
    )
    assert m1["chapterBar"]["enabled"] is True
    assert [c["label"] for c in m1["chapterBar"]["chapters"]] == ["前言", "核心拆解", "结语"]
    assert m1["safeZone"]["disclaimer"] == "top:72px;right:72px"
    cap1 = (proj1 / "compositions" / "captions.html").read_text(encoding="utf-8")
    assert 'id="global-chapter-bar"' in cap1
    assert 'id="chapter-progress-fill"' in cap1
    assert "前言" in cap1 and "核心拆解" in cap1 and "结语" in cap1
    assert "top: 72px; right: 72px;" in cap1
    assert 'tl.fromTo("#chapter-progress-fill"' in cap1

    # 2. --scenes 内嵌 ':标题' 简写
    proj2 = tmp_path / "proj_ch_short"
    m2 = build_chassis(
        timeline_path=tl_path,
        project_dir=proj2,
        scenes_spec="scene-01-hook:1-3:开篇提问,scene-02-main:4-9:底层机制,scene-03-end:10-12:复盘收尾",
        orientation="landscape",
    )
    assert [c["label"] for c in m2["chapterBar"]["chapters"]] == ["开篇提问", "底层机制", "复盘收尾"]


def test_chapter_bar_portrait_opt_out_and_mismatch_error(tmp_path: Path) -> None:
    """顶部章节进度条：竖屏安全区落位 + --no-chapter-bar 关闭 + 数量不匹配报错。"""
    tl_path = tmp_path / "timeline.json"
    tl_path.write_text(json.dumps(_sample_timeline(9), ensure_ascii=False), encoding="utf-8")

    # 1. 竖屏自动推导中文默认章节名并落位 top:172px（免责声明下方、舞台上方）
    proj_p = tmp_path / "proj_p"
    mp = build_chassis(
        timeline_path=tl_path,
        project_dir=proj_p,
        scenes_spec="scene-01-hook:1-2,scene-02-mechanism:3-6,scene-03-blackboard:7-9",
        orientation="portrait",
    )
    assert mp["chapterBar"]["enabled"] is True
    assert [c["label"] for c in mp["chapterBar"]["chapters"]] == ["前言", "核心机制", "复盘结语"]
    cap_p = (proj_p / "compositions" / "captions.html").read_text(encoding="utf-8")
    assert "top: 172px; left: 48px; right: 48px; height: 54px;" in cap_p

    # 2. --no-chapter-bar 关闭后不渲染进度条，横屏免责声明回位 top:48px
    proj_off = tmp_path / "proj_off"
    rc_off = main(
        [
            "--timeline",
            str(tl_path),
            "--project-dir",
            str(proj_off),
            "--orientation",
            "landscape",
            "--no-chapter-bar",
        ]
    )
    assert rc_off == 0
    cap_off = (proj_off / "compositions" / "captions.html").read_text(encoding="utf-8")
    assert 'id="global-chapter-bar"' not in cap_off
    assert "top: 48px; right: 72px;" in cap_off

    # 3. 失败路径：--chapters 数量与场次不一致时 CLI 返回 1
    rc_bad = main(
        [
            "--timeline",
            str(tl_path),
            "--project-dir",
            str(tmp_path / "proj_bad_ch"),
            "--scenes",
            "scene-01-hook:1-3,scene-02-main:4-6,scene-03-end:7-9",
            "--chapters",
            "只有两个,章节",
        ]
    )
    assert rc_bad == 1

# -*- coding: utf-8 -*-
"""回归审计缺陷：封面手册被误删导致全局 style1 断链，AGENTS/CLAUDE 丢失生产流水线。

本测试只锁两件不可再丢的事实：手册存在且保留 dark_question 标准；根契约逐字节一致。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HANDBOOK = ROOT / "content" / "模板" / "比奇堡爆款封面视觉设计标准与资产手册.md"


def test_cover_handbook_exists_and_keeps_dark_question_standards():
    """手册是全局 biqiaobao-cover-generator/style1 的视觉真身，缺失即断链。"""
    assert HANDBOOK.is_file(), "封面视觉手册缺失，全局 style1 引用会断链"

    size = HANDBOOK.stat().st_size
    assert 2000 <= size <= 4500, f"手册体积 {size}B 超出 2000–4500B 维护区间"

    text = HANDBOOK.read_text(encoding="utf-8")
    for anchor in (
        "dark_question",
        "1080×1920",
        "1080×1440",
        "1920×1080",
        "y: 240..1680",
        "x: 240..1680",
        "#FFE500",
        "#FFD200",
        "#000000",
        "特粗黑体",
        "综艺大黑",
        "方正大黑",
        "经济学：比奇堡的故事",
        "composite_cover.py",
    ):
        assert anchor in text, f"手册丢失 dark_question 标准锚点: {anchor}"


def test_agents_and_claude_are_byte_identical_and_keep_pipeline():
    """AGENTS.md 与 CLAUDE.md 必须逐字节一致，且保留流水线与导演规则。"""
    agents = (ROOT / "AGENTS.md").read_bytes()
    claude = (ROOT / "CLAUDE.md").read_bytes()
    assert agents == claude, "AGENTS.md 与 CLAUDE.md 必须逐字节一致"
    assert 2400 <= len(agents) <= 3800, f"根契约体积 {len(agents)}B 超出 2400–3800B 维护区间"

    text = agents.decode("utf-8")
    for anchor in (
        "gatekeeper.py",
        "克隆音色",
        "episode_preflight.py",
        "compile_sticker_scenes.py",
        "hyperframes render",
        "composite_cover.py",
        "发布文案包.md",
        "finalize_mp4.py",
        "50–65",
        "1.2–2",
        "5–8 秒",
        "content/模板/比奇堡爆款封面视觉设计标准与资产手册.md",
        "content/_hub/_Style-Guide.md",
    ):
        assert anchor in text, f"根契约丢失关键锚点: {anchor}"

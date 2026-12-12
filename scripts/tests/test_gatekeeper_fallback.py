#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_gatekeeper_fallback.py — 纯开源本地兜底门禁回归测试（不依赖外部写作/封面/发布技能）。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
LINT_DIR = ROOT_DIR / "scripts" / "lint"
if str(LINT_DIR) not in sys.path:
    sys.path.insert(0, str(LINT_DIR))

import gatekeeper  # noqa: E402


def _good_script_text() -> str:
    lines = [
        "注意看，今天蟹老板清点金库时差点晕过去",
        "他愣了三秒",
        "昨晚他随手从历史流水里复制了个收款号",
        "只差中间几个字母",
        "痞老板早就伪造了头尾一模一样的假收款地址",
        "蟹老板按了确认",
        "整箱金币瞬间流进了对面的秘密账户",
        "派大星蹲在门口数着空盒完全没看懂",
        "珊迪调出对账记录当场揪出这招投毒套路",
        "记住转账前务必逐字核对中间字符",
        "别图省事直接复制历史记录",
        "把常用收款方提前存进白名单才稳妥",
    ]
    return "\n".join(lines) + "\n"


def test_script_fallback_passes_valid_script(tmp_path, monkeypatch):
    """正常路径：无外部 rule_engine 时加载本地 lint_rules.example.json，合规文案直接 PASS。"""
    p = tmp_path / "good.txt"
    p.write_text(_good_script_text(), encoding="utf-8")

    monkeypatch.setattr(gatekeeper, "FORBIDDEN_WORDS_MAP", {"稳赚不赔": "可能亏损"})
    gk = gatekeeper.QualityGatekeeper(stage="script", target_file=str(p), auto_heal=False)
    gk.rule_engine = None
    code = gk.run(output_json=True)

    assert code == gatekeeper.EXIT_PASS, gk.errors
    assert not any(e["rule"] == "RISK_ENGINE_UNAVAILABLE" for e in gk.errors)
    assert any("本地基础规则" in w for w in gk.warnings)


def test_script_fallback_blocks_forbidden_word(tmp_path, monkeypatch):
    """失败路径：本地兜底模式遇到违禁词必须硬拦截，并给出替换建议。"""
    p = tmp_path / "bad.txt"
    bad_text = _good_script_text().replace("把常用收款方提前存进白名单才稳妥", "稳赚不赔的项目闭眼冲就行")
    p.write_text(bad_text, encoding="utf-8")

    monkeypatch.setattr(gatekeeper, "FORBIDDEN_WORDS_MAP", {"稳赚不赔": "可能亏损"})
    gk = gatekeeper.QualityGatekeeper(stage="script", target_file=str(p), auto_heal=False)
    gk.rule_engine = None
    code = gk.run(output_json=True)

    assert code == gatekeeper.EXIT_HARD_REJECT
    assert any(e["rule"] == "FORBIDDEN_COMPLIANCE_WORDS" for e in gk.errors)


def test_script_fallback_fails_closed_when_all_rules_empty(tmp_path, monkeypatch):
    """失败路径：外部引擎与本地兜底词表都为空时，仍必须阻断，绝不静默通过。"""
    p = tmp_path / "empty_rules.txt"
    p.write_text(_good_script_text(), encoding="utf-8")

    monkeypatch.setattr(gatekeeper, "FORBIDDEN_WORDS_MAP", {})
    gk = gatekeeper.QualityGatekeeper(stage="script", target_file=str(p), auto_heal=False)
    gk.rule_engine = None
    code = gk.run(output_json=True)

    assert code == gatekeeper.EXIT_HARD_REJECT
    assert any(e["rule"] == "RISK_ENGINE_UNAVAILABLE" for e in gk.errors)


def test_render_fallback_uses_builtin_cover_contract_and_skips_missing_social_auditor(tmp_path, monkeypatch):
    """边界路径：无外部封面/发布技能时，render 阶段对完整封面放行且对缺省 social 审计仅告警。"""
    from PIL import Image

    out_dir = tmp_path / "ep"
    out_dir.mkdir()
    # 创建 >500KB 占位 mp4（确保通过体积门槛）
    (out_dir / "video.mp4").write_bytes(b"\x00" * (600 * 1024))
    Image.new("RGB", (1080, 1920), (0, 0, 0)).save(out_dir / "cover_9_16.png", format="PNG")
    Image.new("RGB", (1920, 1080), (0, 0, 0)).save(out_dir / "cover_16_9.png", format="PNG")
    (out_dir / "发布文案包.md").write_text("# 发布文案包\n测试内容\n", encoding="utf-8")

    monkeypatch.setattr(gatekeeper, "audit_social_package_file", None)
    monkeypatch.setattr(gatekeeper, "get_audio_duration", lambda _p: 55.0)
    gk = gatekeeper.QualityGatekeeper(stage="render", target_file=str(out_dir))
    code = gk.run(output_json=True)

    assert code == gatekeeper.EXIT_PASS, gk.errors
    assert gk.metrics_summary["covers_ready"] is True
    assert gk.metrics_summary["social_package_passed"] is None
    assert any("social-publish-pack" in w for w in gk.warnings)

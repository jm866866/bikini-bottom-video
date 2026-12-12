# -*- coding: utf-8 -*-
"""test_repo_policy_lint.py — 仓库策略可执行门禁回归测试。

覆盖每个检查项的正常 / 边界 / 失败三条路径，全部在 pytest tmp_path 内造最小仓库，
不碰真实工作区。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

LINT_DIR = Path(__file__).resolve().parents[1] / "lint"
if str(LINT_DIR) not in sys.path:
    sys.path.insert(0, str(LINT_DIR))

import repo_policy_lint as rpl  # noqa: E402

TOOLS_DIR = Path(__file__).resolve().parents[1] / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import ci_check  # noqa: E402


# ---------------------------------------------------------------- 夹具

def _hardlink(src: Path, dst: Path) -> None:
    """把 dst 替换为 src 的 NTFS 硬链接（dst 必须已存在且先移除）。"""
    if dst.exists():
        dst.unlink()
    os.link(src, dst)


def _make_repo(tmp_path: Path) -> Path:
    """造一个最小合法仓库：根目录三件套 + .agents/skills + content/_hub + scripts。"""
    root = tmp_path / "repo"
    root.mkdir()
    (root / "AGENTS.md").write_text("# AGENTS\n", encoding="utf-8")
    (root / "CLAUDE.md").write_text("# AGENTS\n", encoding="utf-8")
    (root / "README.md").write_text("# README\n", encoding="utf-8")
    (root / ".agents" / "skills" / "demo").mkdir(parents=True)
    (root / ".agents" / "skills" / "demo" / "SKILL.md").write_text("---\nname: demo\n---\n", encoding="utf-8")
    (root / "content" / "_hub").mkdir(parents=True)
    (root / "content" / "模板").mkdir(parents=True)
    (root / "scripts" / "tools").mkdir(parents=True)
    (root / "scripts" / "tests").mkdir(parents=True)
    (root / "scripts" / "lint").mkdir(parents=True)
    return root


# ---------------------------------------------------------------- check_clean_root

def test_clean_root_passes_for_allowed_files(tmp_path: Path) -> None:
    """正常路径：只有 AGENTS.md / CLAUDE.md / README.md 与点文件时 0 错误。"""
    root = _make_repo(tmp_path)
    (root / ".gitignore").write_text("x\n", encoding="utf-8")
    (root / ".env").write_text("x\n", encoding="utf-8")
    assert rpl.check_clean_root(root) == []


def test_clean_root_ignores_directories(tmp_path: Path) -> None:
    """边界：目录（哪怕叫 notes.md）不是文件，不应触发 Clean Root 违规。"""
    root = _make_repo(tmp_path)
    (root / "notes.md").mkdir()
    assert rpl.check_clean_root(root) == []


def test_clean_root_flags_stray_file(tmp_path: Path) -> None:
    """失败路径：根目录出现业务文件必须报错。"""
    root = _make_repo(tmp_path)
    stray = root / "debug.json"
    stray.write_text("{}", encoding="utf-8")
    errs = rpl.check_clean_root(root)
    assert len(errs) == 1
    assert errs[0]["rule"] == "CLEAN_ROOT_VIOLATION"
    assert "debug.json" in errs[0]["message"]


def test_clean_root_missing_root_reports_error(tmp_path: Path) -> None:
    """失败路径：根目录不存在时给出可读错误而不是抛异常。"""
    errs = rpl.check_clean_root(tmp_path / "nope")
    assert len(errs) == 1
    assert errs[0]["rule"] == "CLEAN_ROOT_UNREADABLE"


# ---------------------------------------------------------------- check_no_stale_counts

def test_stale_counts_passes_on_clean_docs(tmp_path: Path) -> None:
    """正常路径：文档不含硬编码计数时 0 错误。"""
    root = _make_repo(tmp_path)
    (root / "AGENTS.md").write_text(
        "# AGENTS\n- 当前可用 Skill（完整清单以 `.agents/skills/` 目录为准）：`demo`\n",
        encoding="utf-8",
    )
    assert rpl.check_no_stale_counts(root) == []


@pytest.mark.parametrize(
    "bad_line",
    [
        "本仓共 11 个 Skill",
        "当前可用 4 款本地技能",
        "已接入 9 项 Skill",
        "含 12 场景背景",
        "549 全量索引",
        "道具库（549 贴纸）",
    ],
)
def test_stale_counts_flags_each_pattern(tmp_path: Path, bad_line: str) -> None:
    """失败路径：每一种漂移计数写法都必须被拦下。"""
    root = _make_repo(tmp_path)
    (root / "content" / "_hub" / "_RULES-SSOT.md").write_text(bad_line + "\n", encoding="utf-8")
    errs = rpl.check_no_stale_counts(root)
    assert len(errs) == 1
    assert errs[0]["rule"] == "STALE_HARDCODE_COUNT"


def test_stale_counts_boundary_no_digits_is_fine(tmp_path: Path) -> None:
    """边界：只写「技能」但不带数字不是漂移计数，不得误报。"""
    root = _make_repo(tmp_path)
    (root / "content" / "_hub" / "_RULES-SSOT.md").write_text(
        "技能清单以目录为准；Skill 数量不要写死。\n", encoding="utf-8"
    )
    assert rpl.check_no_stale_counts(root) == []


def test_stale_counts_ignores_non_active_docs(tmp_path: Path) -> None:
    """边界：raw/ 等非活跃文档不在扫描范围内。"""
    root = _make_repo(tmp_path)
    (root / "raw").mkdir()
    (root / "raw" / "note.md").write_text("549 贴纸\n", encoding="utf-8")
    assert rpl.check_no_stale_counts(root) == []


# ---------------------------------------------------------------- check_single_style_invariant

def test_single_style_passes_without_deprecated_styles(tmp_path: Path) -> None:
    """正常路径：只提 bikini-bottom 时 0 错误。"""
    root = _make_repo(tmp_path)
    (root / "AGENTS.md").write_text("唯一风格 bikini-bottom\n", encoding="utf-8")
    assert rpl.check_single_style_invariant(root) == []


@pytest.mark.parametrize("negation", ["不再", "严禁", "禁止", "deprecated", "BAN", "test"])
def test_single_style_negation_lines_exempt(tmp_path: Path, negation: str) -> None:
    """边界：否定/豁免语境行提到废弃风格不算违规。"""
    root = _make_repo(tmp_path)
    (root / "content" / "_hub" / "_RULES-SSOT.md").write_text(
        f"{negation}使用 paper-collage 与 data-explainer\n", encoding="utf-8"
    )
    assert rpl.check_single_style_invariant(root) == []


def test_single_style_flags_routing_in_doc(tmp_path: Path) -> None:
    """失败路径：文档正面路由废弃风格必须报错。"""
    root = _make_repo(tmp_path)
    (root / "content" / "_hub" / "_RULES-SSOT.md").write_text(
        "可选风格：paper-collage\n", encoding="utf-8"
    )
    errs = rpl.check_single_style_invariant(root)
    assert len(errs) == 1
    assert errs[0]["rule"] == "DEPRECATED_STYLE_ROUTED"
    assert "paper-collage" in errs[0]["message"]


def test_single_style_flags_routing_in_script(tmp_path: Path) -> None:
    """失败路径：脚本里硬编码废弃风格路由同样必须报错。"""
    root = _make_repo(tmp_path)
    script = root / "scripts" / "tools" / "router.py"
    script.write_text("STYLE = 'data-explainer'\n", encoding="utf-8")
    errs = rpl.check_single_style_invariant(root)
    assert len(errs) == 1
    assert errs[0]["rule"] == "DEPRECATED_STYLE_ROUTED"


def test_single_style_excludes_its_own_test_file(tmp_path: Path) -> None:
    """边界：本检查器自己的测试必须构造坏样本，不得被自己的规则判为违规。"""
    root = _make_repo(tmp_path)
    own_test = root / "scripts" / "tests" / "test_repo_policy_lint.py"
    own_test.write_text("BAD = 'paper-collage'\n", encoding="utf-8")
    assert rpl.check_single_style_invariant(root) == []


# ---------------------------------------------------------------- check_no_fragile_ssot_lines

def test_fragile_ssot_passes_with_section_anchor(tmp_path: Path) -> None:
    """正常路径：只写 §章节锚点是推荐写法，不得误报。"""
    root = _make_repo(tmp_path)
    (root / ".agents" / "rules").mkdir(parents=True)
    (root / ".agents" / "rules" / "project.md").write_text(
        "写文案见 `content/_hub/_RULES-SSOT.md` §4–§5\n", encoding="utf-8"
    )
    assert rpl.check_no_fragile_ssot_lines(root) == []


@pytest.mark.parametrize(
    "bad_line",
    [
        "`content/_hub/_RULES-SSOT.md` §4–§5（L51–L116）",
        "见 SSOT §2（L30–L39）",
    ],
)
def test_fragile_ssot_flags_line_citations(tmp_path: Path, bad_line: str) -> None:
    """失败路径：硬编码 SSOT 行号引用必须报错。"""
    root = _make_repo(tmp_path)
    (root / ".agents" / "rules").mkdir(parents=True)
    (root / ".agents" / "rules" / "project.md").write_text(bad_line + "\n", encoding="utf-8")
    errs = rpl.check_no_fragile_ssot_lines(root)
    assert len(errs) == 1
    assert errs[0]["rule"] == "FRAGILE_SSOT_LINE_REF"


# ---------------------------------------------------------------- check_no_cross_repo_assets

def test_cross_repo_passes_on_own_assets(tmp_path: Path) -> None:
    """正常路径：只引用本仓 assets/ 时 0 错误。"""
    root = _make_repo(tmp_path)
    (root / "scripts" / "tools" / "ok.py").write_text(
        'P = "assets/bikini-bottom/props"\n', encoding="utf-8"
    )
    (root / "scripts" / "config").mkdir()
    (root / "scripts" / "config" / "ok.json").write_text(
        json.dumps({"dir": "assets/bikini-bottom"}), encoding="utf-8"
    )
    assert rpl.check_no_cross_repo_assets(root) == []


@pytest.mark.parametrize(
    "bad_line",
    [
        'SRC = "风格2/assets"',
        'SRC = "ext/风格2/props"',
    ],
)
def test_cross_repo_flags_style2_reference(tmp_path: Path, bad_line: str) -> None:
    """失败路径：脚本引用外部隔离仓库素材必须报错。"""
    root = _make_repo(tmp_path)
    (root / "scripts" / "tools" / "bad.py").write_text(bad_line + "\n", encoding="utf-8")
    errs = rpl.check_no_cross_repo_assets(root)
    assert len(errs) == 1
    assert errs[0]["rule"] == "CROSS_REPO_ASSET_REF"


def test_cross_repo_flags_json_config(tmp_path: Path) -> None:
    """失败路径：JSON 配置里的跨仓引用同样必须报错。"""
    root = _make_repo(tmp_path)
    (root / "scripts" / "config").mkdir()
    (root / "scripts" / "config" / "bad.json").write_text(
        json.dumps({"assetRoot": "风格2/assets"}), encoding="utf-8"
    )
    errs = rpl.check_no_cross_repo_assets(root)
    assert len(errs) == 1
    assert errs[0]["rule"] == "CROSS_REPO_ASSET_REF"


def test_cross_repo_excludes_tests_and_self(tmp_path: Path) -> None:
    """边界：scripts/tests/ 与本脚本自身可以（也必须）提到这些字样，不得自爆。"""
    root = _make_repo(tmp_path)
    (root / "scripts" / "tests" / "test_x.py").write_text(
        'BAD = "风格2/assets"\n', encoding="utf-8"
    )
    (root / "scripts" / "lint" / "repo_policy_lint.py").write_text(
        'PAT = "风格2"\n', encoding="utf-8"
    )
    assert rpl.check_no_cross_repo_assets(root) == []


# ---------------------------------------------------------------- validate_topic_dirname

@pytest.mark.parametrize(
    "good",
    ["2026-12-09-地址错一位", "2026-12-03-AI帮我付钱", "2026-11-29_利率一夜翻三倍"],
)
def test_topic_dirname_accepts_valid(good: str) -> None:
    """正常路径：合法中文选题名 0 错误。"""
    assert rpl.validate_topic_dirname(good) == []


@pytest.mark.parametrize("bad", ['选题?', '选题:一', 'a*b', 'a"b', 'a<b', 'a>b', 'a|b', 'a/b', 'a\\b'])
def test_topic_dirname_rejects_windows_illegal_chars(bad: str) -> None:
    """失败路径：Windows 非法字符与路径分隔符必须报错。"""
    errs = rpl.validate_topic_dirname(bad)
    assert errs
    assert any("非法字符" in e for e in errs)


@pytest.mark.parametrize("bad", ["选题🚀", "🔥爆款", "选题✅"])
def test_topic_dirname_rejects_emoji(bad: str) -> None:
    """失败路径：Emoji 必须报错。"""
    errs = rpl.validate_topic_dirname(bad)
    assert errs
    assert any("Emoji" in e for e in errs)


def test_topic_dirname_rejects_empty_and_whitespace() -> None:
    """失败路径：空串与首尾空白必须报错。"""
    assert rpl.validate_topic_dirname("") == ["选题目录名不能为空"]
    assert any("首尾含空白" in e for e in rpl.validate_topic_dirname(" 选题"))
    assert any("空格结尾" in e for e in rpl.validate_topic_dirname("选题 "))


def test_topic_dirname_boundary_trailing_dot() -> None:
    """边界：Windows 不允许以点结尾。"""
    assert any("空格结尾" in e for e in rpl.validate_topic_dirname("选题."))


def test_topic_dirname_boundary_over_length() -> None:
    """边界：超长目录名必须报错。"""
    assert any("过长" in e for e in rpl.validate_topic_dirname("选" * 121))


# ---------------------------------------------------------------- check_links_and_hardlinks

def test_links_pass_when_agents_and_claude_share_inode(tmp_path: Path) -> None:
    """正常路径：AGENTS/CLAUDE 内容一致（硬链接或独立同内容均可）+ skills.json 一致 → 0 错误。"""
    root = _make_repo(tmp_path)
    _hardlink(root / "AGENTS.md", root / "CLAUDE.md")
    payload = json.dumps({"skills": {}}, ensure_ascii=False)
    (root / ".agents" / "skills.json").write_text(payload, encoding="utf-8")
    for sub in (".claude", ".codex"):
        (root / sub).mkdir()
        (root / sub / "skills.json").write_text(payload, encoding="utf-8")
    assert rpl.check_links_and_hardlinks(root) == []


def test_links_flags_divergent_agents_and_claude(tmp_path: Path) -> None:
    """失败路径：AGENTS.md 与 CLAUDE.md 内容不一致时必须报错。"""
    root = _make_repo(tmp_path)
    (root / "CLAUDE.md").write_text("# 另一份内容\n", encoding="utf-8")
    errs = rpl.check_links_and_hardlinks(root)
    assert any(e["rule"] == "AGENTS_CLAUDE_CONTENT_MISMATCH" for e in errs)


def test_links_flags_desynced_skills_json(tmp_path: Path) -> None:
    """失败路径：副本 skills.json 与真身不一致必须报错。"""
    root = _make_repo(tmp_path)
    _hardlink(root / "AGENTS.md", root / "CLAUDE.md")
    (root / ".agents" / "skills.json").write_text('{"skills": {}}', encoding="utf-8")
    (root / ".claude").mkdir()
    (root / ".claude" / "skills.json").write_text('{"skills": {"x": {}}}', encoding="utf-8")
    errs = rpl.check_links_and_hardlinks(root)
    assert any(e["rule"] == "SKILLS_JSON_DESYNC" for e in errs)


def test_links_missing_copies_are_not_errors(tmp_path: Path) -> None:
    """边界：副本文件不存在时不报错（只校验存在的那几份）。"""
    root = _make_repo(tmp_path)
    _hardlink(root / "AGENTS.md", root / "CLAUDE.md")
    assert rpl.check_links_and_hardlinks(root) == []


# ---------------------------------------------------------------- CLI

def test_cli_check_topic_name_exit_codes(tmp_path: Path, capsys) -> None:
    """CLI：--check-topic-name 合法 exit 0、非法 exit 1。"""
    assert rpl.main(["--check-topic-name", "2026-12-09-选题"]) == 0
    capsys.readouterr()
    assert rpl.main(["--check-topic-name", "选题?"]) == 1
    capsys.readouterr()


def test_cli_check_topic_name_json(tmp_path: Path, capsys) -> None:
    """CLI：--check-topic-name + --json 输出结构化结果。"""
    rc = rpl.main(["--json", "--check-topic-name", "选题🚀"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert out["valid"] is False
    assert any("Emoji" in e for e in out["errors"])


def test_cli_clean_repo_exits_zero(tmp_path: Path, capsys) -> None:
    """CLI：干净的最小仓库 exit 0。"""
    root = _make_repo(tmp_path)
    _hardlink(root / "AGENTS.md", root / "CLAUDE.md")
    assert rpl.main(["--root", str(root)]) == 0
    capsys.readouterr()


def test_cli_dirty_repo_exits_one_and_json_reports(tmp_path: Path, capsys) -> None:
    """CLI：违规仓库 exit 1，--json 输出 error_count 与逐项 errors。"""
    root = _make_repo(tmp_path)
    (root / "stray.json").write_text("{}", encoding="utf-8")
    rc = rpl.main(["--root", str(root), "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert payload["error_count"] >= 1
    assert any(e["rule"] == "CLEAN_ROOT_VIOLATION" for e in payload["errors"])


def test_cli_skip_doc_hygiene_drops_doc_checks(tmp_path: Path, capsys) -> None:
    """CLI：--skip-doc-hygiene 时跳过计数/风格/SSOT 三项。"""
    root = _make_repo(tmp_path)
    _hardlink(root / "AGENTS.md", root / "CLAUDE.md")
    (root / "content" / "_hub" / "_RULES-SSOT.md").write_text(
        "本仓共 11 个 Skill，路由 paper-collage，见 SSOT §2（L30–L39）\n", encoding="utf-8"
    )
    assert rpl.main(["--root", str(root)]) == 1
    capsys.readouterr()
    assert rpl.main(["--root", str(root), "--skip-doc-hygiene"]) == 0
    capsys.readouterr()


def test_run_all_reports_every_registered_check(tmp_path: Path) -> None:
    """编排：run_all 必须返回 CHECK_REGISTRY 的全部键。"""
    root = _make_repo(tmp_path)
    results = rpl.run_all(root)
    assert set(results) == set(rpl.CHECK_REGISTRY)


# ---------------------------------------------------------------- ci_check JSON 二次判据

def _fake_scanner(out_name: str, payload: str) -> list[str]:
    """造一个「恒定 exit 0、但把问题写进 ASSET_AUDIT_OUT/<out_name>」的假扫描器。"""
    return [
        "-c",
        (
            "import json, os, pathlib;"
            "p = pathlib.Path(os.environ['ASSET_AUDIT_OUT']) / %r;"
            "p.write_text(%r, encoding='utf-8')"
            % (out_name, payload)
        ),
    ]


def _step(name: str, argv: list[str]) -> dict:
    return {"name": name, "argv": argv, "needs_audit_out": True, "desc": f"{name} 假步骤"}


def test_ci_check_fails_step_when_scanner_exits_zero_but_json_has_issues(tmp_path: Path) -> None:
    """失败路径（QA 缺陷 1）：扫描器 exit 0 却写了非空问题 JSON，ci_check 必须判 FAILED。"""
    audit_out = tmp_path / "audit-out"
    audit_out.mkdir()
    issues = json.dumps([["高", "AGENTS.md", 0, "SKILL_LIST_MISSING", "磁盘存在但文档未登记"]])
    result = ci_check.run_step(
        _step("index_consistency", _fake_scanner("index_consistency.json", issues)),
        str(audit_out), tmp_path,
    )
    assert result["exit_code"] == 0, "假扫描器本身必须是 exit 0（这正是假绿场景）"
    assert result["passed"] is False, "非空 index_consistency.json 必须让该步骤失败"
    assert result["json_problem_count"] == 1
    assert "SKILL_LIST_MISSING" in result["json_problems"][0]


def test_ci_check_passes_when_scanner_json_is_empty(tmp_path: Path) -> None:
    """正常路径：exit 0 且 JSON 为空数组 → 通过。"""
    audit_out = tmp_path / "audit-out"
    audit_out.mkdir()
    result = ci_check.run_step(
        _step("index_consistency", _fake_scanner("index_consistency.json", "[]")),
        str(audit_out), tmp_path,
    )
    assert result["passed"] is True
    assert "json_problems" not in result


def test_ci_check_fails_when_scanner_json_is_missing(tmp_path: Path) -> None:
    """边界：扫描器 exit 0 却根本没产出 JSON（没跑成）→ 判失败，不许假绿。"""
    audit_out = tmp_path / "audit-out"
    audit_out.mkdir()
    result = ci_check.run_step(
        _step("index_consistency", ["-c", "pass"]),
        str(audit_out), tmp_path,
    )
    assert result["exit_code"] == 0
    assert result["passed"] is False
    assert "缺失或无法解析" in result["json_problems"][0]


def test_ci_check_md_syntax_any_issue_fails(tmp_path: Path) -> None:
    """失败路径：md_syntax.json 出现任意一条阻断项 → 失败（脚本口径 BLOCKING == len(issues)）。"""
    audit_out = tmp_path / "audit-out"
    audit_out.mkdir()
    payload = json.dumps([["CORE", "README.md", 3, "FENCE_UNCLOSED", "代码围栏未闭合"]])
    result = ci_check.run_step(
        _step("md_syntax", _fake_scanner("md_syntax.json", payload)),
        str(audit_out), tmp_path,
    )
    assert result["passed"] is False
    assert "FENCE_UNCLOSED" in result["json_problems"][0]


def test_ci_check_md_links_ignores_append_only_log(tmp_path: Path) -> None:
    """边界：wiki/log.md 里的历史死链按 md_links.py 自身口径豁免，不得让 ci_check 误报。"""
    audit_out = tmp_path / "audit-out"
    audit_out.mkdir()
    broken = json.dumps([
        ["CONTENT", str(tmp_path / "wiki" / "log.md"), 12, "BROKEN_WIKILINK", "[[老页面]]"],
    ])
    (audit_out / "md_broken.json").write_text(broken, encoding="utf-8")
    (audit_out / "md_anchor_bad.json").write_text("[]", encoding="utf-8")

    result = ci_check.run_step(
        _step("md_links", ["-c", "pass"]), str(audit_out), tmp_path,
    )
    assert result["passed"] is True, f"append-only 日志的旧链接必须豁免: {result}"


def test_ci_check_md_links_own_repo_broken_link_fails(tmp_path: Path) -> None:
    """失败路径：非 append-only 的死链/坏锚点必须让 md_links 步骤失败。"""
    audit_out = tmp_path / "audit-out"
    audit_out.mkdir()
    broken = json.dumps([
        ["CORE", str(tmp_path / "README.md"), 7, "BROKEN_REL", "./missing.md -> missing.md"],
    ])
    (audit_out / "md_broken.json").write_text(broken, encoding="utf-8")
    (audit_out / "md_anchor_bad.json").write_text(
        json.dumps([["CORE", str(tmp_path / "README.md"), 9, "ANCHOR", "#不存在的标题"]]),
        encoding="utf-8",
    )

    result = ci_check.run_step(
        _step("md_links", ["-c", "pass"]), str(audit_out), tmp_path,
    )
    assert result["passed"] is False
    assert result["json_problem_count"] == 2

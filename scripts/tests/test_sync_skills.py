"""sync_skills.py 回归测试（2026-11-13 治理任务第一批 1-3）

覆盖三类历史缺陷：
  A. --dry-run 下，指向错误的 Junction 会被先 rmdir 再「不重建」，入口被真删；
  B. Junction 目标比较用 endswith 且区分大小写，兄弟目录会被误判为指向正确；
  C. ensure_hardlink 先删后建，建链接失败时目标文件丢失。

全部用例只在 pytest 的 tmp_path 里建 Junction / 硬链接，不碰真实工作区。
"""
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "sync-skills" / "sync_skills.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("sync_skills_under_test", SCRIPT_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


sync_skills = _load_module()


def _make_junction(link: Path, target: Path) -> None:
    """在 Windows 上用 cmd mklink /J 建 Junction，在 POSIX 上建目录软链接。"""
    if sys.platform != "win32":
        os.symlink(str(target), str(link), target_is_directory=True)
        return
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],
        check=True,
        capture_output=True,
        text=True,
    )


def _outcomes(reports):
    return " | ".join(reports)


# ---------------------------------------------------------------- 问题 B：路径比较

@pytest.mark.parametrize(
    ("raw_target", "raw_truth"),
    [
        ("C:\\proj\\truth", "C:\\proj\\truth"),               # 完全相同
        ("\\\\?\\C:\\proj\\truth", "C:\\proj\\truth"),        # 带 \\?\ 前缀
        ("\\\\?\\C:\\PROJ\\TRUTH", "C:\\proj\\truth"),        # 前缀 + 大小写不同
        ("C:\\proj/truth", "C:\\proj\\truth"),                # 分隔符混用（normpath 归一）
        ("C:\\proj\\truth\\", "C:\\proj\\truth"),             # 末尾反斜杠
    ],
)
def test_normalize_link_path_equal_cases(raw_target, raw_truth):
    assert sync_skills.normalize_link_path(raw_target) == sync_skills.normalize_link_path(raw_truth)


def test_normalize_link_path_rejects_sibling_prefix():
    """兄弟目录 .agents/skills-old 不能被判为指向 .agents/skills。"""
    assert sync_skills.normalize_link_path("C:\\proj\\.agents\\skills-old") != \
        sync_skills.normalize_link_path("C:\\proj\\.agents\\skills")


def test_ensure_junction_group_correct_target_reports_ok_and_touches_nothing(tmp_path):
    """正常路径：Junction 指向正确 → 报告 ✅，且链接本身（及其目标）不变。"""
    truth = tmp_path / "truth"
    truth.mkdir()
    entry_root = tmp_path / "proj"
    (entry_root / ".claude").mkdir(parents=True)
    link = entry_root / ".claude" / "skills"
    _make_junction(link, truth)

    reports = sync_skills.ensure_junction_group(
        str(entry_root), "skills", str(truth), [".claude"], dry_run=True
    )

    text = _outcomes(reports)
    assert "✅" in text
    assert "❌" not in text and "⚠️" not in text and "🔧" not in text
    assert os.path.lexists(link)
    assert sync_skills.is_junction(link)
    assert os.path.normcase(os.path.realpath(link)) == os.path.normcase(os.path.realpath(truth))


# ---------------------------------------------------------------- 问题 A：dry-run 不删 Junction

def test_dry_run_keeps_wrong_junction_and_does_not_delete_it(tmp_path):
    """回归：指向错误的 Junction 在 dry-run 下必须原样保留，且只输出 [dry-run] 报告。"""
    truth = tmp_path / "truth"
    truth.mkdir()
    wrong = tmp_path / "wrong"
    wrong.mkdir()
    entry_root = tmp_path / "proj"
    (entry_root / ".claude").mkdir(parents=True)
    link = entry_root / ".claude" / "skills"
    _make_junction(link, wrong)

    reports = sync_skills.ensure_junction_group(
        str(entry_root), "skills", str(truth), [".claude"], dry_run=True
    )

    text = _outcomes(reports)
    assert "[dry-run] 将重建" in text
    assert "❌" not in text
    # Junction 仍在，且仍然指向原来的错误目标（没有被删掉、也没有被改指）
    assert os.path.lexists(link)
    assert sync_skills.is_junction(link), "dry-run 不应删除 Junction"
    assert os.path.normcase(os.path.realpath(link)) == os.path.normcase(os.path.realpath(wrong))


def test_non_dry_run_rebuilds_wrong_junction_to_truth(tmp_path):
    """对照：非 dry-run 下确实重建，指向被纠正。"""
    truth = tmp_path / "truth"
    truth.mkdir()
    wrong = tmp_path / "wrong"
    wrong.mkdir()
    entry_root = tmp_path / "proj"
    (entry_root / ".claude").mkdir(parents=True)
    link = entry_root / ".claude" / "skills"
    _make_junction(link, wrong)

    reports = sync_skills.ensure_junction_group(
        str(entry_root), "skills", str(truth), [".claude"], dry_run=False
    )

    text = _outcomes(reports)
    assert "✅ Junction 已创建" in text or "✅" in text
    assert os.path.normcase(os.path.realpath(link)) == os.path.normcase(os.path.realpath(truth))


# ---------------------------------------------------------------- 问题 C：硬链接原子替换

def test_ensure_hardlink_creates_link_with_same_inode(tmp_path):
    """正常路径：建链接后两个路径指向同一 inode。"""
    src = tmp_path / "AGENTS.md"
    src.write_text("hello\n", encoding="utf-8")
    dst = tmp_path / "CLAUDE.md"

    msg = sync_skills.ensure_hardlink(str(src), str(dst), dry_run=False)

    assert msg.startswith("✅"), msg
    assert os.stat(src).st_ino == os.stat(dst).st_ino
    assert dst.read_text(encoding="utf-8") == "hello\n"
    assert not os.path.lexists(str(dst) + ".hardlink_tmp")


def test_ensure_hardlink_missing_source_keeps_target_content(tmp_path):
    """失败路径：源文件不存在 → 返回 ❌，原 target 文件内容原样保留。"""
    missing_src = tmp_path / "nope.md"
    dst = tmp_path / "CLAUDE.md"
    dst.write_text("original\n", encoding="utf-8")

    msg = sync_skills.ensure_hardlink(str(missing_src), str(dst), dry_run=False)

    assert msg.startswith("❌"), msg
    assert dst.read_text(encoding="utf-8") == "original\n"
    assert not os.path.lexists(str(dst) + ".hardlink_tmp")


def test_ensure_hardlink_failure_keeps_target_content(tmp_path, monkeypatch):
    """失败路径：os.link 抛错时，原 target 文件不被删除、内容保留。"""
    src = tmp_path / "AGENTS.md"
    src.write_text("hello\n", encoding="utf-8")
    dst = tmp_path / "CLAUDE.md"
    dst.write_text("original\n", encoding="utf-8")

    def boom(*args, **kwargs):
        raise OSError("模拟创建硬链接失败")

    monkeypatch.setattr(sync_skills.os, "link", boom)

    msg = sync_skills.ensure_hardlink(str(src), str(dst), dry_run=False)

    assert msg.startswith("❌"), msg
    assert dst.read_text(encoding="utf-8") == "original\n"
    assert not os.path.lexists(str(dst) + ".hardlink_tmp")


def test_ensure_hardlink_dry_run_does_not_write(tmp_path):
    """dry-run：只报告，不创建任何文件。"""
    src = tmp_path / "AGENTS.md"
    src.write_text("hello\n", encoding="utf-8")
    dst = tmp_path / "CLAUDE.md"

    msg = sync_skills.ensure_hardlink(str(src), str(dst), dry_run=True)

    assert "[dry-run] 将建立硬链接" in msg
    assert not os.path.lexists(dst)


# ---------------------------------------------------------------- 0 技能 / 真身目录缺失

def test_ensure_junction_group_skips_missing_truth_dir(tmp_path):
    """真身目录不存在时跳过挂载（中性提示），不得打 ❌ 也不得崩溃。"""
    entry_root = tmp_path / "proj"
    entry_root.mkdir()

    reports = sync_skills.ensure_junction_group(
        str(entry_root), "skills", str(tmp_path / "no-such-truth"), [".claude"], dry_run=True
    )

    text = _outcomes(reports)
    assert "⏭️" in text
    assert "❌" not in text


def test_ensure_junction_group_skips_empty_truth_dir_without_error(tmp_path):
    """边界：真身目录存在但为空（0 个 skill）时仍正常挂载，不报错。"""
    truth = tmp_path / "truth"
    truth.mkdir()
    entry_root = tmp_path / "proj"
    (entry_root / ".claude").mkdir(parents=True)

    reports = sync_skills.ensure_junction_group(
        str(entry_root), "skills", str(truth), [".claude"], dry_run=False
    )

    text = _outcomes(reports)
    assert "❌" not in text
    assert sync_skills.is_junction(entry_root / ".claude" / "skills")


def test_sync_project_handles_zero_skills(tmp_path, monkeypatch, capsys):
    """0 技能是合法状态：sync_project 不得崩溃，且索引应为空。"""
    root = tmp_path / "empty_proj"
    root.mkdir()
    (root / ".agents" / "skills").mkdir(parents=True)
    (root / "AGENTS.md").write_text("# AGENTS\n", encoding="utf-8")
    (root / ".agents" / "skills.json").write_text('{"skills": {}}', encoding="utf-8")

    rc = sync_skills.sync_project(str(root), dry_run=True, visited=set())
    out = capsys.readouterr().out

    assert rc == 0
    assert "扫描到 0 个 skill 实体" in out
    assert "❌" not in out


def test_sync_project_handles_absent_agents_dir(tmp_path, capsys):
    """失败路径：.agents/ 整个不存在时不得崩溃（全部跳过挂载）。"""
    root = tmp_path / "bare_proj"
    root.mkdir()
    (root / "AGENTS.md").write_text("# AGENTS\n", encoding="utf-8")

    rc = sync_skills.sync_project(str(root), dry_run=True, visited=set())
    out = capsys.readouterr().out

    assert rc == 0
    assert "扫描到 0 个 skill 实体" in out
    assert "❌ 真身目录不存在" not in out


def test_sync_project_missing_skills_json_is_treated_as_empty(tmp_path, capsys):
    """边界：两份 skills.json 都不存在时按空索引处理，不抛 FileNotFoundError。"""
    root = tmp_path / "nojson_proj"
    root.mkdir()
    (root / ".agents" / "skills").mkdir(parents=True)
    (root / "AGENTS.md").write_text("# AGENTS\n", encoding="utf-8")

    rc = sync_skills.sync_project(str(root), dry_run=True, visited=set())
    out = capsys.readouterr().out

    assert rc == 0
    assert "最终索引数: 0" in out


# ---------------------------------------------------------------- --check 退出码

def _build_synced_project(root: Path) -> None:
    """造一个真正完全对齐的项目：Junction 正确、硬链接已建、索引与磁盘一致。"""
    import json

    root.mkdir(exist_ok=True)
    truth_skills = root / ".agents" / "skills"
    truth_rules = root / ".agents" / "rules"
    truth_agents = root / ".agents" / "agents"
    for d in (truth_skills, truth_rules, truth_agents):
        d.mkdir(parents=True, exist_ok=True)

    # 一个真实 skill 实体，索引与磁盘 1:1
    skill = truth_skills / "demo"
    skill.mkdir(exist_ok=True)
    (skill / "SKILL.md").write_text(
        "---\nname: demo\ndescription: 演示技能\n---\n", encoding="utf-8"
    )
    (root / ".agents" / "skills.json").write_text(
        json.dumps(
            {
                "skills": {
                    "demo": {
                        "path": ".agents/skills/demo/",
                        "description": "演示技能",
                        "triggers": ["demo"],
                        "has_script": False,
                    }
                }
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    (root / "AGENTS.md").write_text("# AGENTS\n", encoding="utf-8")
    os.link(str(root / "AGENTS.md"), str(root / "CLAUDE.md"))

    for d in (".claude", ".codex"):
        (root / d).mkdir(exist_ok=True)
        os.link(str(root / ".agents" / "skills.json"), str(root / d / "skills.json"))

    # 各类入口 Junction 全部指向真身（仅通用客户端）
    entries = {
        "skills": (truth_skills, [".claude", ".codex"]),
        "rules": (truth_rules, [".claude", ".codex"]),
        "agents": (truth_agents, [".claude"]),
    }
    for subdir, (truth, clients) in entries.items():
        for client in clients:
            (root / client).mkdir(exist_ok=True)
            link = root / client / subdir
            if not os.path.lexists(link):
                _make_junction(link, truth)

    # Codex TOML 需与真身 md 一致，否则 sync_codex_agents 会报 [dry-run]
    (root / ".codex" / "agents").mkdir(parents=True, exist_ok=True)
    (truth_agents / "worker.md").write_text(
        "---\nname: worker\ndescription: 演示\n---\n正文\n", encoding="utf-8"
    )
    expected = (
        'name = "worker"\n'
        'description = "演示"\n'
        'developer_instructions = "正文"\n'
    )
    (root / ".codex" / "agents" / "worker.toml").write_text(expected, encoding="utf-8")


def test_check_exits_zero_on_fully_synced_project(tmp_path, monkeypatch):
    """通过路径：入口、索引、文档全部对齐时 --check exit 0。"""
    import io
    from contextlib import redirect_stdout, redirect_stderr

    root = tmp_path / "synced"
    _build_synced_project(root)

    monkeypatch.setattr(sync_skills, "PROJECT_ROOT", str(root))
    monkeypatch.setattr(sync_skills.sys, "argv", ["sync_skills.py", "--check"])
    out_buf = io.StringIO()
    with redirect_stdout(out_buf), redirect_stderr(out_buf):
        rc = sync_skills.main()
    output = out_buf.getvalue()

    assert rc == 0, f"完全对齐应 exit 0，实际 {rc}\n{output}"
    assert "无漂移" in output


def test_check_exits_one_when_drift_detected(tmp_path, monkeypatch):
    """失败路径：存在漂移（真身目录缺失导致索引/入口不一致）时 --check exit 1。"""
    import io
    from contextlib import redirect_stdout, redirect_stderr

    root = tmp_path / "drifted"
    root.mkdir()
    (root / ".agents" / "skills").mkdir(parents=True)
    (root / "AGENTS.md").write_text("# AGENTS\n", encoding="utf-8")
    # 索引登记了磁盘上不存在的 skill → 触发删除漂移（[dry-run] 标记）
    (root / ".agents" / "skills.json").write_text(
        '{"skills": {"ghost": {"path": ".agents/skills/ghost/"}}}', encoding="utf-8"
    )
    for d in (".claude", ".codex"):
        (root / d).mkdir()

    monkeypatch.setattr(sync_skills, "PROJECT_ROOT", str(root))
    monkeypatch.setattr(sync_skills.sys, "argv", ["sync_skills.py", "--check"])
    out_buf = io.StringIO()
    with redirect_stdout(out_buf), redirect_stderr(out_buf):
        rc = sync_skills.main()
    output = out_buf.getvalue()

    assert rc == 1, f"有漂移必须 exit 1，实际 {rc}\n{output}"
    assert "检测到漂移" in output


def test_check_is_read_only(tmp_path, monkeypatch):
    """--check 强制 dry-run：不得写入任何文件。"""
    import io
    from contextlib import redirect_stdout, redirect_stderr

    root = tmp_path / "readonly_proj"
    root.mkdir()
    (root / ".agents" / "skills").mkdir(parents=True)
    (root / "AGENTS.md").write_text("# AGENTS\n", encoding="utf-8")
    idx = root / ".agents" / "skills.json"
    original = '{"skills": {"ghost": {"path": ".agents/skills/ghost/"}}}'
    idx.write_text(original, encoding="utf-8")

    monkeypatch.setattr(sync_skills, "PROJECT_ROOT", str(root))
    monkeypatch.setattr(sync_skills.sys, "argv", ["sync_skills.py", "--check"])
    out_buf = io.StringIO()
    with redirect_stdout(out_buf), redirect_stderr(out_buf):
        sync_skills.main()

    assert idx.read_text(encoding="utf-8") == original, "--check 不得改写 skills.json"
    assert not (root / "CLAUDE.md").exists(), "--check 不得创建硬链接目标"

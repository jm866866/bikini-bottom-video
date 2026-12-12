"""asset-audit 扫描器修复点回归测试（2026-11-13 治理任务第三批 3-9）

覆盖两处历史缺陷：
  1. md_links 嵌入判定：WIKI_RE 的 `!?` 已把 `!` 吃进匹配，再去回看 m.start()-1
     永远不成立（而且偏移量是在 scrubbed 文本上算、却拿去索引原文）。
  2. md_syntax 围栏：``` 代码块里遇到 `~~~` 行应视为块内内容，不报
     FENCE_CHAR_MISMATCH，也不重置围栏状态。

注：md_links.py / md_syntax.py 都是**顶层直接跑完整扫描**的脚本，import 会触发全库扫描
并按结论 sys.exit()。因此这里不 import，改用 ast 取出围栏正则、以与脚本相同的
字面量重建 WIKI_RE，再走一遍同样的状态机。
"""
import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[2] / ".agents" / "skills" / "asset-audit" / "scripts"
MD_LINKS = SCRIPTS_DIR / "md_links.py"
MD_SYNTAX = SCRIPTS_DIR / "md_syntax.py"
CODE_PY_STATIC = SCRIPTS_DIR / "code_py_static.py"
SPLIT_OWN_VENDOR = SCRIPTS_DIR / "split_own_vendor.py"
INDEX_CONSISTENCY = SCRIPTS_DIR / "index_consistency.py"

# 资产审计为可选扩展：未安装时整组测试跳过，保证纯开源仓库 pytest 全绿。
pytestmark = pytest.mark.skipif(
    not SCRIPTS_DIR.is_dir(), reason="optional external skill asset-audit not installed"
)

# 与 md_links.py 中的 WIKI_RE 定义逐字一致
WIKI_RE = re.compile(r"!?\[\[([^\]\[]+)\]\]")

# 与 md_links.py 中的 ASSET_EXT 白名单逐字一致（wikilink 附件判定靠它）
ASSET_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".pdf", ".mp4", ".mov",
             ".wav", ".mp3", ".m4a", ".json", ".csv", ".txt", ".py", ".js", ".ts", ".canvas"}


def _extract_regex(path: Path, varname: str):
    """从脚本源码里取出 `varname = re.compile(<literal>)` 的模式串，不执行脚本。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(t, ast.Name) and t.id == varname for t in node.targets):
            continue
        call = node.value
        assert isinstance(call, ast.Call), f"{varname} 不是 re.compile(...) 调用"
        arg = call.args[0]
        assert isinstance(arg, ast.Constant), f"{varname} 的模式不是字符串字面量"
        return re.compile(arg.value)
    raise AssertionError(f"{path.name} 中找不到 {varname} 的正则定义")


# ---------------------------------------------------------------- 嵌入判定

def test_embed_detection_uses_match_text_not_offset():
    """`![[a.png]]` 判为嵌入；`[[a]]` 不是。"""
    text = "see ![[a.png]] and see [[a]]"
    embeds = [m.group(0) for m in WIKI_RE.finditer(text) if m.group(0).startswith("!")]
    assert embeds == ["![[a.png]]"]

    # 旧实现：回看 m.start()-1 是否为 '!' —— 对 ![[a.png]] 而言该位置是空格，永远判错
    old_style = [
        m for m in WIKI_RE.finditer(text)
        if text[max(0, m.start() - 1):m.start()] == "!"
    ]
    assert old_style == [], "旧判定逻辑应当无法识别任何嵌入（这就是被修复的 bug）"


def test_wiki_re_matches_script_definition():
    """测试用的 WIKI_RE 必须与 md_links.py 里的定义一致，避免规则漂移。"""
    assert _extract_regex(MD_LINKS, "WIKI_RE").pattern == WIKI_RE.pattern


def test_embed_detection_after_inline_code_offset_shift():
    """行内代码被剥离后偏移错位：新判定不受影响，旧判定更不可能命中。"""
    text = "`some_code` then ![[b.png]]"
    scrubbed = re.sub(r"`[^`]*`", "", text)
    m = WIKI_RE.search(scrubbed)
    assert m is not None
    assert m.group(0).startswith("!"), "剥离行内代码后仍应正确判定为嵌入"
    # 旧实现拿 scrubbed 的偏移去索引原文，必然错位
    assert text[max(0, m.start() - 1):m.start()] != "!"


# ---------------------------------------------------------------- 围栏状态机

def _run_fence_state_machine(lines, fence_re):
    """复刻 md_syntax 修复后的围栏状态机，返回 (issues, infence)。"""
    infence = False
    fchar = None
    flen = 0
    issues = []
    for i, ln in enumerate(lines, 1):
        m = fence_re.match(ln)
        if not m:
            continue
        info = m.group(3).strip()
        if not infence:
            infence = True
            fchar = m.group(2)[0]
            flen = len(m.group(2))
        else:
            if m.group(2)[0] != fchar:
                continue          # 修复后的行为：视为块内内容
            if len(m.group(2)) < flen:
                continue
            if info:
                issues.append(("FENCE_PSEUDO_CLOSE", i))
                continue
            infence = False
    return issues, infence


def test_md_syntax_tilde_inside_backtick_fence_is_content():
    """``` 块内的 ~~~ 行不构成 FENCE_CHAR_MISMATCH，也不重置围栏状态。"""
    fence_re = _extract_regex(MD_SYNTAX, "FENCE_RE")
    body = [
        "```python",
        "print('hi')",
        "~~~",
        "print('still inside')",
        "```",
        "",
        "# 标题",
    ]
    issues, infence = _run_fence_state_machine(body, fence_re)
    assert issues == [], f"不应产生围栏问题，实际: {issues}"
    assert infence is False, "末尾的 ``` 应当正常闭合围栏"


def test_truly_unclosed_fence_still_detected():
    """对照：真的没闭合时，状态仍应为「块内未闭合」（修复没有把检测能力削弱掉）。"""
    fence_re = _extract_regex(MD_SYNTAX, "FENCE_RE")
    body = ["```python", "print('hi')", ""]
    _, infence = _run_fence_state_machine(body, fence_re)
    assert infence is True


# ---------------------------------------------------------------- pitfalls-and-safety.md 踩坑锁定

def _extract_strip_fences_fn(path: Path):
    """从 md_links.py 源码里取出 strip_fences 函数（ast 提取，不执行整个扫描脚本）。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "strip_fences":
            mod = ast.Module(body=[node], type_ignores=[])
            ns = {"re": re, "FENCE_RE": _extract_regex(path, "FENCE_RE")}
            exec(compile(mod, str(path), "exec"), ns)
            return ns["strip_fences"]
    raise AssertionError(f"{path.name} 中找不到 strip_fences")


def _wikilinks_seen_by_scanner(text: str) -> list[str]:
    """按 md_links.py 的真实流程（去围栏 → 剥行内代码 → WIKI_RE）返回会被扫描到的 wikilink。"""
    strip_fences = _extract_strip_fences_fn(MD_LINKS)
    clean = strip_fences(text)
    seen = []
    for line in clean:
        if not line.strip():
            continue
        scrubbed = re.sub(r"`[^`]*`", "", line)
        seen.extend(m.group(1) for m in WIKI_RE.finditer(scrubbed))
    return seen


def test_md_links_ignores_wikilinks_inside_fenced_code_blocks():
    """踩坑 13：代码围栏内的 [[fake-link]] 不是链接，不得被扫描到（否则误报死链）。"""
    text = "\n".join([
        "# 文档",
        "",
        "```markdown",
        "示例：[[fake-link]] 与 ![[fake.png]]",
        "```",
        "",
        "正文里的真实链接：[[real-link]]",
    ])
    seen = _wikilinks_seen_by_scanner(text)
    assert "fake-link" not in seen, f"围栏内的占位符被误当成链接: {seen}"
    assert "fake.png" not in seen
    assert "real-link" in seen, "正文里的真实 wikilink 必须仍被扫描到"


def test_md_links_ignores_wikilinks_inside_inline_code():
    """边界：行内代码里的 [[x]] 同样不是链接。"""
    text = "行内 `[[inline-fake]]` 不是链接，但 [[real-one]] 是。\n"
    seen = _wikilinks_seen_by_scanner(text)
    assert "inline-fake" not in seen
    assert "real-one" in seen


def _wikilink_resolves_as_attachment(node: str) -> bool:
    """复刻 md_links.py 的 wikilink 分支判据：返回「是否走附件白名单判定」。

    True  = 文件名带扩展名且在 ASSET_EXT 白名单内 → 按附件查 asset_index
    False = 带小数点但不在白名单（如 …6.8行情…）→ 按笔记名解析，不得当缺失附件
    """
    if "." in os.path.basename(node):
        return os.path.splitext(node)[1].lower() in ASSET_EXT
    return False


def test_decimal_wikilink_is_not_treated_as_missing_attachment():
    """踩坑 4：文件名自带小数点的 wikilink（[[比特币6.8行情]]）不得被判为缺失附件。"""
    node = "比特币6.8行情"
    assert "." in os.path.basename(node), "夹具必须真的含小数点"
    assert not _wikilink_resolves_as_attachment(node), (
        "含小数点但扩展名不在白名单的 wikilink 必须走「笔记名」解析，"
        "否则会被误报为缺失附件"
    )


def test_real_attachment_wikilink_uses_extension_whitelist():
    """对照：真正的附件（.png/.pdf 等）仍走附件白名单判定，能力没被削弱。"""
    for node in ("chart.png", "report.pdf", "clip.mp4"):
        assert _wikilink_resolves_as_attachment(node), node
    for node in ("笔记6.8复盘", "v1.2方案"):
        assert not _wikilink_resolves_as_attachment(node), node


def _run_code_py_static_on(root: Path) -> list:
    """在迷你工作区里跑 **该工作区内的** code_py_static.py 副本，返回其产出的 issues。

    必须跑副本而非真身：真身会扫描整个真实仓库，夹具文件根本不在其扫描范围内，
    「未报出问题」的断言会变成永远成立的假通过。
    """
    out_dir = root / "audit-out"
    out_dir.mkdir(exist_ok=True)
    env = dict(os.environ)
    env["ASSET_AUDIT_OUT"] = str(out_dir)
    script = root / ".agents" / "skills" / "asset-audit" / "scripts" / "code_py_static.py"
    proc = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=env, cwd=str(root),
    )
    result_path = out_dir / "code_py_static.json"
    assert result_path.is_file(), f"code_py_static.py 未产出结果: {proc.stdout}\n{proc.stderr}"
    return json.loads(result_path.read_text(encoding="utf-8"))


@pytest.fixture()
def _isolated_static_scan(tmp_path, monkeypatch):
    """把 code_py_static.py 复制到临时迷你工作区，避免它扫描真实仓库。"""
    root = tmp_path / "mini"
    (root / ".agents" / "skills" / "asset-audit" / "scripts").mkdir(parents=True)
    for name in ("code_py_static.py", "_root.py"):
        (root / ".agents" / "skills" / "asset-audit" / "scripts" / name).write_text(
            SCRIPTS_DIR.joinpath(name).read_text(encoding="utf-8"), encoding="utf-8"
        )
    # 迷你根需要 _root.py 的两个标志物
    (root / "AGENTS.md").write_text("# AGENTS\n", encoding="utf-8")
    (root / "raw").mkdir()
    (root / "out").mkdir()
    return root


def _scan(_isolated_static_scan, src: str) -> list:
    target = _isolated_static_scan / "sample.py"
    target.write_text(src, encoding="utf-8")
    issues = _run_code_py_static_on(_isolated_static_scan)
    return [i for i in issues if i[1] == "sample.py"]


def test_probe_import_in_try_is_not_unused_import(_isolated_static_scan):
    """踩坑 9：try: import faster_whisper 属于能力探测，不得报「未使用导入」。"""
    issues = _scan(_isolated_static_scan, "\n".join([
        "try:",
        "    import faster_whisper",
        "except ImportError:",
        "    faster_whisper = None",
        "",
        "def run():",
        "    return faster_whisper",
        "",
    ]))
    assert not [i for i in issues if i[3] == "PY_UNUSED_IMPORT"], (
        f"能力探测导入被误报为未使用: {issues}"
    )


def test_plain_unused_import_is_still_reported(_isolated_static_scan):
    """对照：普通未使用导入仍必须被报出（确认豁免没有把闸门整体放宽）。"""
    issues = _scan(_isolated_static_scan, "import json\n\nprint('hi')\n")
    assert [i for i in issues if i[3] == "PY_UNUSED_IMPORT"], (
        f"普通未使用导入应被报出，实际: {issues}"
    )


def test_silent_ok_comment_is_respected(_isolated_static_scan):
    """踩坑 21：带 [silent-ok] 标记的 except 处理器视为已人工复核，不得计入。"""
    issues = _scan(_isolated_static_scan, "\n".join([
        "def probe():",
        "    try:",
        "        do_something()",
        "    except Exception:  # [silent-ok] 平台能力探测",
        "        pass",
        "",
        "probe()",
        "",
    ]))
    assert not [i for i in issues if i[3] in ("PY_SILENT_EXCEPT", "PY_BARE_EXCEPT")], (
        f"[silent-ok] 标记未生效: {issues}"
    )


def test_silent_except_without_marker_is_still_reported(_isolated_static_scan):
    """对照：没有 [silent-ok] 的 except Exception: pass 仍必须报出。"""
    issues = _scan(_isolated_static_scan, "\n".join([
        "def probe():",
        "    try:",
        "        do_something()",
        "    except Exception:",
        "        pass",
        "",
        "probe()",
        "",
    ]))
    assert [i for i in issues if i[3] == "PY_SILENT_EXCEPT"], f"应报出静默吞异常，实际: {issues}"


def test_split_own_vendor_exits_2_when_md_broken_missing(tmp_path):
    """生产者-消费者依赖：缺 md_broken.json 时必须 exit 2 并说明先跑谁。"""
    out_dir = tmp_path / "audit-out"
    out_dir.mkdir()
    env = dict(os.environ)
    env["ASSET_AUDIT_OUT"] = str(out_dir)

    proc = subprocess.run(
        [sys.executable, str(SPLIT_OWN_VENDOR)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
    )
    assert proc.returncode == 2, f"应 exit 2，实际 {proc.returncode}\n{proc.stdout}\n{proc.stderr}"
    assert "md_broken.json" in proc.stderr
    assert "md_links.py" in proc.stderr, "错误信息必须指明该先跑哪个生产者"


def test_split_own_vendor_exits_2_when_only_md_syntax_missing(tmp_path):
    """边界：只缺 md_syntax.json 时同样 exit 2，并指名 md_syntax.py。"""
    out_dir = tmp_path / "audit-out"
    out_dir.mkdir()
    (out_dir / "md_broken.json").write_text("[]", encoding="utf-8")
    env = dict(os.environ)
    env["ASSET_AUDIT_OUT"] = str(out_dir)

    proc = subprocess.run(
        [sys.executable, str(SPLIT_OWN_VENDOR)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
    )
    assert proc.returncode == 2
    assert "md_syntax.json" in proc.stderr
    assert "md_syntax.py" in proc.stderr


def test_split_own_vendor_runs_when_both_inputs_present(tmp_path):
    """通过路径：两个前置产物齐备时正常跑完（exit 0）。"""
    out_dir = tmp_path / "audit-out"
    out_dir.mkdir()
    (out_dir / "md_broken.json").write_text("[]", encoding="utf-8")
    (out_dir / "md_syntax.json").write_text("[]", encoding="utf-8")
    env = dict(os.environ)
    env["ASSET_AUDIT_OUT"] = str(out_dir)

    proc = subprocess.run(
        [sys.executable, str(SPLIT_OWN_VENDOR)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
    )
    assert proc.returncode == 0, f"齐备时应 exit 0，实际 {proc.returncode}\n{proc.stderr}"


# ---------------------------------------------------------------- 技能目录计数口径

def _run_index_consistency_on(root: Path) -> dict:
    """在迷你工作区里跑 index_consistency.py 副本，返回 (issues, SKILLS_DISK)。"""
    scripts = root / ".agents" / "skills" / "asset-audit" / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    for name in ("index_consistency.py", "_root.py"):
        (scripts / name).write_text(
            SCRIPTS_DIR.joinpath(name).read_text(encoding="utf-8"), encoding="utf-8"
        )
    out_dir = root / "audit-out"
    out_dir.mkdir(exist_ok=True)
    env = dict(os.environ)
    env["ASSET_AUDIT_OUT"] = str(out_dir)

    proc = subprocess.run(
        [sys.executable, str(scripts / "index_consistency.py")],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=env, cwd=str(root),
    )
    assert (out_dir / "index_consistency.json").is_file(), (
        f"index_consistency.py 未产出结果:\n{proc.stdout}\n{proc.stderr}"
    )
    issues = json.loads((out_dir / "index_consistency.json").read_text(encoding="utf-8"))
    skills_disk = None
    for line in proc.stdout.splitlines():
        if line.startswith("SKILLS_DISK"):
            skills_disk = int(line.split()[1])
    return {"issues": issues, "skills_disk": skills_disk, "stdout": proc.stdout}


def _mini_repo_for_index(tmp_path: Path) -> Path:
    root = tmp_path / "mini-index"
    root.mkdir()
    (root / "AGENTS.md").write_text("# AGENTS\n", encoding="utf-8")
    (root / "CLAUDE.md").write_text("# AGENTS\n", encoding="utf-8")
    (root / "raw").mkdir()
    return root


def test_dir_without_skill_md_is_not_counted_as_skill(tmp_path):
    """失败路径（QA 缺陷 4）：只放辅助脚本、没有 SKILL.md 的目录不得算作技能。

    旧实现把 .agents/skills/ 下任意子目录都计入，0 技能配置下会伪造 SKILLS_JSON_COUNT_DRIFT。
    口径必须与 scripts/sync-skills/sync_skills.py 一致（要求 SKILL.md 存在）。
    """
    root = _mini_repo_for_index(tmp_path)
    helper = root / ".agents" / "skills" / "helper-scripts"
    helper.mkdir(parents=True)
    (helper / "tool.py").write_text("print('hi')\n", encoding="utf-8")

    result = _run_index_consistency_on(root)
    assert result["skills_disk"] == 0, (
        f"无 SKILL.md 的目录被误计为技能: {result['stdout']}"
    )


def test_dir_with_skill_md_is_counted_as_skill(tmp_path):
    """对照：带 SKILL.md 的目录必须被计入（确认收紧口径没有把检测能力削弱掉）。"""
    root = _mini_repo_for_index(tmp_path)
    skill = root / ".agents" / "skills" / "real-skill"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: real-skill\n---\n", encoding="utf-8")
    helper = root / ".agents" / "skills" / "helper-scripts"
    helper.mkdir(parents=True)
    (helper / "tool.py").write_text("print('hi')\n", encoding="utf-8")

    result = _run_index_consistency_on(root)
    assert result["skills_disk"] == 1, f"应只计 1 个真实技能: {result['stdout']}"


def test_zero_skill_config_does_not_report_count_drift(tmp_path):
    """失败路径（QA 缺陷 4 的实际后果）：只剩辅助脚本目录时不得报 SKILLS_JSON_COUNT_DRIFT。"""
    root = _mini_repo_for_index(tmp_path)
    helper = root / ".agents" / "skills" / "helper-scripts"
    helper.mkdir(parents=True)
    (helper / "tool.py").write_text("print('hi')\n", encoding="utf-8")
    (root / ".agents" / "skills.json").write_text(
        json.dumps({"skills": {}}), encoding="utf-8"
    )

    result = _run_index_consistency_on(root)
    drift = [i for i in result["issues"] if i[3] == "SKILLS_JSON_COUNT_DRIFT"]
    assert drift == [], f"0 技能配置被误报漂移: {drift}"

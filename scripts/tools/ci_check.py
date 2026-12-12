#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ci_check.py — 统一只读 CI 入口：一次跑完本仓全部可执行门禁。

定位
----
本仓的门禁此前散落在多个脚本里，靠文档口述「先跑谁再跑谁」。本脚本把它们串成
**一条只读流水线**，任何一步失败都给出非零退出码，供人工或 CI 直接调用。

步骤（按依赖顺序）
------------------
1. ``pytest scripts/tests -q``                      （``--skip-pytest`` 可跳过）
2. ``scripts/lint/repo_policy_lint.py``             （``--skip-doc-hygiene`` 透传）
3. ``scripts/tools/sync_state_card.py --check``
4. ``.agents/skills/asset-audit/scripts/md_syntax.py``
5. ``.agents/skills/asset-audit/scripts/md_links.py``
6. ``.agents/skills/asset-audit/scripts/index_consistency.py``
7. ``scripts/sync-skills/sync_skills.py --check``

**只读承诺**：全部子步骤都不写工作区文件。asset-audit 扫描器把结果写到
``ASSET_AUDIT_OUT``（缺省系统临时目录），本脚本为它们单独分配一个临时目录，
不污染被审对象。

用法
----
    python scripts/tools/ci_check.py
    python scripts/tools/ci_check.py --skip-doc-hygiene
    python scripts/tools/ci_check.py --skip-pytest --json

退出码：0 = 全部通过；1 = 至少一步失败。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                   # noqa: BLE001
        pass

REPO_ROOT = Path(__file__).resolve().parents[2]
ASSET_AUDIT_SCRIPTS = REPO_ROOT / ".agents" / "skills" / "asset-audit" / "scripts"
# 资产审计是「可选审计扩展」：未安装时 md_syntax / md_links / index_consistency 三步
# 标记为 SKIP（不判失败），保证纯开源仓库开箱 CI 全绿。
AUDIT_AVAILABLE = ASSET_AUDIT_SCRIPTS.is_dir()

# asset-audit 扫描器的退出码并不可靠：md_syntax / md_links 虽然在发现问题时会 exit 1，
# 但 index_consistency.py **恒定 exit 0**，问题只写进 ASSET_AUDIT_OUT 下的 JSON。
# 只看 returncode 会让「扫描器 exit 0 但 JSON 里一堆问题」直接假绿通过，
# 因此这三个步骤除了退出码，还必须按各自脚本的真实 JSON schema 复核产物。
#
# schema（以各脚本源码为准）：
#   md_syntax.json           -> [[tier, rel, line, KIND, desc], ...]；脚本口径 BLOCKING == len(issues)
#   md_broken.json           -> [[tier, path, line, kind, detail], ...]
#   md_anchor_bad.json       -> [[tier, path, line, "ANCHOR", detail], ...]（已剔除命中锚点）
#   index_consistency.json   -> [[sev, path, line, kind, desc], ...]
# md_links 的 BLOCKING 口径额外排除 append-only 历史日志（wiki/log.md）里的旧链接，
# 这里必须复刻同一豁免，否则 ci_check 会比脚本本身更严格而误报。
APPEND_ONLY_LOGS = {"wiki/log.md"}

JSON_GATES: Dict[str, Dict[str, Any]] = {
    "md_syntax": {"files": ("md_syntax.json",), "policy": "any_issue"},
    "md_links": {"files": ("md_broken.json", "md_anchor_bad.json"), "policy": "links_blocking"},
    "index_consistency": {"files": ("index_consistency.json",), "policy": "any_issue"},
}


def _build_steps(skip_pytest: bool, skip_doc_hygiene: bool) -> List[Dict[str, Any]]:
    """组装步骤清单。每步 = {name, argv, needs_audit_out}。"""
    steps: List[Dict[str, Any]] = []

    if not skip_pytest:
        steps.append({
            "name": "pytest",
            "argv": ["-m", "pytest", "scripts/tests", "-q"],
            "needs_audit_out": False,
            "desc": "单元回归测试套件",
        })

    policy_argv = [str(REPO_ROOT / "scripts" / "lint" / "repo_policy_lint.py")]
    if skip_doc_hygiene:
        policy_argv.append("--skip-doc-hygiene")
    steps.append({
        "name": "repo_policy_lint",
        "argv": policy_argv,
        "needs_audit_out": False,
        "desc": "仓库策略静态门禁（Clean Root / 计数 / 风格 / SSOT 行号 / 跨仓 / 链接）",
    })

    steps.append({
        "name": "sync_state_card",
        "argv": [str(REPO_ROOT / "scripts" / "tools" / "sync_state_card.py"), "--check"],
        "needs_audit_out": False,
        "desc": "机器状态卡是否最新",
        "remediation": "python scripts/tools/sync_state_card.py   # 会改写 content/_hub/state.json，需单独执行后重跑 ci_check",
    })

    if AUDIT_AVAILABLE:
        for script, desc in (
            ("md_syntax.py", "Markdown 语法与排版规范"),
            ("md_links.py", "Markdown 链接与锚点有效性"),
            ("index_consistency.py", "索引/清单与磁盘 1:1 一致性"),
        ):
            steps.append({
                "name": script.removesuffix(".py"),
                "argv": [str(ASSET_AUDIT_SCRIPTS / script)],
                "needs_audit_out": True,
                "desc": desc,
            })
    else:
        steps.append({
            "name": "asset_audit",
            "skip": True,
            "desc": "可选审计扩展未安装（.agents/skills/asset-audit 缺失），跳过 md_syntax / md_links / index_consistency",
        })

    steps.append({
        "name": "sync_skills",
        "argv": [str(REPO_ROOT / "scripts" / "sync-skills" / "sync_skills.py"), "--check"],
        "needs_audit_out": False,
        "desc": "全端 Junction / 硬链接 / skills.json 漂移校验",
    })
    return steps


def _tail(text: str, limit: int = 1500) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else "…\n" + text[-limit:]


def _rel_to_root(path: str, root: Path) -> str:
    """把扫描器 JSON 里的路径（可能是绝对路径）规整成相对工作区根的 posix 形态。"""
    try:
        rel = os.path.relpath(str(path), str(root))
    except ValueError:                                  # 跨盘符等场景
        return str(path).replace("\\", "/")
    return rel.replace("\\", "/")


def _is_append_only(path: str, root: Path) -> bool:
    """复刻 md_links.py::is_append_only —— 这些历史链接按约定不修、不算阻断。"""
    return _rel_to_root(path, root) in APPEND_ONLY_LOGS


def _load_issue_json(path: Path) -> Any:
    """读扫描器产物；文件缺失或 JSON 损坏都视为门禁失败（宁可误报也不假绿）。"""
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _describe_issue(row: Any) -> str:
    """把一行 issue 压成可读摘要，兼容 list / dict 两种可能形态。"""
    if isinstance(row, (list, tuple)):
        parts = [str(x) for x in row if isinstance(x, (str, int, float))]
        return " | ".join(parts)[:300]
    if isinstance(row, dict):
        return json.dumps(row, ensure_ascii=False)[:300]
    return str(row)[:300]


def _collect_json_issues(step_name: str, audit_out: str, root: Path) -> List[str]:
    """按步骤名复核扫描器 JSON 产物，返回问题描述列表（空 = 干净）。

    产物缺失 / 无法解析一律按「有问题」处理：扫描器没跑成却判通过是最危险的假绿。
    """
    gate = JSON_GATES.get(step_name)
    if gate is None:
        return []

    problems: List[str] = []
    for filename in gate["files"]:
        target = Path(audit_out) / filename
        data = _load_issue_json(target)
        if data is None:
            problems.append(f"{filename} 缺失或无法解析为 JSON（扫描器未产出有效结果）")
            continue
        if not isinstance(data, list):
            problems.append(f"{filename} 结构异常：期望 list，实际 {type(data).__name__}")
            continue
        if not data:
            continue

        if gate["policy"] == "links_blocking":
            # md_links 的行结构：第 2 个元素是文件路径，append-only 日志里的旧链接豁免
            rows = [r for r in data if not (
                isinstance(r, (list, tuple)) and len(r) > 1 and _is_append_only(r[1], root)
            )]
        else:
            rows = list(data)

        for row in rows:
            problems.append(f"{filename}: {_describe_issue(row)}")

    return problems


def run_step(step: Dict[str, Any], audit_out: str, cwd: Path) -> Dict[str, Any]:
    """跑单个步骤，返回结构化结果。"""
    if step.get("skip"):
        return {
            "name": step["name"],
            "desc": step["desc"],
            "passed": True,
            "skipped": True,
            "exit_code": 0,
            "stdout_tail": "",
            "stderr_tail": "",
        }
    argv = [sys.executable, *step["argv"]]
    env = dict(os.environ)
    if step.get("needs_audit_out"):
        env["ASSET_AUDIT_OUT"] = audit_out

    try:
        proc = subprocess.run(
            argv, cwd=str(cwd), env=env,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
    except Exception as exc:                             # noqa: BLE001
        return {
            "name": step["name"],
            "desc": step["desc"],
            "passed": False,
            "exit_code": -1,
            "error": f"子进程启动失败: {exc!r}",
            "stdout_tail": "",
            "stderr_tail": "",
        }

    # 退出码之外的第二道判据：扫描器 JSON 产物里只要还有阻断级问题，就判失败。
    json_problems = _collect_json_issues(step["name"], audit_out, cwd)
    passed = proc.returncode == 0 and not json_problems

    result = {
        "name": step["name"],
        "desc": step["desc"],
        "passed": passed,
        "exit_code": proc.returncode,
        "remediation": step.get("remediation"),
        "stdout_tail": _tail(proc.stdout),
        "stderr_tail": _tail(proc.stderr),
    }
    if json_problems:
        result["json_problems"] = json_problems[:40]
        result["json_problem_count"] = len(json_problems)
    return result


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="统一只读 CI 入口：一次跑完全部可执行门禁")
    parser.add_argument("--json", action="store_true", help="以结构化 JSON 输出全部步骤结果")
    parser.add_argument("--skip-pytest", action="store_true", help="跳过 pytest（快速迭代时使用）")
    parser.add_argument(
        "--skip-doc-hygiene",
        action="store_true",
        help="把 --skip-doc-hygiene 透传给 repo_policy_lint.py（文档尚未整改的过渡期）",
    )
    args = parser.parse_args(argv)

    steps = _build_steps(skip_pytest=args.skip_pytest, skip_doc_hygiene=args.skip_doc_hygiene)

    with tempfile.TemporaryDirectory(prefix="ci-check-audit-") as audit_out:
        results = [run_step(s, audit_out, REPO_ROOT) for s in steps]

    all_passed = all(r["passed"] for r in results)

    if args.json:
        print(json.dumps(
            {
                "ok": all_passed,
                "root": str(REPO_ROOT),
                "skip_pytest": bool(args.skip_pytest),
                "skip_doc_hygiene": bool(args.skip_doc_hygiene),
                "steps": results,
            },
            ensure_ascii=False, indent=2,
        ))
        return 0 if all_passed else 1

    width = max(len(r["name"]) for r in results) if results else 0
    print("=" * (width + 46))
    print("🛡️  统一只读 CI 门禁（ci_check.py）")
    print("=" * (width + 46))
    for r in results:
        if r.get("skipped"):
            icon = "⏭️ SKIP"
        else:
            icon = "✅" if r["passed"] else "❌"
        print(f"{icon:<7} {r['name']:<{width}}  exit={r['exit_code']:<3} {r['desc']}")
    print("=" * (width + 46))

    failed = [r for r in results if not r["passed"]]
    if failed:
        print(f"\n🚫 {len(failed)} 个步骤失败，详情如下：\n")
        for r in failed:
            print(f"──── ❌ {r['name']} (exit={r['exit_code']}) ────")
            if r.get("error"):
                print(r["error"])
            if r.get("json_problems"):
                print(f"--- 扫描器 JSON 产物仍有阻断级问题（{r.get('json_problem_count')} 条）---")
                for p in r["json_problems"]:
                    print("  • " + p)
            if r["stdout_tail"]:
                print("--- stdout ---")
                print(r["stdout_tail"])
            if r["stderr_tail"]:
                print("--- stderr ---")
                print(r["stderr_tail"])
            if r.get("remediation"):
                print(f"--- 修复（ci_check 只读，不会自动执行）---")
                print(r["remediation"])
            print()
        print(f"🚫 CI 未通过：{len(failed)}/{len(results)} 步失败")
    else:
        print(f"✅ CI 全部通过：{len(results)}/{len(results)} 步")

    return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())

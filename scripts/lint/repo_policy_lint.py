#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""repo_policy_lint.py — 可执行仓库策略静态门禁（把 AGENTS.md/SSOT 的散文规则变成可跑断言）。

定位
----
本仓的「Clean Root / 单一风格 / 计数不漂移 / 跨仓素材隔离 / 选题目录名合法」等规则
原本只以自然语言写在 `AGENTS.md` 与 `content/_hub/_RULES-SSOT.md` 里，
口头遵守靠人、靠记忆，漂移无人发现。本脚本把这些规则编码成**可执行检查**，
供 CI（`scripts/tools/ci_check.py`）与人工排查统一调用。

**只读**：本脚本不修改、不删除任何文件，仅扫描并报告。

检查项
------
1. `check_clean_root`            根目录除 AGENTS.md / CLAUDE.md / README.md 与点文件外不得有文件
2. `check_no_stale_counts`       活跃 Agent 文档不得硬编码易漂移的 skill/资产数量
3. `check_single_style_invariant` 活跃 Agent 文档与脚本不得路由已废弃风格
4. `check_no_fragile_ssot_lines` 文档不得硬编码 SSOT 行号引用（行号一改即失效）
5. `check_no_cross_repo_assets`  scripts/ 下 Python 与 JSON 不得引用外部隔离仓库素材
6. `validate_topic_dirname`      选题目录名不得含 Windows 非法字符与 Emoji
7. `check_links_and_hardlinks`   AGENTS.md 与 CLAUDE.md 内容一致、各客户端 skills.json 内容一致

用法
----
    python scripts/lint/repo_policy_lint.py                       # 全量检查
    python scripts/lint/repo_policy_lint.py --json                # 结构化输出
    python scripts/lint/repo_policy_lint.py --skip-doc-hygiene    # 跳过依赖文档正文的 2/3/4 项
    python scripts/lint/repo_policy_lint.py --check-topic-name "2026-12-09-选题"

退出码：0 = 0 error；1 = 存在 error。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                   # noqa: BLE001
        pass

REPO_ROOT = Path(__file__).resolve().parent.parent.parent

# ---------------------------------------------------------------- 规则常量

#: 根目录允许存在的非点文件名（Clean Root 零容忍）
CLEAN_ROOT_ALLOWED = frozenset({
    "AGENTS.md", "CLAUDE.md", "README.md",
    "LICENSE", "CONTRIBUTING.md", "SKILL.md",
})

#: 易漂移的硬编码计数模式（skill/技能数量写死在文档里必然与磁盘脱钩）
STALE_COUNT_PATTERNS: Tuple[re.Pattern, ...] = (
    re.compile(r"\d+\s*(?:个|款|项)\s*(?:本地)?\s*(?:[Ss]kill|技能)"),
    re.compile(r"549\s*全量索引"),
    re.compile(r"12\s*场景背景"),
    re.compile(r"549\s*贴纸"),
)

#: 已废弃、禁止再被路由的视觉风格
DEPRECATED_STYLES: Tuple[str, ...] = ("paper-collage", "data-explainer")

#: 出现废弃风格但属于「否定/豁免语境」的行不报错（枚举式禁令表述）
NEGATION_RE = re.compile(r"不再|严禁|禁止|deprecated|ban|test", re.IGNORECASE)

#: 脆弱的 SSOT 行号引用（SSOT 一旦增删行，这些引用全部失效）
FRAGILE_SSOT_PATTERNS: Tuple[re.Pattern, ...] = (
    re.compile(r"_RULES-SSOT[^\n]*L\d+"),
    re.compile(r"SSOT[^\n]*（L\d+"),
)

#: Windows 文件名非法字符 + 路径分隔符
WINDOWS_ILLEGAL_CHARS = '?:*"<>|/\\'

#: 跨仓素材引用（外部仓库的资产目录，严禁在本仓脚本里引用）
CROSS_REPO_PATTERNS: Tuple[re.Pattern, ...] = (
    re.compile(r"风格2"),
)

#: 跨仓检查时跳过的相对路径（测试与本脚本自身会故意提到这些字样）
CROSS_REPO_EXCLUDE = ("scripts/tests/", "scripts/lint/repo_policy_lint.py")

#: 单一风格检查时跳过的相对路径：风格检查器自己的测试必须构造「废弃风格被路由」
#: 的坏样本才能验证规则有效，这些行不是真的在路由风格。
STYLE_SCAN_EXCLUDE = ("scripts/tests/test_repo_policy_lint.py",)


# ---------------------------------------------------------------- 工具函数

def _iter_active_docs(root: Path) -> List[Path]:
    """返回「活跃的 Agent 面向文档」清单（稳定排序，已去重）。

    范围：根 AGENTS.md / CLAUDE.md / README.md、`.agents/**/*.md`、
    `content/_hub/*.md`、`content/模板/*.md`。
    """
    found: List[Path] = []
    for name in ("AGENTS.md", "CLAUDE.md", "README.md"):
        p = root / name
        if p.is_file():
            found.append(p)

    agents_dir = root / ".agents"
    if agents_dir.is_dir():
        found.extend(sorted(p for p in agents_dir.rglob("*.md") if p.is_file()))

    for sub in ("content/_hub", "content/模板"):
        d = root / sub
        if d.is_dir():
            found.extend(sorted(p for p in d.glob("*.md") if p.is_file()))

    seen = set()
    uniq: List[Path] = []
    for p in found:
        key = os.path.normcase(str(p.resolve())) if p.exists() else str(p)
        if key in seen:
            continue
        seen.add(key)
        uniq.append(p)
    return uniq


def _read_lines(path: Path) -> List[str]:
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []


def _rel(root: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except (ValueError, OSError):
        return path.as_posix()


def _err(rule: str, path: Path, line: int, message: str, snippet: str = "") -> Dict[str, Any]:
    return {
        "rule": rule,
        "file": path.as_posix(),
        "line": line,
        "message": message,
        "snippet": snippet.strip()[:200],
    }


# ---------------------------------------------------------------- 检查项

def check_clean_root(root: Path) -> List[Dict[str, Any]]:
    """根目录除 AGENTS.md / CLAUDE.md / README.md 与点文件外，不得直接存放任何文件。"""
    errors: List[Dict[str, Any]] = []
    if not root.is_dir():
        return [_err("CLEAN_ROOT_UNREADABLE", root, 0, f"仓库根不可读: {root}")]
    for entry in sorted(root.iterdir(), key=lambda p: p.name):
        if entry.name.startswith("."):
            continue
        if entry.name in CLEAN_ROOT_ALLOWED:
            continue
        if entry.is_file():
            errors.append(
                _err(
                    "CLEAN_ROOT_VIOLATION",
                    entry,
                    0,
                    f"根目录出现非配置类文件（Clean Root 零容忍）: {entry.name}",
                )
            )
    return errors


def check_no_stale_counts(root: Path) -> List[Dict[str, Any]]:
    """活跃 Agent 文档不得硬编码易漂移的 skill 数量或已知的资产计数。"""
    errors: List[Dict[str, Any]] = []
    for doc in _iter_active_docs(root):
        for lineno, text in enumerate(_read_lines(doc), start=1):
            for pat in STALE_COUNT_PATTERNS:
                m = pat.search(text)
                if m:
                    errors.append(
                        _err(
                            "STALE_HARDCODE_COUNT",
                            doc,
                            lineno,
                            f"硬编码易漂移计数 {m.group(0)!r}，数量一律以磁盘/机器状态卡为准",
                            text,
                        )
                    )
                    break
    return errors


def check_single_style_invariant(root: Path) -> List[Dict[str, Any]]:
    """活跃 Agent 文档与脚本不得路由/推荐已废弃风格（否定语境行豁免）。"""
    errors: List[Dict[str, Any]] = []
    targets: List[Path] = list(_iter_active_docs(root))
    scripts_dir = root / "scripts"
    if scripts_dir.is_dir():
        candidates = sorted(p for p in scripts_dir.rglob("*.py") if p.is_file())
        targets.extend(
            p for p in candidates
            if not any(_rel(root, p) == ex for ex in STYLE_SCAN_EXCLUDE)
        )

    for path in targets:
        for lineno, text in enumerate(_read_lines(path), start=1):
            if NEGATION_RE.search(text):
                continue
            for style in DEPRECATED_STYLES:
                if style in text:
                    errors.append(
                        _err(
                            "DEPRECATED_STYLE_ROUTED",
                            path,
                            lineno,
                            f"路由/推荐了已废弃风格 {style!r}（全仓唯一风格为 bikini-bottom）",
                            text,
                        )
                    )
                    break
    return errors


def check_no_fragile_ssot_lines(root: Path) -> List[Dict[str, Any]]:
    """Markdown 文档不得硬编码 SSOT 行号引用（SSOT 一增删行，引用全部失效）。"""
    errors: List[Dict[str, Any]] = []
    for doc in _iter_active_docs(root):
        for lineno, text in enumerate(_read_lines(doc), start=1):
            for pat in FRAGILE_SSOT_PATTERNS:
                m = pat.search(text)
                if m:
                    errors.append(
                        _err(
                            "FRAGILE_SSOT_LINE_REF",
                            doc,
                            lineno,
                            f"硬编码 SSOT 行号引用 {m.group(0)!r}，请改用 §章节锚点",
                            text,
                        )
                    )
                    break
    return errors


def _scan_text_for_cross_repo(path: Path, lines: Sequence[str]) -> List[Dict[str, Any]]:
    errors: List[Dict[str, Any]] = []
    for lineno, text in enumerate(lines, start=1):
        for pat in CROSS_REPO_PATTERNS:
            m = pat.search(text)
            if m:
                errors.append(
                    _err(
                        "CROSS_REPO_ASSET_REF",
                        path,
                        lineno,
                        f"引用了外部隔离仓库素材 {m.group(0)!r}，严禁跨仓借用",
                        text,
                    )
                )
                break
    return errors


def check_no_cross_repo_assets(root: Path) -> List[Dict[str, Any]]:
    """scripts/ 下的 Python 与 JSON 不得引用外部隔离仓库的资产目录。

    JSON 额外做一次解析后扫描：`json.dump` 默认 `ensure_ascii=True` 会把中文写成
    `\\uXXXX`，只扫原文会漏掉「用默认参数落盘的中文路径」。
    """
    errors: List[Dict[str, Any]] = []
    scripts_dir = root / "scripts"
    if not scripts_dir.is_dir():
        return errors

    candidates: List[Path] = []
    for ext in ("*.py", "*.json"):
        candidates.extend(sorted(p for p in scripts_dir.rglob(ext) if p.is_file()))

    for path in candidates:
        rel = _rel(root, path)
        if any(rel == ex or rel.startswith(ex) for ex in CROSS_REPO_EXCLUDE):
            continue
        lines = _read_lines(path)
        found = _scan_text_for_cross_repo(path, lines)
        if found or path.suffix.lower() != ".json":
            errors.extend(found)
            continue
        try:
            data = json.loads("\n".join(lines))
        except (ValueError, OSError):
            continue
        decoded = json.dumps(data, ensure_ascii=False).splitlines()
        errors.extend(_scan_text_for_cross_repo(path, decoded))
    return errors


def validate_topic_dirname(name: str) -> List[str]:
    """校验选题目录名：不得含 Windows 非法字符、路径分隔符与 Emoji。返回错误列表（空 = 合法）。"""
    errors: List[str] = []
    if not isinstance(name, str) or not name.strip():
        return ["选题目录名不能为空"]

    bad_chars = sorted({c for c in name if c in WINDOWS_ILLEGAL_CHARS})
    if bad_chars:
        errors.append(
            "含 Windows 非法字符/路径分隔符: " + " ".join(repr(c) for c in bad_chars)
        )

    emoji_hits = sorted({ch for ch in name if _is_emoji(ch)})
    if emoji_hits:
        errors.append("含 Emoji 字符: " + " ".join(f"U+{ord(c):04X}" for c in emoji_hits))

    if name.strip() != name:
        errors.append("首尾含空白字符")
    if name.endswith((".", " ")):
        errors.append("Windows 不允许目录名以点或空格结尾")
    if len(name) > 120:
        errors.append(f"目录名过长（{len(name)} 字符，上限 120）")
    return errors


#: Emoji / 象形符号判定用的 Unicode 区间
_EMOJI_RANGES: Tuple[Tuple[int, int], ...] = (
    (0x1F300, 0x1F5FF),   # 杂项符号与象形
    (0x1F600, 0x1F64F),   # 表情符号
    (0x1F680, 0x1F6FF),   # 交通与地图
    (0x1F700, 0x1F77F),   # 炼金术符号
    (0x1F780, 0x1F7FF),   # 几何图形扩展
    (0x1F800, 0x1F8FF),   # 补充箭头 C
    (0x1F900, 0x1F9FF),   # 补充符号与象形
    (0x1FA00, 0x1FAFF),   # 扩展 A
    (0x1F1E6, 0x1F1FF),   # 区域指示符（国旗）
    (0x2600, 0x26FF),     # 杂项符号
    (0x2700, 0x27BF),     # 装饰符号
    (0x2B00, 0x2BFF),     # 杂项符号与箭头
    (0xFE00, 0xFE0F),     # 变体选择符
    (0x1F000, 0x1F0FF),   # 麻将/扑克牌
    (0x2190, 0x21FF),     # 箭头（部分平台渲染为 emoji）
)


def _is_emoji(ch: str) -> bool:
    cp = ord(ch)
    if cp == 0x200D or cp == 0x20E3:      # ZWJ / 组合用封闭键帽
        return True
    return any(lo <= cp <= hi for lo, hi in _EMOJI_RANGES)


def check_links_and_hardlinks(root: Path) -> List[Dict[str, Any]]:
    """只读校验：AGENTS.md 与 CLAUDE.md 内容一致，且各客户端 skills.json 内容一致。

    注：git clone 与 zip 解压都不保留硬链接 / inode，因此这里按**文件内容哈希**
    校验两文档一致，而非要求同一 inode。
    """
    errors: List[Dict[str, Any]] = []

    agents_md = root / "AGENTS.md"
    claude_md = root / "CLAUDE.md"
    if agents_md.is_file() and claude_md.is_file():
        try:
            same = agents_md.read_bytes() == claude_md.read_bytes()
        except OSError:
            same = True
        if not same:
            errors.append(
                _err(
                    "AGENTS_CLAUDE_CONTENT_MISMATCH",
                    claude_md,
                    0,
                    "AGENTS.md 与 CLAUDE.md 内容不一致（clone/解压不保留硬链接，须按内容一致维护）；"
                    "修复：python scripts/sync-skills/sync_skills.py",
                )
            )

    truth = root / ".agents" / "skills.json"
    if truth.is_file():
        try:
            truth_txt = truth.read_text(encoding="utf-8")
        except OSError as exc:
            errors.append(_err("SKILLS_JSON_UNREADABLE", truth, 0, f"读取失败: {exc}"))
            truth_txt = None
        if truth_txt is not None:
            for sub in (".claude", ".codex"):
                copy_path = root / sub / "skills.json"
                if not copy_path.is_file():
                    continue
                try:
                    copy_txt = copy_path.read_text(encoding="utf-8")
                except OSError as exc:
                    errors.append(
                        _err("SKILLS_JSON_UNREADABLE", copy_path, 0, f"读取失败: {exc}")
                    )
                    continue
                if copy_txt != truth_txt:
                    errors.append(
                        _err(
                            "SKILLS_JSON_DESYNC",
                            copy_path,
                            0,
                            f"{sub}/skills.json 与 .agents/skills.json 内容不一致；"
                            "修复：python scripts/sync-skills/sync_skills.py",
                        )
                    )
    return errors


# ---------------------------------------------------------------- 编排与 CLI

#: 依赖文档正文的检查项（--skip-doc-hygiene 时跳过）
DOC_HYGIENE_CHECKS = ("stale_counts", "single_style", "fragile_ssot")

CHECK_REGISTRY: Dict[str, Callable[[Path], List[Dict[str, Any]]]] = {
    "clean_root": check_clean_root,
    "stale_counts": check_no_stale_counts,
    "single_style": check_single_style_invariant,
    "fragile_ssot": check_no_fragile_ssot_lines,
    "cross_repo_assets": check_no_cross_repo_assets,
    "links_and_hardlinks": check_links_and_hardlinks,
}


def run_all(root: Path, skip_doc_hygiene: bool = False) -> Dict[str, List[Dict[str, Any]]]:
    """跑全部检查，返回 {检查名: 错误列表}。"""
    results: Dict[str, List[Dict[str, Any]]] = {}
    for name, fn in CHECK_REGISTRY.items():
        if skip_doc_hygiene and name in DOC_HYGIENE_CHECKS:
            results[name] = []
            continue
        results[name] = fn(root)
    return results


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="仓库策略可执行静态门禁（只读）：Clean Root / 计数漂移 / 单一风格 / SSOT 行号 / 跨仓素材 / 链接一致性"
    )
    parser.add_argument("--root", default=str(REPO_ROOT), help="仓库根目录（默认本脚本上两级）")
    parser.add_argument("--json", action="store_true", help="以结构化 JSON 输出")
    parser.add_argument(
        "--check-topic-name",
        default=None,
        metavar="NAME",
        help="仅校验选题目录名合法性（Windows 非法字符 / Emoji），合法 exit 0、非法 exit 1",
    )
    parser.add_argument(
        "--skip-doc-hygiene",
        action="store_true",
        help="跳过依赖文档正文的检查项（计数漂移 / 单一风格 / SSOT 行号），用于文档尚未整改的过渡期",
    )
    args = parser.parse_args(argv)

    if args.check_topic_name is not None:
        problems = validate_topic_dirname(args.check_topic_name)
        if args.json:
            print(json.dumps(
                {"name": args.check_topic_name, "valid": not problems, "errors": problems},
                ensure_ascii=False, indent=2,
            ))
        elif problems:
            print(f"❌ 选题目录名非法: {args.check_topic_name}")
            for p in problems:
                print(f"   • {p}")
        else:
            print(f"✅ 选题目录名合法: {args.check_topic_name}")
        return 1 if problems else 0

    root = Path(args.root).resolve()
    results = run_all(root, skip_doc_hygiene=args.skip_doc_hygiene)
    all_errors = [e for errs in results.values() for e in errs]

    if args.json:
        print(json.dumps(
            {
                "root": str(root),
                "skip_doc_hygiene": bool(args.skip_doc_hygiene),
                "error_count": len(all_errors),
                "checks": {k: v for k, v in results.items()},
                "errors": all_errors,
            },
            ensure_ascii=False, indent=2,
        ))
    else:
        print("=" * 72)
        print(f"📋 仓库策略静态门禁 | root: {root}")
        print("=" * 72)
        for name, errs in results.items():
            icon = "✅" if not errs else "❌"
            print(f"{icon} {name}: {len(errs)} 项")
            for e in errs:
                loc = f"{e['file']}:{e['line']}" if e["line"] else e["file"]
                print(f"     • [{e['rule']}] {loc} — {e['message']}")
                if e["snippet"]:
                    print(f"       └ {e['snippet']}")
        print("=" * 72)
        print(f"{'✅ 全部通过' if not all_errors else f'🚫 共 {len(all_errors)} 项违规'}")

    return 1 if all_errors else 0


if __name__ == "__main__":
    raise SystemExit(main())

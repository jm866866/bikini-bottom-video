#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""episode_preflight.py — 单集交付前离线总预检（纯本地、零网络、raw/ 严格只读）。

定位
----
一条选题从 ``raw/<YYYY-MM-DD-选题>/文案.txt`` 走到成片，中间要过的门禁散落在
多个脚本里（选题目录名、文案门禁、时间轴对齐、storyboard 防偷懒、免责声明、
相对路径、内置 BGM 音量）。过去靠人记顺序，漏跑一步就是一次返工或一次 404。
本脚本把它们串成**一条离线命令**，一次跑完并给出结构化报告。

用法
----
    python scripts/tools/episode_preflight.py --raw-dir <path> --output-dir <path> [--json]

退出码：0 = 全部通过；1 = 至少一项阻断。

只读承诺
--------
对 ``--raw-dir`` **只读**：文案门禁一律以 ``--no-auto-heal`` 方式调用，
自愈引擎被禁用，因此不会回写 ``文案.txt``；本脚本自身也不向 raw/ 写任何字节。
产物（报告 JSON）只落在 ``--output-dir``。
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                   # noqa: BLE001
        pass

TOOLS_DIR = Path(__file__).resolve().parent
LINT_DIR = TOOLS_DIR.parent / "lint"
REPO_ROOT = TOOLS_DIR.parent.parent

for _p in (str(TOOLS_DIR), str(LINT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import repo_policy_lint                              # noqa: E402
import gatekeeper                                    # noqa: E402
import compile_sticker_scenes as sticker_compiler    # noqa: E402

#: 免责声明全文（与 build_hf_chassis.DEFAULT_DISCLAIMER 同源）
REQUIRED_DISCLAIMER = "内容仅作科普，不构成任何投资建议"
#: 免责声明里禁止出现的词（国内防限流铁律，与 build_hf_chassis.DISCLAIMER_FORBIDDEN_RE 同源）
FORBIDDEN_WEB3_RE = re.compile(r"web3|区块链|链上", re.IGNORECASE)
#: 判定「这一段文字是免责声明」的锚词（不依赖元素 id / class）
DISCLAIMER_MARKER_RE = re.compile(r"投资建议|不构成")
#: 内置 BGM 文件名（仓库 WAV 已做响度标准化，不允许二次衰减）
BUILTIN_BGM_NAMES = ("bgm_hook_suspense.wav", "bgm_main_bikini.wav")
#: 内置 BGM 的 data-volume 下限
MIN_BUILTIN_BGM_VOLUME = 0.5
#: 需检查免责/相对路径的工程文件（相对 --output-dir）
PROJECT_HTML_FILES = ("project/index.html", "project/compositions/captions.html")
#: 「绝对路径引用」形态：src="/assets/…"、href='/assets/…'、url(/assets/…)
ABSOLUTE_ASSET_REF_RE = re.compile(
    r"""(?:src|href)\s*=\s*["']/(?!/)[^"']*"""
    r"""|url\(\s*["']?/(?!/)[^)]*\)""",
    re.IGNORECASE,
)
#: HTML 标签（用于把文案还原成纯文本，避免内联标签把免责声明切成两段）
HTML_TAG_RE = re.compile(r"<[^>]*>")


def _visible_text(html_text: str) -> str:
    """把 HTML 还原成纯文本（去标签、去注释、折叠空白）。

    免责声明可能被内联标签切开（如 `内容仅作<span>科普</span>…`），
    直接对原文做子串匹配会漏判。这里按浏览器的 textContent 语义
    把标签替换为空串（而非空格），保证跨标签的同一句话能重新拼合。
    """
    no_comments = re.sub(r"<!--.*?-->", "", html_text, flags=re.DOTALL)
    return re.sub(r"\s+", " ", HTML_TAG_RE.sub("", no_comments)).strip()


def _disclaimer_segments(html_text: str) -> List[str]:
    """返回所有「免责声明段」文本节点（命中 投资建议/不构成 锚词）。"""
    return [
        seg.strip()
        for seg in re.findall(r">([^<>]*)<", html_text)
        if DISCLAIMER_MARKER_RE.search(seg)
    ]


def _finding(rule: str, message: str) -> Dict[str, str]:
    return {"rule": rule, "message": message}


def snapshot_sha256(directory: Path) -> Dict[str, str]:
    """对目录内每个文件做 SHA-256 快照（用于证明 raw/ 未被改动）。"""
    out: Dict[str, str] = {}
    if not directory.is_dir():
        return out
    for p in sorted(directory.rglob("*")):
        if not p.is_file():
            continue
        try:
            h = hashlib.sha256()
            with open(p, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            out[p.relative_to(directory).as_posix()] = h.hexdigest()
        except OSError as exc:                         # noqa: BLE001
            out[p.relative_to(directory).as_posix()] = f"<unreadable: {exc}>"
    return out


def read_script_lines(script_path: Path) -> List[str]:
    """读取文案的口播层行（去空行与 # 注释），与 gatekeeper.audit_script 口径一致。"""
    raw = script_path.read_text(encoding="utf-8-sig")
    return [ln.strip() for ln in raw.split("\n") if ln.strip() and not ln.strip().startswith("#")]


def _load_timeline_rows(timeline_path: Path) -> Any:
    return json.loads(timeline_path.read_text(encoding="utf-8-sig"))


def _timeline_scenes(data: Any) -> List[Any]:
    if isinstance(data, dict):
        scenes = data.get("scenes")
        return scenes if isinstance(scenes, list) else []
    return data if isinstance(data, list) else []


def synthesize_manifest_from_timeline(rows: Sequence[Any]) -> Dict[str, Any]:
    """没有 chassis-manifest.json 时，用 timeline.json 合成最小 manifest。

    只提供 ``validate_storyboard_quality`` 真正需要的 ``scenes[].id`` 与
    ``scenes[].lines[].{index, narration}``，不猜测场景划分：
    整条时间轴作为一个 scene，行号 1:1 映射，保证语义校验（coin_rain 语境等）
    依然能拿到真实台词。
    """
    lines = []
    for pos, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            continue
        try:
            idx = int(row.get("index", pos))
        except (TypeError, ValueError):
            idx = pos
        lines.append({
            "index": idx,
            # 与 build_hf_chassis.load_timeline 同口径：timeline 行可能只有 text 没有 narration
            "narration": str(row.get("narration") or row.get("text") or "").strip(),
        })
    return {
        "orientation": "landscape",
        "width": 1920,
        "height": 1080,
        "scenes": [{"id": "scene-01-all", "fromLine": 1, "toLine": len(lines), "lines": lines}],
    }


def check_topic_dirname(raw_dir: Path) -> List[Dict[str, str]]:
    return [
        _finding("TOPIC_DIRNAME_INVALID", f"选题目录名非法: {p}")
        for p in repo_policy_lint.validate_topic_dirname(raw_dir.name)
    ]


def check_script_gate(script_path: Path) -> List[Dict[str, str]]:
    """跑文案门禁（禁用自愈 → 绝不回写 raw/）。

    门禁自身的报告被静默吞掉：预检只输出自己的结构化结论，
    避免两层报告互相刷屏。
    """
    if not script_path.is_file():
        return [_finding("SCRIPT_MISSING", f"文案文件不存在: {script_path}")]
    gk = gatekeeper.QualityGatekeeper(
        stage="script", target_file=str(script_path), auto_heal=False,
    )
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        gk.run(output_json=False)
    return [_finding(e.get("rule", "SCRIPT_GATE_ERROR"), e.get("message", ""))
            for e in gk.errors]


def check_timeline(script_path: Path, timeline_path: Path) -> List[Dict[str, str]]:
    """timeline.json 与 文案.txt 的 1:1 行对齐 + 真实语音时间轴来源。"""
    findings: List[Dict[str, str]] = []
    if not timeline_path.is_file():
        return [_finding("TIMELINE_MISSING", f"timeline.json 不存在: {timeline_path}")]
    if not script_path.is_file():
        # 文案缺失已由 script_gate 报出；这里直接放行，避免重复报错并抛异常
        return []

    script_lines = read_script_lines(script_path)
    try:
        data = _load_timeline_rows(timeline_path)
    except (OSError, ValueError) as exc:
        return [_finding("TIMELINE_UNREADABLE", f"timeline.json 解析失败: {exc}")]

    rows = _timeline_scenes(data)
    if not rows:
        return [_finding("TIMELINE_EMPTY", "timeline.json 不含任何 scene/行")]

    if len(rows) != len(script_lines):
        findings.append(_finding(
            "TIMELINE_LINE_COUNT_MISMATCH",
            f"timeline.json 有 {len(rows)} 行，文案.txt 有 {len(script_lines)} 行口播，两者必须 1:1",
        ))

    for pos, row in enumerate(rows):
        if not isinstance(row, dict):
            findings.append(_finding("TIMELINE_ROW_INVALID", f"timeline 第 {pos + 1} 行不是对象"))
            continue
        if pos >= len(script_lines):
            break
        # 与 build_hf_chassis.load_timeline 同口径：timeline 行可能只有 text 没有 narration
        got = str(row.get("narration") or row.get("text") or "").strip()
        want = script_lines[pos]
        if got != want:
            findings.append(_finding(
                "TIMELINE_NARRATION_MISMATCH",
                f"第 {pos + 1} 行台词不一致: timeline={got[:40]!r} 文案={want[:40]!r}",
            ))

    findings.extend(
        _finding(f.get("rule", "TIMELINE_TIMING_SOURCE"), f.get("message", ""))
        for f in gatekeeper.validate_timeline_timing_source(timeline_path)
    )
    return findings


def check_storyboard(
    storyboard_path: Path, timeline_path: Path, manifest_path: Optional[Path],
) -> List[Dict[str, str]]:
    """storyboard.json 静态防偷懒/防跑题门禁。"""
    if not storyboard_path.is_file():
        return [_finding("STORYBOARD_MISSING", f"storyboard.json 不存在: {storyboard_path}")]
    try:
        sb = json.loads(storyboard_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        return [_finding("STORYBOARD_UNREADABLE", f"storyboard.json 解析失败: {exc}")]

    manifest: Optional[Dict[str, Any]] = None
    if manifest_path is not None and manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            return [_finding("MANIFEST_UNREADABLE", f"chassis-manifest.json 解析失败: {exc}")]
    else:
        try:
            rows = _timeline_scenes(_load_timeline_rows(timeline_path))
        except (OSError, ValueError) as exc:
            return [_finding("MANIFEST_UNAVAILABLE", f"无 manifest 且 timeline.json 不可读: {exc}")]
        manifest = synthesize_manifest_from_timeline(rows)

    audit = sticker_compiler.validate_storyboard_quality(sb, manifest)
    return [_finding("STORYBOARD_QUALITY", e) for e in audit.get("errors", [])]


def check_project_html(output_dir: Path) -> List[Dict[str, str]]:
    """工程 HTML 的免责声明 / 灰区词 / 相对路径 / 内置 BGM 音量。

    免责与路径检查按「整份工程」判定（免责声明由 build_hf_chassis 写在
    captions.html 合成层，index.html 只是容器），逐文件判定会误报。
    灰区词只作用于**免责声明段**：口播字幕里出现「区块链」是正常科普内容，
    但免责声明里绝不能出现。
    """
    findings: List[Dict[str, str]] = []
    texts: Dict[str, str] = {}

    for rel in PROJECT_HTML_FILES:
        path = output_dir / rel
        if not path.is_file():
            findings.append(_finding("PROJECT_HTML_MISSING", f"工程文件不存在: {rel}"))
            continue
        try:
            texts[rel] = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            findings.append(_finding("PROJECT_HTML_UNREADABLE", f"{rel} 读取失败: {exc}"))

    if not texts:
        return findings

    combined = "\n".join(texts.values())

    # 1) 免责声明：全文纯文本扫描，不依赖具体元素 id / class
    if REQUIRED_DISCLAIMER not in _visible_text(combined):
        findings.append(_finding(
            "DISCLAIMER_MISSING",
            f"工程 HTML 未找到免责声明「{REQUIRED_DISCLAIMER}」",
        ))

    # 2) 免责声明段内禁止 Web3 / 区块链 / 链上
    for seg in _disclaimer_segments(combined):
        m = FORBIDDEN_WEB3_RE.search(seg)
        if m:
            findings.append(_finding(
                "DISCLAIMER_FORBIDDEN_WORD",
                f"免责声明出现灰区词 {m.group(0)!r}（国内防限流铁律）: {seg[:60]!r}",
            ))

    # 3) 资源必须走相对路径（HyperFrames 渲染时 /assets/… 会 404）
    for rel, text in texts.items():
        bad = ABSOLUTE_ASSET_REF_RE.search(text)
        if bad:
            findings.append(_finding(
                "ABSOLUTE_ASSET_PATH",
                f"{rel} 使用了根绝对路径引用 {bad.group(0)[:60]!r}，必须改成相对 assets/…",
            ))

    # 4) 内置 BGM 的 data-volume 不得低于下限（仓库 WAV 已做响度标准化）
    index_text = texts.get("project/index.html", "")
    for name in BUILTIN_BGM_NAMES:
        for tag in re.findall(r"<audio\b[^>]*>", index_text, re.IGNORECASE):
            if name not in tag:
                continue
            vm = re.search(r"""data-volume\s*=\s*["']([^"']+)["']""", tag, re.IGNORECASE)
            if not vm:
                findings.append(_finding(
                    "BGM_VOLUME_MISSING",
                    f"{name} 的 <audio> 标签缺少 data-volume",
                ))
                continue
            try:
                vol = float(vm.group(1))
            except ValueError:
                findings.append(_finding(
                    "BGM_VOLUME_INVALID",
                    f"{name} 的 data-volume 不是数字: {vm.group(1)!r}",
                ))
                continue
            if vol < MIN_BUILTIN_BGM_VOLUME:
                findings.append(_finding(
                    "BGM_VOLUME_TOO_LOW",
                    f"{name} 的 data-volume={vol} < {MIN_BUILTIN_BGM_VOLUME}"
                    "（仓库 BGM 已做响度标准化，再乘系数属于二次衰减）",
                ))
    return findings


def run_preflight(raw_dir: Path, output_dir: Path) -> Dict[str, Any]:
    """跑完整预检，返回结构化报告（不含任何写操作）。"""
    raw_dir = Path(raw_dir)
    output_dir = Path(output_dir)

    script_path = raw_dir / "文案.txt"
    timeline_path = output_dir / "timeline.json"
    storyboard_path = output_dir / "storyboard.json"
    manifest_path = output_dir / "project" / "chassis-manifest.json"

    checks: Dict[str, List[Dict[str, str]]] = {
        "topic_dirname": check_topic_dirname(raw_dir),
        "script_gate": check_script_gate(script_path),
        "timeline": check_timeline(script_path, timeline_path),
        "storyboard": check_storyboard(
            storyboard_path, timeline_path,
            manifest_path if manifest_path.is_file() else None,
        ),
        "project_html": check_project_html(output_dir),
    }

    findings = [f for errs in checks.values() for f in errs]
    return {
        "ok": not findings,
        "raw_dir": str(raw_dir),
        "output_dir": str(output_dir),
        "checks": {k: {"passed": not v, "findings": v} for k, v in checks.items()},
        "finding_count": len(findings),
        "findings": findings,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="单集交付前离线总预检（只读 raw/，一次跑完 5 组门禁）"
    )
    parser.add_argument("--raw-dir", required=True, help="raw/<YYYY-MM-DD-选题>/ 目录（严格只读）")
    parser.add_argument("--output-dir", required=True, help="output/<选题>/ 目录（含 timeline.json / storyboard.json / project/）")
    parser.add_argument("--json", action="store_true", help="以结构化 JSON 输出")
    args = parser.parse_args(argv)

    report = run_preflight(Path(args.raw_dir), Path(args.output_dir))

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("=" * 72)
        print(f"🧪 单集离线预检 | raw: {report['raw_dir']}")
        print(f"                    out: {report['output_dir']}")
        print("=" * 72)
        for name, res in report["checks"].items():
            icon = "✅" if res["passed"] else "❌"
            print(f"{icon} {name}: {len(res['findings'])} 项")
            for f in res["findings"]:
                print(f"     • [{f['rule']}] {f['message']}")
        print("=" * 72)
        print("✅ 预检全部通过" if report["ok"] else f"🚫 共 {report['finding_count']} 项阻断")

    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

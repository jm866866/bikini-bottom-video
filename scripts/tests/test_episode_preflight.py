# -*- coding: utf-8 -*-
"""test_episode_preflight.py — 单集交付前离线总预检回归测试。

覆盖：
1. 合规 bundle 全绿（正常路径）；
2. 每一类阻断各自一条失败用例（选题目录名 / 文案门禁 / timeline 对齐与估算时间轴 /
   storyboard 防偷懒 / 免责声明 / 灰区词 / 绝对路径 / BGM 音量）；
3. raw/ 严格只读：跑完预检后对 raw/ 做 SHA-256 前后快照比对。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT_DIR = Path(__file__).resolve().parents[2]
TOOLS_DIR = ROOT_DIR / "scripts" / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import episode_preflight as ep  # noqa: E402


# ---------------------------------------------------------------- 夹具

#: 满足 Gate 1 结构门禁（行数/字数/CV/TTR）的合格口播稿，长短句交替。
GOOD_SCRIPT_LINES = [
    "注意看，今天蟹老板清点金库时差点晕过去",
    "他慌了",
    "昨晚他随手从历史流水里复制了个收款号",
    "只差中间几个字母",
    "痞老板早就伪造了头尾六位一模一样的假号",
    "一按确认，整箱金币瞬间飞进海霸王口袋",
    "派大星蹲在门口数硬币全程没看懂发生了啥",
    "珊迪冲进来一查记录当场揪出这招地址投毒",
    "记住转账千万别图省事直接抄流水",
    "把常用供货方存进白名单",
    "核对中间字符，守住你的每一枚金币",
    "比奇堡的居民们也学会了互相提醒防范",
]

GOOD_INDEX_HTML = """<!doctype html>
<html><body>
  <audio id="vo-01" class="clip" src="assets/audio/scene_001.mp3" data-start="0.00"
         data-duration="3.00" data-track-index="2" data-volume="1.0"></audio>
  <audio id="bgm-hook" class="clip" src="assets/audio/bgm_hook_suspense.wav" data-start="0.00"
         data-duration="3.00" data-track-index="3" data-volume="1.00"></audio>
  <audio id="bgm-main" class="clip" src="assets/audio/bgm_main_bikini.wav" data-start="3.00"
         data-duration="30.00" data-track-index="3" data-volume="1.00"></audio>
  <div id="root" data-composition-id="main"></div>
</body></html>
"""

GOOD_CAPTIONS_HTML = """<template>
  <style>.disclaimer-pill { position: absolute; }</style>
  <div id="root" data-composition-id="captions">
    <div id="global-disclaimer" class="disclaimer-pill">内容仅作科普，不构成任何投资建议</div>
    <div id="cap-01" class="clip cap-pill">第一句字幕</div>
  </div>
</template>
"""


def _write_good_bundle(tmp_path: Path) -> tuple[Path, Path]:
    """写出一份完全合规的 raw/ + output/ bundle。"""
    raw_dir = tmp_path / "raw" / "2026-12-09-测试选题"
    out_dir = tmp_path / "output" / "2026-12-09-测试选题"
    (raw_dir).mkdir(parents=True)
    (out_dir / "project" / "compositions").mkdir(parents=True)

    (raw_dir / "文案.txt").write_text("\n".join(GOOD_SCRIPT_LINES) + "\n", encoding="utf-8")

    rows = []
    t = 0.0
    for i, narration in enumerate(GOOD_SCRIPT_LINES, start=1):
        rows.append({
            "index": i,
            "id": f"scene_{i:02d}",
            "narration": narration,
            "startSec": round(t, 2),
            "durationSec": 3.0,
            "timingSource": "qwen3-colab-srt",
        })
        t += 3.1
    (out_dir / "timeline.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")

    # 2 场景最小合规 storyboard：首尾 black_hook 不计 body beat，中间 1 个贴纸 beat
    sb = {
        "schemaVersion": "2.0-sticker-stage",
        "orientation": "landscape",
        "scenes": [
            {
                "id": "scene-01-hook",
                "background": "",
                "beats": [{"id": "S01B01", "fromLine": 1, "toLine": 1,
                           "mode": "black_hook", "tone": "red",
                           "quotes": [GOOD_SCRIPT_LINES[0]]}],
            },
            {
                "id": "scene-02-body",
                "background": "assets/bikini-bottom/backgrounds/PNG3.png",
                "beats": [{"id": "S02B01", "fromLine": 2, "toLine": 2,
                           "mode": "center_sticker", "motion": "pop_bounce",
                           "asset": "assets/bikini-bottom/props/classic/PNG1.png"}],
            },
        ],
    }
    (out_dir / "storyboard.json").write_text(json.dumps(sb, ensure_ascii=False, indent=2), encoding="utf-8")

    (out_dir / "project" / "index.html").write_text(GOOD_INDEX_HTML, encoding="utf-8")
    (out_dir / "project" / "compositions" / "captions.html").write_text(GOOD_CAPTIONS_HTML, encoding="utf-8")
    return raw_dir, out_dir


def _rules(report: dict) -> set:
    return {f["rule"] for f in report["findings"]}


def _check_findings(report: dict, check: str) -> set:
    return {f["rule"] for f in report["checks"][check]["findings"]}


# ---------------------------------------------------------------- 正常路径

def test_valid_bundle_passes(tmp_path: Path):
    """正常路径：合规 bundle 全部 5 组检查通过，exit 0。"""
    raw_dir, out_dir = _write_good_bundle(tmp_path)
    report = ep.run_preflight(raw_dir, out_dir)

    assert report["ok"] is True, report["findings"]
    assert report["finding_count"] == 0
    assert set(report["checks"]) == {
        "topic_dirname", "script_gate", "timeline", "storyboard", "project_html",
    }
    for name, res in report["checks"].items():
        assert res["passed"] is True, (name, res["findings"])


def test_cli_json_output_and_exit_code(tmp_path: Path, capsys):
    """CLI：--json 输出结构化报告，合规时 exit 0。"""
    raw_dir, out_dir = _write_good_bundle(tmp_path)
    rc = ep.main(["--raw-dir", str(raw_dir), "--output-dir", str(out_dir), "--json"])

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["checks"]["timeline"]["passed"] is True


def test_cli_human_output_and_failure_exit_code(tmp_path: Path, capsys):
    """CLI：不带 --json 时打印人类可读报告，有阻断时 exit 1。"""
    raw_dir, out_dir = _write_good_bundle(tmp_path)
    (out_dir / "timeline.json").unlink()

    rc = ep.main(["--raw-dir", str(raw_dir), "--output-dir", str(out_dir)])
    out = capsys.readouterr().out

    assert rc == 1
    assert "单集离线预检" in out
    assert "TIMELINE_MISSING" in out


# ---------------------------------------------------------------- 失败路径

def test_invalid_topic_dirname_blocks(tmp_path: Path):
    """失败路径：选题目录名含 Emoji / 非法字符必须阻断。"""
    raw_dir, out_dir = _write_good_bundle(tmp_path)
    bad_raw = raw_dir.parent / "2026-12-09-测试🚀选题"
    bad_raw.mkdir()
    (bad_raw / "文案.txt").write_text((raw_dir / "文案.txt").read_text(encoding="utf-8"), encoding="utf-8")

    report = ep.run_preflight(bad_raw, out_dir)
    assert report["ok"] is False
    assert "TOPIC_DIRNAME_INVALID" in _check_findings(report, "topic_dirname")


def test_script_gate_blocks_on_forbidden_words(tmp_path: Path):
    """失败路径：文案命中风控违禁词必须阻断（文案门禁直接复用 gatekeeper）。"""
    raw_dir, out_dir = _write_good_bundle(tmp_path)
    dirty = ["蟹老板在币圈炒币暴富稳赚不赔"] * 12
    (raw_dir / "文案.txt").write_text("\n".join(dirty) + "\n", encoding="utf-8")

    report = ep.run_preflight(raw_dir, out_dir)
    assert report["ok"] is False
    assert "FORBIDDEN_COMPLIANCE_WORDS" in _check_findings(report, "script_gate")


def test_missing_script_blocks(tmp_path: Path):
    """失败路径：文案.txt 缺失必须阻断。"""
    raw_dir, out_dir = _write_good_bundle(tmp_path)
    (raw_dir / "文案.txt").unlink()

    report = ep.run_preflight(raw_dir, out_dir)
    assert report["ok"] is False
    assert "SCRIPT_MISSING" in _check_findings(report, "script_gate")


def test_timeline_line_count_mismatch_blocks(tmp_path: Path):
    """失败路径：timeline 行数与文案口播行数不等必须阻断。"""
    raw_dir, out_dir = _write_good_bundle(tmp_path)
    rows = json.loads((out_dir / "timeline.json").read_text(encoding="utf-8"))
    (out_dir / "timeline.json").write_text(json.dumps(rows[:-1], ensure_ascii=False), encoding="utf-8")

    report = ep.run_preflight(raw_dir, out_dir)
    assert report["ok"] is False
    assert "TIMELINE_LINE_COUNT_MISMATCH" in _check_findings(report, "timeline")


def test_timeline_narration_mismatch_blocks(tmp_path: Path):
    """失败路径：逐行台词对不上必须阻断（即使行数相同）。"""
    raw_dir, out_dir = _write_good_bundle(tmp_path)
    rows = json.loads((out_dir / "timeline.json").read_text(encoding="utf-8"))
    rows[3]["narration"] = "完全对不上的一句台词"
    (out_dir / "timeline.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")

    report = ep.run_preflight(raw_dir, out_dir)
    assert report["ok"] is False
    assert "TIMELINE_NARRATION_MISMATCH" in _check_findings(report, "timeline")


def _rewrite_timeline_with_text_key(out_dir: Path) -> None:
    """把 timeline.json 的 narration 键整体改名为 text（build_hf_chassis 承认的等价写法）。"""
    rows = json.loads((out_dir / "timeline.json").read_text(encoding="utf-8"))
    for row in rows:
        row["text"] = row.pop("narration")
    (out_dir / "timeline.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")


def test_timeline_text_key_passes(tmp_path: Path):
    """边界：timeline 用 text 而非 narration（build_hf_chassis.load_timeline 合法形态）必须放行，exit 0。"""
    raw_dir, out_dir = _write_good_bundle(tmp_path)
    _rewrite_timeline_with_text_key(out_dir)

    assert ep.main(["--raw-dir", str(raw_dir), "--output-dir", str(out_dir), "--json"]) == 0

    report = ep.run_preflight(raw_dir, out_dir)
    assert report["ok"] is True, report["findings"]
    assert _check_findings(report, "timeline") == set()


def test_timeline_text_key_still_detects_real_mismatch(tmp_path: Path):
    """失败路径：text 形态下台词真的对不上时仍必须阻断（不能因为读不到 narration 就放行）。"""
    raw_dir, out_dir = _write_good_bundle(tmp_path)
    _rewrite_timeline_with_text_key(out_dir)
    rows = json.loads((out_dir / "timeline.json").read_text(encoding="utf-8"))
    rows[3]["text"] = "完全对不上的一句台词"
    (out_dir / "timeline.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")

    report = ep.run_preflight(raw_dir, out_dir)
    assert report["ok"] is False
    assert "TIMELINE_NARRATION_MISMATCH" in _check_findings(report, "timeline")


def test_synthesized_manifest_reads_text_key(tmp_path: Path):
    """边界：无 manifest 时合成的最小 manifest 必须从 text 行拿到真实台词。"""
    rows = [{"index": i, "text": f"第{i}句"} for i in range(1, 4)]
    manifest = ep.synthesize_manifest_from_timeline(rows)

    lines = manifest["scenes"][0]["lines"]
    assert [l["narration"] for l in lines] == ["第1句", "第2句", "第3句"]


def test_synthesized_manifest_prefers_narration_over_text(tmp_path: Path):
    """边界：两个键同时存在时以 narration 为准，与 build_hf_chassis 口径一致。"""
    rows = [{"index": 1, "narration": "正式台词", "text": "转录原始文本"}]
    manifest = ep.synthesize_manifest_from_timeline(rows)

    assert manifest["scenes"][0]["lines"][0]["narration"] == "正式台词"


def test_estimated_timing_source_blocks(tmp_path: Path):
    """失败路径：估算式 timingSource（字数权重/启发式）必须阻断。"""
    raw_dir, out_dir = _write_good_bundle(tmp_path)
    rows = json.loads((out_dir / "timeline.json").read_text(encoding="utf-8"))
    rows[0]["timingSource"] = "char_weight_fallback"
    (out_dir / "timeline.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")

    report = ep.run_preflight(raw_dir, out_dir)
    assert report["ok"] is False
    assert "AUDIO_ESTIMATED_TIMING_FORBIDDEN" in _check_findings(report, "timeline")


def test_timeline_unreadable_blocks(tmp_path: Path):
    """失败路径：timeline.json 非法 JSON 必须阻断。"""
    raw_dir, out_dir = _write_good_bundle(tmp_path)
    (out_dir / "timeline.json").write_text("{not json", encoding="utf-8")

    report = ep.run_preflight(raw_dir, out_dir)
    assert report["ok"] is False
    assert "TIMELINE_UNREADABLE" in _check_findings(report, "timeline")


def test_missing_storyboard_blocks(tmp_path: Path):
    """失败路径：storyboard.json 缺失必须阻断。"""
    raw_dir, out_dir = _write_good_bundle(tmp_path)
    (out_dir / "storyboard.json").unlink()

    report = ep.run_preflight(raw_dir, out_dir)
    assert report["ok"] is False
    assert "STORYBOARD_MISSING" in _check_findings(report, "storyboard")


def test_lazy_storyboard_blocks(tmp_path: Path):
    """失败路径：storyboard 命中防偷懒门禁（coin_rain 用在否定语境）必须阻断。"""
    raw_dir, out_dir = _write_good_bundle(tmp_path)
    sb = json.loads((out_dir / "storyboard.json").read_text(encoding="utf-8"))
    # 第 6 句含「飞进」等中性词；换成命中否定语境的行触发 COIN_RAIN_SEMANTIC_MISMATCH
    rows = json.loads((out_dir / "timeline.json").read_text(encoding="utf-8"))
    rows[5]["narration"] = "这笔转账直接被拦截作废"
    rows[5]["id"] = "scene_06"
    (out_dir / "timeline.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    (raw_dir / "文案.txt").write_text(
        "\n".join([r["narration"] for r in rows]) + "\n", encoding="utf-8")

    sb["scenes"][1]["beats"].append({
        "id": "S02B02", "fromLine": 6, "toLine": 6, "mode": "coin_rain",
        "asset": "assets/bikini-bottom/props/classic/PNG3.png", "count": 10,
    })
    (out_dir / "storyboard.json").write_text(json.dumps(sb, ensure_ascii=False), encoding="utf-8")

    report = ep.run_preflight(raw_dir, out_dir)
    assert report["ok"] is False
    joined = " ".join(f["message"] for f in report["checks"]["storyboard"]["findings"])
    assert "COIN_RAIN" in joined, joined


def test_storyboard_uses_real_manifest_when_present(tmp_path: Path):
    """边界：存在 project/chassis-manifest.json 时优先用它，而不是合成的最小 manifest。"""
    raw_dir, out_dir = _write_good_bundle(tmp_path)
    manifest = {
        "orientation": "landscape",
        "scenes": [{
            "id": "scene-01-hook",
            "fromLine": 1,
            "toLine": len(GOOD_SCRIPT_LINES),
            "lines": [
                {"index": i, "narration": n}
                for i, n in enumerate(GOOD_SCRIPT_LINES, start=1)
            ],
        }],
    }
    (out_dir / "project" / "chassis-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    report = ep.run_preflight(raw_dir, out_dir)
    assert report["ok"] is True, report["findings"]


def test_synthesized_manifest_maps_lines_one_to_one(tmp_path: Path):
    """边界：无 manifest 时合成 manifest 必须按行号 1:1 带上真实台词。"""
    rows = [{"index": i, "narration": f"第{i}句"} for i in range(1, 4)]
    manifest = ep.synthesize_manifest_from_timeline(rows)

    lines = manifest["scenes"][0]["lines"]
    assert [l["index"] for l in lines] == [1, 2, 3]
    assert [l["narration"] for l in lines] == ["第1句", "第2句", "第3句"]


def test_missing_project_html_blocks(tmp_path: Path):
    """失败路径：工程 HTML 缺失必须阻断。"""
    raw_dir, out_dir = _write_good_bundle(tmp_path)
    (out_dir / "project" / "index.html").unlink()

    report = ep.run_preflight(raw_dir, out_dir)
    assert report["ok"] is False
    assert "PROJECT_HTML_MISSING" in _check_findings(report, "project_html")


def test_missing_disclaimer_blocks(tmp_path: Path):
    """失败路径：工程 HTML 缺免责声明必须阻断。"""
    raw_dir, out_dir = _write_good_bundle(tmp_path)
    (out_dir / "project" / "compositions" / "captions.html").write_text(
        GOOD_CAPTIONS_HTML.replace("内容仅作科普，不构成任何投资建议", ""), encoding="utf-8")

    report = ep.run_preflight(raw_dir, out_dir)
    assert report["ok"] is False
    assert "DISCLAIMER_MISSING" in _check_findings(report, "project_html")


def test_disclaimer_split_by_inline_tags_still_detected(tmp_path: Path):
    """边界：免责声明被内联标签切开时仍必须被识别（不能因剥标签而漏判/误判）。"""
    raw_dir, out_dir = _write_good_bundle(tmp_path)
    (out_dir / "project" / "compositions" / "captions.html").write_text(
        GOOD_CAPTIONS_HTML.replace(
            "内容仅作科普，不构成任何投资建议",
            "内容仅作<span>科普</span>，不构成任何<em>投资建议</em>",
        ),
        encoding="utf-8")

    report = ep.run_preflight(raw_dir, out_dir)
    assert "DISCLAIMER_MISSING" not in _check_findings(report, "project_html")


def test_forbidden_word_in_disclaimer_blocks(tmp_path: Path):
    """失败路径：免责声明里出现 Web3/区块链/链上 必须阻断。"""
    raw_dir, out_dir = _write_good_bundle(tmp_path)
    (out_dir / "project" / "compositions" / "captions.html").write_text(
        GOOD_CAPTIONS_HTML.replace(
            "内容仅作科普，不构成任何投资建议",
            "内容仅作科普，不构成任何投资建议（区块链知识）",
        ),
        encoding="utf-8")

    report = ep.run_preflight(raw_dir, out_dir)
    assert report["ok"] is False
    assert "DISCLAIMER_FORBIDDEN_WORD" in _check_findings(report, "project_html")


def test_narration_caption_may_mention_chain_words(tmp_path: Path):
    """边界：口播字幕里出现「区块链」是正常科普内容，不得被免责声明规则误伤。"""
    raw_dir, out_dir = _write_good_bundle(tmp_path)
    (out_dir / "project" / "compositions" / "captions.html").write_text(
        GOOD_CAPTIONS_HTML.replace(
            "<div id=\"cap-01\" class=\"clip cap-pill\">第一句字幕</div>",
            "<div id=\"cap-01\" class=\"clip cap-pill\">这正是区块链上的常见操作</div>",
        ),
        encoding="utf-8")

    report = ep.run_preflight(raw_dir, out_dir)
    assert "DISCLAIMER_FORBIDDEN_WORD" not in _check_findings(report, "project_html")
    assert report["ok"] is True, report["findings"]


def test_absolute_asset_path_blocks(tmp_path: Path):
    """失败路径：使用 /assets/… 根绝对路径必须阻断（渲染时会 404）。"""
    raw_dir, out_dir = _write_good_bundle(tmp_path)
    (out_dir / "project" / "index.html").write_text(
        GOOD_INDEX_HTML.replace('src="assets/audio/scene_001.mp3"',
                                'src="/assets/audio/scene_001.mp3"'),
        encoding="utf-8")

    report = ep.run_preflight(raw_dir, out_dir)
    assert report["ok"] is False
    assert "ABSOLUTE_ASSET_PATH" in _check_findings(report, "project_html")


def test_relative_asset_path_is_accepted(tmp_path: Path):
    """边界：相对 assets/… 路径不得误报。"""
    raw_dir, out_dir = _write_good_bundle(tmp_path)
    report = ep.run_preflight(raw_dir, out_dir)
    assert "ABSOLUTE_ASSET_PATH" not in _check_findings(report, "project_html")


@pytest.mark.parametrize("bad_volume", ["0.20", "0.14", "0.49"])
def test_low_bgm_volume_blocks(tmp_path: Path, bad_volume: str):
    """失败路径：内置 BGM data-volume < 0.5（二次衰减）必须阻断。"""
    raw_dir, out_dir = _write_good_bundle(tmp_path)
    (out_dir / "project" / "index.html").write_text(
        GOOD_INDEX_HTML.replace('src="assets/audio/bgm_main_bikini.wav" data-start="3.00"\n'
                                '         data-duration="30.00" data-track-index="3" data-volume="1.00"',
                                f'src="assets/audio/bgm_main_bikini.wav" data-start="3.00"\n'
                                f'         data-duration="30.00" data-track-index="3" data-volume="{bad_volume}"'),
        encoding="utf-8")

    report = ep.run_preflight(raw_dir, out_dir)
    assert report["ok"] is False
    assert "BGM_VOLUME_TOO_LOW" in _check_findings(report, "project_html")


def test_bgm_volume_missing_blocks(tmp_path: Path):
    """失败路径：内置 BGM 的 <audio> 缺 data-volume 必须阻断。"""
    raw_dir, out_dir = _write_good_bundle(tmp_path)
    (out_dir / "project" / "index.html").write_text(
        GOOD_INDEX_HTML.replace(' data-track-index="3" data-volume="1.00"></audio>\n'
                                '  <audio id="bgm-main"', ' data-track-index="3"></audio>\n'
                                '  <audio id="bgm-main"'),
        encoding="utf-8")

    report = ep.run_preflight(raw_dir, out_dir)
    assert report["ok"] is False
    assert "BGM_VOLUME_MISSING" in _check_findings(report, "project_html")


# ---------------------------------------------------------------- 只读完整性

def test_preflight_never_mutates_raw_dir(tmp_path: Path):
    """只读承诺：跑完整预检（含会触发自愈的脏文案）后 raw/ 的 SHA-256 快照必须逐字节不变。"""
    raw_dir, out_dir = _write_good_bundle(tmp_path)
    # 故意放一份会命中风控/自愈的脏文案：gatekeeper 默认会就地回写自愈产物，
    # 预检必须以 --no-auto-heal 语义调用，确保 raw/ 一字不动。
    dirty = [
        "注意看，今天蟹老板突然发现金库空了",
        "值得注意的是，昨天他在集市上买币进货海草",
        "总而言之，整个流程完全没有做任何代码审计",
        "海绵宝宝赶紧跑过来帮忙核对账本记录",
        "章鱼哥在一旁冷眼旁观甚至翻了个白眼",
        "原来他们遇到了一条暗中的钓鱼链接陷阱",
        "对方利用毫秒级插队截胡掏空了全部资产",
        "珊迪立刻启动了应急排查与安全防护机制",
        "派大星拿着空钱包急得坐在地上哇哇大哭",
        "蟹老板终于意识到盲目点击链接有多么危险",
        "大家一起升级了冷钱包物理隔离保险箱防护",
        "记住遇到不明链接坚决拒绝点击并定期排查",
    ]
    (raw_dir / "文案.txt").write_text("\n".join(dirty) + "\n", encoding="utf-8")
    (raw_dir / "发布文案包.md").write_text("# 占位\n", encoding="utf-8")

    before = ep.snapshot_sha256(raw_dir)
    assert before, "快照不应为空"

    report = ep.run_preflight(raw_dir, out_dir)
    after = ep.snapshot_sha256(raw_dir)

    assert before == after, "预检改动了 raw/ 目录内容"
    # 脏文案确实被门禁拦下了（证明不是「没跑所以没改」）
    assert report["checks"]["script_gate"]["passed"] is False


def test_preflight_never_mutates_raw_dir_on_clean_bundle(tmp_path: Path):
    """只读承诺（正常路径）：合规 bundle 跑完同样不得改动 raw/。"""
    raw_dir, out_dir = _write_good_bundle(tmp_path)
    before = ep.snapshot_sha256(raw_dir)

    ep.run_preflight(raw_dir, out_dir)

    assert before == ep.snapshot_sha256(raw_dir)


def test_snapshot_sha256_detects_content_change(tmp_path: Path):
    """边界：快照函数本身必须能察觉内容变化（否则上面的只读断言是假绿）。"""
    d = tmp_path / "snap"
    d.mkdir()
    f = d / "a.txt"
    f.write_text("原内容", encoding="utf-8")
    before = ep.snapshot_sha256(d)

    f.write_text("新内容", encoding="utf-8")
    assert ep.snapshot_sha256(d) != before


def test_read_script_lines_skips_blanks_and_comments(tmp_path: Path):
    """边界：口播层行必须跳过空行与 # 注释，与 gatekeeper 口径一致。"""
    p = tmp_path / "s.txt"
    p.write_text("# 标题\n\n第一句\n  \n# 注释\n第二句\n", encoding="utf-8")

    assert ep.read_script_lines(p) == ["第一句", "第二句"]

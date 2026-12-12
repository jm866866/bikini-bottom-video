#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
sync_state_card.py — 工作区机器状态卡生成器
=================================================================
从磁盘事实派生 `content/_hub/state.json`，汇总：
  · raw/<YYYY-MM-DD-选题>/ 一级投递箱实况（文案/音频是否就绪）
  · raw/ 有效资源目录实况（00-基础视觉资源 / 03-转录稿 / 04-推文 / 06-视频）

用法：
  python scripts/tools/sync_state_card.py            # 生成/更新（默认写入）
  python scripts/tools/sync_state_card.py --check    # 只校验是否已最新，不写；不一致则 exit 1
  python scripts/tools/sync_state_card.py --print    # 打印 state.json 到 stdout，不写

退出码：0=成功/已最新；1=--check 发现不一致；2=致命错误（路径缺失）
"""

import os
import re
import sys
import io
import json
import argparse
from datetime import datetime

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

RAW_DIR = os.path.join(ROOT, "raw")
INBOX_DIR = RAW_DIR
TOPIC_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-")
HUB_DIR = os.path.join(ROOT, "content", "_hub")
STATE_PATH = os.path.join(HUB_DIR, "state.json")

RAW_SUBDIRS = [
    "00-基础视觉资源", "03-转录稿", "04-推文", "06-视频",
]

AUDIO_EXTS = (".wav", ".mp3", ".m4a", ".aac", ".flac")


# --------------------------------------------------------------------------
# 基础工具
# --------------------------------------------------------------------------
def _read_text(path):
    with io.open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def _write_text(path, text):
    import tempfile
    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".state-", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _rel(path):
    try:
        return os.path.relpath(path, ROOT).replace(os.sep, "/")
    except ValueError:  # Windows 跨盘符路径（如 D: 仓扫描 C: 临时目录）
        return str(path).replace(os.sep, "/")


# --------------------------------------------------------------------------
# 扫描器
# --------------------------------------------------------------------------
def scan_backlog():
    """raw/ 各子目录实况（文件数、体积）。这是"积压"的唯一事实来源。"""
    out = {}
    if not os.path.isdir(RAW_DIR):
        return out
    for name in RAW_SUBDIRS:
        d = os.path.join(RAW_DIR, name)
        if not os.path.isdir(d):
            out[name] = {"exists": False, "files": 0, "bytes": 0}
            continue
        n = b = 0
        for dp, _dn, fn in os.walk(d):
            for f in fn:
                p = os.path.join(dp, f)
                try:
                    b += os.path.getsize(p)
                    n += 1
                except OSError:
                    pass
        out[name] = {"exists": True, "files": n, "bytes": b}
    return out


def scan_inbox():
    """raw/<YYYY-MM-DD-选题>/ 一级投递箱下每个选题目录的投递实况。

    已回写四件套（video.mp4 / cover_9_16.png 或历史 cover_3_4.png / cover_16_9.png / 发布文案包.md）的选题
    仅保留摘要字段与 file_count，避免 state.json 随历史期数线性膨胀。
    """
    topics = []
    if not os.path.isdir(INBOX_DIR):
        return topics
    _cm = None
    try:
        import importlib.util as _ilu
        from pathlib import Path as _P
        _cov_skill = _P(
            os.environ.get("BIQIAOBAO_COVER_GENERATOR_DIR")
            or str(_P.home() / ".agents" / "skills" / "biqiaobao-cover-generator")
        ).expanduser()
        _cc_path = _cov_skill / "scripts" / "cover_contract.py"
        if _cc_path.is_file():
            _sp = _ilu.spec_from_file_location("_biqiaobao_cc_sc", str(_cc_path))
            if _sp and _sp.loader:
                _cm = _ilu.module_from_spec(_sp)
                _sp.loader.exec_module(_cm)
    except Exception:
        _cm = None
    if _cm is None:
        try:
            _tools_dir = os.path.dirname(os.path.abspath(__file__))
            if _tools_dir not in sys.path:
                sys.path.insert(0, _tools_dir)
            import _cover_contract_fallback as _cm
        except Exception:
            _cm = None

    for entry in sorted(os.listdir(INBOX_DIR)):
        d = os.path.join(INBOX_DIR, entry)
        if not os.path.isdir(d) or not TOPIC_DIR_RE.match(entry):
            continue
        files = sorted(f for f in os.listdir(d) if os.path.isfile(os.path.join(d, f)))
        audio = [f for f in files if f.lower().endswith(AUDIO_EXTS)]
        texts = [f for f in files if f.endswith(".txt")]
        if _cm is not None:
            covers_ready = bool(_cm.audit_cover_presence(d, allow_legacy=True).get("covers_ready"))
        else:
            covers_ready = (("cover_9_16.png" in files or "cover_3_4.png" in files) and "cover_16_9.png" in files)
        delivered = ("video.mp4" in files) and ("发布文案包.md" in files) and covers_ready
        item = {
            "topic": entry,
            "path": _rel(d),
            "delivered": delivered,
            "has_text": bool(texts),
            "text_file": texts[0] if texts else None,
            "has_audio": bool(audio),
            "audio_file": audio[0] if audio else None,
            "audio_mode": "jianying_fallback" if audio else ("cloned_voice" if texts else "missing"),
            "can_produce": bool(texts),
        }
        if delivered:
            item["file_count"] = len(files)
        else:
            item["files"] = files
        topics.append(item)
    return topics


# --------------------------------------------------------------------------
# 渲染
# --------------------------------------------------------------------------
def build_state():
    backlog = scan_backlog()
    inbox = scan_inbox()

    empty_dirs = sorted(k for k, v in backlog.items()
                        if v["exists"] and v["files"] == 0)

    return {
        "schema_version": "2.0",
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "generated_by": "scripts/tools/sync_state_card.py",
        "warning": "本文件为机器生成，请勿手工编辑。重新生成：python scripts/tools/sync_state_card.py",
        "inbox": {
            "path": _rel(INBOX_DIR),
            "topics": inbox,
            "ready_count": sum(1 for t in inbox if t["can_produce"]),
            "pending_count": sum(1 for t in inbox if t["can_produce"] and not t.get("delivered")),
        },
        "raw_backlog": {
            "by_dir": backlog,
            "empty_dirs": empty_dirs,
            "note": "积压数一律以本字段为准；任何 markdown 台账的手写计数均已废止。",
        },
    }


# --------------------------------------------------------------------------
# 入口
# --------------------------------------------------------------------------
def _stable_state(text):
    """去掉易变时间戳后的 state.json 规范化表示，供 --check 比较。"""
    try:
        data = json.loads(text)
    except Exception:                                 # noqa: BLE001
        return None
    data.pop("generated_at", None)
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)


def main():
    ap = argparse.ArgumentParser(description="生成 content/_hub/state.json 工作区状态卡")
    ap.add_argument("--check", action="store_true", help="只校验是否已是最新，不写入")
    ap.add_argument("--print", dest="do_print", action="store_true", help="打印 state.json，不写入")
    args = ap.parse_args()

    state = build_state()
    # 时间戳稳定化：若本次生成的实质内容与磁盘上的旧文件一致（忽略 generated_at），
    # 则沿用旧时间戳，避免仅因跨日重跑就产生纯噪声 diff。
    prev_txt = _read_text(STATE_PATH) if os.path.isfile(STATE_PATH) else None
    state_txt = json.dumps(state, ensure_ascii=False, indent=2) + "\n"
    if prev_txt is not None:
        same = (_stable_state(prev_txt) is not None
                and _stable_state(prev_txt) == _stable_state(state_txt))
        if same:
            try:
                prev_at = json.loads(prev_txt).get("generated_at")
            except Exception:                       # noqa: BLE001
                prev_at = None
            if isinstance(prev_at, str) and prev_at:
                state["generated_at"] = prev_at
                state_txt = json.dumps(state, ensure_ascii=False, indent=2) + "\n"

    if args.do_print:
        sys.stdout.write(state_txt)
        return 0

    if args.check:
        # 纯开源仓库默认没有 raw/ 选题目录，此时无需状态卡，直接优雅通过。
        _has_topics = False
        if os.path.isdir(RAW_DIR):
            try:
                _has_topics = any(os.path.isdir(os.path.join(RAW_DIR, d)) for d in os.listdir(RAW_DIR))
            except OSError:
                _has_topics = False
        if not _has_topics:
            print("✅ 无 raw/ 选题目录，状态卡校验跳过（开箱即用无需状态卡）。")
            return 0
        got_state = _read_text(STATE_PATH) if os.path.isfile(STATE_PATH) else None
        want_state = _stable_state(state_txt)
        if want_state is None or got_state is None or _stable_state(got_state) != want_state:
            print("❌ 状态卡已过期：%s" % _rel(STATE_PATH))
            print("   修复：python scripts/tools/sync_state_card.py")
            return 1
        print("✅ 状态卡为最新（已忽略生成时间戳）。")
        return 0

    _write_text(STATE_PATH, state_txt)

    inbox = state["inbox"]
    print("✅ 已生成：")
    print("   %s" % _rel(STATE_PATH))
    print("   · 投递箱选题：%d 个（可生产 %d 个）"
          % (len(inbox["topics"]), inbox["ready_count"]))
    print("   · raw 空目录：%s" % (", ".join(state["raw_backlog"]["empty_dirs"]) or "无"))
    return 0


if __name__ == "__main__":
    sys.exit(main())

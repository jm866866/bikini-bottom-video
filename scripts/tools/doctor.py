#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""doctor.py — 开箱可用性体检（跨平台）。

设计原则：本仓开箱即可运行；只是「写稿 / 配音 / 生图 / HyperFrames 渲染」等环节
依赖可选的外部技能或本机媒体资产。这些缺失时只打印 INFO/OPTIONAL 提示，不阻断。

硬性要求只有一条：Python >= 3.10。其余全部为可选/推荐项。
"""

import os
import sys
import subprocess
import json

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
ASSETS_DIR = os.path.join(ROOT_DIR, "assets", "bikini-bottom")
FONTS_DIR = os.path.join(ROOT_DIR, "assets", "fonts")
HYPERFRAMES_CLI = os.path.join(
    os.path.expanduser("~"), ".agents", "skills", "hyperframes", "scripts", "plugin-cli.mjs"
)

EXPECTED_CHAR_POSES = 376
EXPECTED_PROPS_MIN = 532

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from _env_loader import load_repo_env  # noqa: E402
    load_repo_env()
except Exception:  # noqa: BLE001
    pass
try:
    from auto_align_and_slice import _sanitize_proxy_env  # noqa: E402
    _sanitize_proxy_env()
except Exception:  # noqa: BLE001
    pass


def _optional(label: str, ok: bool, detail: str = "") -> None:
    """打印一个「可选」项：不改变整体健康结论。"""
    mark = "✅" if ok else "ℹ️ OPTIONAL"
    print(f"  • {label}: {mark}{(' ' + detail) if detail else ''}")


def run_doctor() -> bool:
    """执行全链路体检，返回 True=硬性要求通过 / False=硬性要求未满足。

    可选外部依赖（配音技能、HyperFrames、媒体资产、faster-whisper 等）缺失时
    只提示 OPTIONAL，不判失败——保证任意外部用户开箱均可跑通。
    """
    print("=" * 78)
    print("🩺 【bikini-bottom-video · 环境健康体检 (Doctor)】")
    print("=" * 78)

    hard_ok = True

    # 1. 运行时环境
    print("\n[1/6] ⚙️ 运行时环境 (Runtime Environment)...")
    py_ver = sys.version.split()[0]
    py_ok = sys.version_info[:2] >= (3, 10)
    print(f"  • Python : v{py_ver} ({'✅ 满足 >= 3.10' if py_ok else '❌ 低于 3.10，本仓要求 Python 3.10+'})")
    if not py_ok:
        hard_ok = False

    try:
        node_res = subprocess.run(
            ["node", "-v"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, check=True
        )
        node_ver = node_res.stdout.strip().lstrip("vV")
        _optional(f"Node.js v{node_ver}", True, "（HyperFrames 渲染环节需要 >= 18）")
    except Exception:  # noqa: BLE001
        _optional("Node.js", False, "未找到（仅渲染环节需要，可后装）")

    # 2. 音视频编解码器
    print("\n[2/6] 🎞️ 音视频编解码器 (FFmpeg / FFprobe)...")
    for exe in ("ffmpeg", "ffprobe"):
        try:
            res = subprocess.run(
                [exe, "-version"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, check=True
            )
            _optional(exe, True, res.stdout.splitlines()[0][:80])
        except Exception:  # noqa: BLE001
            _optional(exe, False, "未安装（音频对齐/渲染需要，可后装）")

    # 3. Faster-Whisper 离线语音对齐（可选）
    print("\n[3/6] 🧠 语音识别与强制对齐引擎 (faster-whisper，可选)...")
    try:
        import faster_whisper  # noqa: F401
        _optional("faster-whisper", True, "已安装；缺失时 auto_align_and_slice 会自动降级为按字数对齐")
    except Exception:  # noqa: BLE001
        _optional("faster-whisper", False, "未安装（可选；缺失时按字数权重对齐，不报错）")

    # 4. HyperFrames 渲染引擎（可选外部技能）
    print("\n[4/6] 🎬 渲染引擎 (HyperFrames CLI，可选外部技能)...")
    if os.path.exists(HYPERFRAMES_CLI):
        _optional("HyperFrames CLI", True, HYPERFRAMES_CLI)
    else:
        _optional("HyperFrames CLI", False, "未安装（可选；仅渲染环节需要，可用自有渲染流程替代）")

    # 5. 物理资产库与字体（可选，用户自备）
    print("\n[5/6] 🎨 资产库与字体（可选，用户自备）...")
    manifest_path = os.path.join(ASSETS_DIR, "assets_manifest.json")
    if os.path.exists(manifest_path):
        try:
            with open(manifest_path, "r", encoding="utf-8") as f:
                manifest = json.load(f)
            char_count = sum(len(poses) for poses in manifest.get("characters", {}).values())
            prop_count = len(manifest.get("props", {}))
            bg_count = len(manifest.get("backgrounds", {}))
            bgm_count = len(manifest.get("audio", {}).get("bgm", {}))
            sfx_count = len(manifest.get("audio", {}).get("sfx", {}))
            print(f"  • 角色姿态库 : {char_count} 个免抠姿态（期望 >= {EXPECTED_CHAR_POSES}）")
            print(f"  • 免抠道具库 : {prop_count} 款道具（期望 >= {EXPECTED_PROPS_MIN}）")
            print(f"  • 场景/音频  : {bg_count} 张背景, {bgm_count} 首 BGM, {sfx_count} 款 SFX")
        except Exception as exc:  # noqa: BLE001
            _optional("资产清册", False, f"读取失败：{exc}")
    else:
        _optional("资产清册", False, f"未提供 {manifest_path}（自备素材后由 build_asset_catalog.py 生成）")

    font_path = os.path.join(FONTS_DIR, "font_0.woff2")
    if os.path.exists(font_path):
        print(f"  • 默认字体   : ✅ {font_path}（工程内用；可用任意中文字体替换）")
    else:
        _optional("默认字体 font_0.woff2", False, "未提供（可选；渲染时会回退到系统字体，建议自备开源中文字体）")

    # 6. 投递箱与外部队列
    print("\n[6/6] 📥 生产投递箱与外部配音技能...")
    inbox_dir = os.path.join(ROOT_DIR, "raw")
    if not os.path.exists(inbox_dir):
        try:
            os.makedirs(inbox_dir, exist_ok=True)
        except OSError:
            pass
    import re as _re
    tasks = []
    if os.path.isdir(inbox_dir):
        tasks = sorted(
            d for d in os.listdir(inbox_dir)
            if os.path.isdir(os.path.join(inbox_dir, d)) and _re.match(r"^\d{4}-\d{2}-\d{2}-", d)
        )
    print(f"  • 投递箱路径: {inbox_dir}（按 YYYY-MM-DD-选题 一级目录识别）")
    print(f"  • 待制作任务: 共 {len(tasks)} 个选题")

    _vc_dir = os.environ.get("VOICE_CLONE_TTS_SKILL_DIR") or os.path.join(
        os.path.expanduser("~"), ".agents", "skills", "voice-clone-tts"
    )
    _optional("外部配音技能 voice-clone-tts", os.path.isdir(_vc_dir),
              "未安装（可选；可用剪映手录或自有 TTS 替代，严禁静默降级为机械 TTS）" if not os.path.isdir(_vc_dir) else _vc_dir)

    print("\n" + "=" * 78)
    if hard_ok:
        print("🎉 【体检结论：硬性要求满足，开箱可用。可选外部依赖见上方 OPTIONAL 提示。】")
    else:
        print("⚠️ 【体检结论：硬性要求未满足（Python >= 3.10），请先修复。】")
    print("=" * 78)
    return hard_ok


if __name__ == "__main__":
    sys.exit(0 if run_doctor() else 1)

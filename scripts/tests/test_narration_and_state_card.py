#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Integration tests for optional voice-clone-tts -> auto_align_and_slice & sync_state_card."""

import importlib.util
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
TOOLS_DIR = ROOT_DIR / "scripts" / "tools"
VOICE_SCRIPTS = Path.home() / ".agents" / "skills" / "voice-clone-tts" / "scripts"

if str(TOOLS_DIR) not in sys.path:
    sys.path.append(str(TOOLS_DIR))
if str(VOICE_SCRIPTS) not in sys.path:
    sys.path.append(str(VOICE_SCRIPTS))

_aas_spec = importlib.util.spec_from_file_location(
    "style1_auto_align_and_slice", TOOLS_DIR / "auto_align_and_slice.py"
)
aas = importlib.util.module_from_spec(_aas_spec)
_aas_spec.loader.exec_module(aas)

# voice-clone-tts 为可选外部技能；未安装时相关用例跳过（sync_state_card 用例仍可运行）。
try:
    import narration_pipeline as np_mod  # noqa: E402
except Exception:  # noqa: BLE001
    np_mod = None

_needs_voice = pytest.mark.skipif(
    np_mod is None, reason="optional external skill voice-clone-tts not installed"
)


def _make_tone_wav(path: Path, dur: float = 1.1) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", f"sine=frequency=440:duration={dur}", "-ar", "24000", "-ac", "1", str(path)],
        capture_output=True,
        check=True,
    )


@_needs_voice
def test_global_narration_cli_style1_feeds_auto_align_and_slice(tmp_path):
    raw_topic = tmp_path / "raw" / "2026-11-26-测试选题"
    raw_topic.mkdir(parents=True)
    script = raw_topic / "文案.txt"
    script.write_text("第一句测试钩子。\n第二句机制拆解。\n", encoding="utf-8")

    def fake_colab(scene_items, output_wav_dir, speaker=None, **kwargs):
        assert speaker  # 音色名由外部配音技能配置，此处仅校验已成功传入
        out_files = []
        for idx, _ in enumerate(scene_items, 1):
            p = Path(output_wav_dir) / f"scene_{idx:03d}.wav"
            _make_tone_wav(p, 1.0)
            out_files.append(str(p))
        return out_files

    with patch.object(np_mod, "synthesize_scenes_via_colab", side_effect=fake_colab):
        rc = np_mod.main(["--workspace-root", str(tmp_path), "--layout", "style1", "--dir", "raw/2026-11-26-测试选题"])
    assert rc == 0

    out_src = tmp_path / "output" / "2026-11-26-测试选题" / "sources"
    assert (out_src / "narration.mp3").is_file()
    assert (out_src / "narration.srt").is_file()
    assert [p.name for p in raw_topic.iterdir()] == ["文案.txt"]

    slices_dir = tmp_path / "slices"
    timeline = aas.align_and_slice(
        str(out_src / "narration.mp3"),
        str(script),
        str(slices_dir),
        srt_path=str(out_src / "narration.srt"),
    )
    assert len(timeline) == 2
    assert all(row["timingSource"] == "qwen3-colab-srt" for row in timeline)
    assert (slices_dir / "scene_001.mp3").is_file()
    assert (slices_dir / "scene_002.mp3").is_file()


@_needs_voice
def test_auto_mode_prefers_jianying_fallback_without_colab(tmp_path):
    raw_topic = tmp_path / "raw" / "2026-11-26-兜底测试"
    raw_topic.mkdir(parents=True)
    (raw_topic / "文案.txt").write_text("第一句。\n第二句。\n", encoding="utf-8")
    manual_wav = raw_topic / "audio.wav"
    _make_tone_wav(manual_wav, 2.2)

    with patch.object(np_mod, "synthesize_scenes_via_colab") as mock_colab:
        res = np_mod.resolve_or_synthesize_narration(
            text_path=raw_topic / "文案.txt",
            out_audio=tmp_path / "out" / "narration.mp3",
            out_srt=tmp_path / "out" / "narration.srt",
            raw_dir=raw_topic,
            audio_source="auto",
            speaker="custom_voice",
        )
    mock_colab.assert_not_called()
    assert res["mode"] == "jianying_fallback"
    assert Path(res["audio"]) == manual_wav


@_needs_voice
def test_colab_failure_surfaces_jianying_notice(tmp_path):
    raw_topic = tmp_path / "raw" / "2026-11-26-失败提示"
    raw_topic.mkdir(parents=True)
    (raw_topic / "文案.txt").write_text("第一句。\n", encoding="utf-8")

    with patch.object(np_mod, "synthesize_scenes_via_colab", side_effect=RuntimeError("503 quota exhausted")):
        with pytest.raises(RuntimeError, match="剪映"):
            np_mod.resolve_or_synthesize_narration(
                text_path=raw_topic / "文案.txt",
                out_audio=tmp_path / "out" / "narration.mp3",
                raw_dir=raw_topic,
                audio_source="auto",
                speaker="custom_voice",
            )


def test_sync_state_card_marks_text_only_topic_ready_for_colab(tmp_path, monkeypatch):
    import sync_state_card as ssc

    fake_raw = tmp_path / "raw"
    topic = fake_raw / "2026-11-26-仅文案"
    topic.mkdir(parents=True)
    (topic / "文案.txt").write_text("第一句。\n", encoding="utf-8")
    monkeypatch.setattr(ssc, "INBOX_DIR", fake_raw)
    monkeypatch.setattr(ssc, "RAW_DIR", fake_raw)

    topics = ssc.scan_inbox()
    assert len(topics) == 1
    assert topics[0]["can_produce"] is True
    assert topics[0]["audio_mode"] == "cloned_voice"
    assert topics[0]["delivered"] is False

    delivered_new = fake_raw / "2026-12-05-新版双安全区已交付"
    delivered_new.mkdir()
    for fname in ("文案.txt", "video.mp4", "cover_9_16.png", "cover_16_9.png", "发布文案包.md"):
        (delivered_new / fname).write_text("ok", encoding="utf-8")

    delivered_legacy = fake_raw / "2026-11-26-历史3比4已交付"
    delivered_legacy.mkdir()
    for fname in ("文案.txt", "video.mp4", "cover_3_4.png", "cover_16_9.png", "发布文案包.md"):
        (delivered_legacy / fname).write_text("ok", encoding="utf-8")

    topics2 = ssc.scan_inbox()
    done_new = next(t for t in topics2 if t["topic"] == "2026-12-05-新版双安全区已交付")
    done_legacy = next(t for t in topics2 if t["topic"] == "2026-11-26-历史3比4已交付")
    assert done_new["delivered"] is True and "files" not in done_new and done_new["file_count"] == 5
    assert done_legacy["delivered"] is True and "files" not in done_legacy and done_legacy["file_count"] == 5

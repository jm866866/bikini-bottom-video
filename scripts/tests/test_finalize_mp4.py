# -*- coding: utf-8 -*-
"""test_finalize_mp4.py — 成片元数据清理与码率质检工具单元测试。"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

TOOLS_DIR = Path(__file__).resolve().parents[1] / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from finalize_mp4 import finalize_mp4, main, probe_mp4  # noqa: E402


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="需要 ffmpeg/ffprobe")
def test_finalize_mp4_strips_hyperframes_metadata(tmp_path: Path) -> None:
    """正常路径 + 边界条件：清除 hyperframes_renderer 等元数据，支持 --in-place 与缺失输入失败路径。"""
    src = tmp_path / "raw_hf.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x1188cc:s=320x180:d=1:r=30",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=44100:cl=stereo:d=1",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-movflags",
            "use_metadata_tags",
            "-metadata",
            "hyperframes_renderer=hyperframes",
            "-metadata",
            "hyperframes_version=0.9.94",
            str(src),
        ],
        check=True,
        capture_output=True,
    )
    before = probe_mp4(src)
    assert before["formatTags"].get("hyperframes_renderer") == "hyperframes"

    res = finalize_mp4(src, in_place=True, min_kbps=2500, ensure_bitrate=False)
    assert res["ok"] is True
    assert "hyperframes_renderer" in res["removedTags"]
    assert "hyperframes_renderer" not in res["remainingTags"]
    assert "encoder" not in res["remainingTags"]
    assert res["lowBitrateWarning"] is True

    # 失败路径：输入文件不存在返回非零退出码
    rc = main(["--input", str(tmp_path / "nonexistent.mp4"), "--in-place"])
    assert rc == 1

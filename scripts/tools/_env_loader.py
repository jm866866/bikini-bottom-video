#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""_env_loader.py — 零依赖加载仓库根目录 `.env`（不覆盖已有系统环境变量）。"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional


def load_repo_env(repo_root: Optional[Path] = None) -> bool:
    """读取 `<repo_root>/.env` 并注入 `os.environ`（已有变量优先）。返回是否找到并解析了文件。"""
    root = repo_root or Path(__file__).resolve().parents[2]
    env_file = Path(root) / ".env"
    if not env_file.is_file():
        return False
    try:
        lines = env_file.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return False

    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            val = val[1:-1]
        else:
            # 去掉未加引号值尾部的行内注释（如 `KEY=   # comment`）
            if " #" in val:
                val = val.split(" #", 1)[0].rstrip()
            elif val.startswith("#"):
                val = ""
        os.environ.setdefault(key, val)
    return True

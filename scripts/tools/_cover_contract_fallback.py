#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""_cover_contract_fallback.py — 本仓内置封面契约兜底实现（纯标准库，零外部依赖）。

当可选外部技能 `biqiaobao-cover-generator` 未安装时，供 `composite_cover.py`、
`gatekeeper.py` 与 `sync_state_card.py` 自动回退使用，保证克隆即用。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

#: 默认账号级锁死排版模板与固定系列标
STYLE1_LOCKED_PRESET = "dark_question"
STYLE1_FIXED_SERIES_TAG = "经济学：比奇堡的故事"

#: 常见抽象概念死词（命中时触发提示，不阻断合法短句）
STYLE1_ABSTRACT_DEAD_WORDS: Tuple[str, ...] = (
    "私下记账",
    "陈旧报价",
    "投票权集中",
    "签名撞车",
    "窄区间陷阱",
    "授权陷阱",
    "私钥授权陷阱",
    "状态通道",
    "无常损失",
    "流动性池",
    "一分钟看懂",
    "新手指南",
    "浅析",
)

#: 封面文字省略号截断硬拦截正则（永久生效，不受 --allow-web3 豁免）
COVER_ELLIPSIS_RE = re.compile(r"…|\.{3}")

#: 国内封面 OCR 防限流高危词/币面符号正则
COVER_FORBIDDEN_TEXT_RE = re.compile(
    r"web\s*3|[$＄₿]"
    r"|(?<![A-Za-z0-9])(?:BTC|ETH|USDT|USDC|SOL|BNB|DeFi|MEV|DEX|CEX|NFT|ICO|IDO)(?![A-Za-z0-9])"
    r"|(?:出|买|卖)\s*U(?![A-Za-z0-9])"
    r"|币圈|炒币|买币|发币|代币|虚拟货币|虚拟币|加密货币|数字货币|比特币|以太坊|泰达币|交易所|空气币|山寨币|空投"
    r"|永续合约|合约交易|开合约|链上|区块链|撸毛|土狗|盘口|庄家|资金池"
    r"|暴富|稳赚|保本|翻倍|带单|割韭菜|资金盘|抄底|内幕消息|内部消息",
    re.IGNORECASE,
)


def check_cover_text_issues(*texts: str, allow_web3: bool = False) -> List[str]:
    """返回封面文字合规问题清单（空列表表示通过）；永久拦截省略号截断，国内默认拦截高危限流词/币面符号。"""
    issues: List[str] = []
    for txt in texts:
        if not txt:
            continue
        if COVER_ELLIPSIS_RE.search(txt):
            issues.append(
                f"封面文字包含省略号截断（严禁机械截断与 `…` / `...`），请语义提炼为完整短句: {txt!r}"
            )
    if allow_web3:
        return issues
    for txt in texts:
        if not txt:
            continue
        m = COVER_FORBIDDEN_TEXT_RE.search(txt)
        if m:
            issues.append(
                f"封面文字包含高危限流词/符号 '{m.group(0)}'（国内平台防 OCR 限流默认拦截，海外/特例可传 --allow-web3 放行），"
                f"请改用「经济学」「商业真相」「比奇堡故事」「知识小实验」等纯中文生活化表达: {txt!r}"
            )
    return issues


def assert_cover_text_compliant(*texts: str, allow_web3: bool = False) -> None:
    """校验封面文字合规性，不通过则抛出 ValueError。"""
    issues = check_cover_text_issues(*texts, allow_web3=allow_web3)
    if issues:
        raise ValueError(issues[0])


def check_cover_hook_warnings(*texts: str) -> List[str]:
    """检查封面大字是否退化为抽象概念死词（返回告警列表，不阻断合法短句）。"""
    joined = " / ".join(str(t or "").strip() for t in texts if str(t or "").strip())
    warnings: List[str] = []
    for bad in STYLE1_ABSTRACT_DEAD_WORDS:
        if bad in joined:
            warnings.append(
                f"封面包含抽象概念/占位词 {bad!r}，建议改写为「动作/前提 + 反常识后果」短句"
            )
    return warnings


#: 双安全区母版居中无损裁切几何常量
DUAL_SAFE_ZONES: Dict[str, Dict[str, Any]] = {
    "9:16": {
        "canvas": (1080, 1920),
        "safe_ratio": "3:4",
        "safe_box": (0, 240, 1080, 1680),
        "crop_filename": "cover_3_4.png",
        "qa_filename": "qa_vertical_safezone.png",
    },
    "16:9": {
        "canvas": (1920, 1080),
        "safe_ratio": "4:3",
        "safe_box": (240, 0, 1680, 1080),
        "crop_filename": "cover_4_3.png",
        "qa_filename": "qa_horizontal_safezone.png",
    },
    "3:4": {
        "canvas": (1080, 1440),
        "safe_ratio": "3:4",
        "safe_box": (0, 0, 1080, 1440),
        "crop_filename": "cover_3_4.png",
        "qa_filename": "qa_3_4_safezone.png",
    },
}

REQUIRED_COVER_SPECS: Tuple[Dict[str, Any], ...] = (
    {
        "key": "cover_9_16",
        "filename": "cover_9_16.png",
        "meta_key": "vertical_9_16",
        "dimensions": [1080, 1920],
        "ratio": "9:16",
        "compat_ratio": "3:4",
        "safe_box": [0, 240, 1080, 1680],
        "rule_missing": "DELIVERABLE_COVER_9_16_MISSING",
        "label": "9:16 竖版双安全区封面（兼容 3:4）",
        "manifest_desc": "竖版双安全区母版 (9:16 居中兼容 3:4)",
        "legacy_filenames": ["cover_3_4.png"],
    },
    {
        "key": "cover_16_9",
        "filename": "cover_16_9.png",
        "meta_key": "landscape_16_9",
        "dimensions": [1920, 1080],
        "ratio": "16:9",
        "compat_ratio": "4:3",
        "safe_box": [240, 0, 1680, 1080],
        "rule_missing": "DELIVERABLE_COVER_16_9_MISSING",
        "label": "16:9 横版双安全区封面（兼容 4:3）",
        "manifest_desc": "横版双安全区母版 (16:9 居中兼容 4:3)",
        "legacy_filenames": [],
    },
)

REQUIRED_COVER_FILENAMES: Tuple[str, ...] = tuple(s["filename"] for s in REQUIRED_COVER_SPECS)


def audit_cover_presence(out_dir: str | Path, *, allow_legacy: bool = False) -> Dict[str, Any]:
    """封面落盘存在性检查。"""
    base = Path(out_dir)
    missing_errors: List[Dict[str, str]] = []
    files: Dict[str, bool] = {}
    for spec in REQUIRED_COVER_SPECS:
        fname = spec["filename"]
        exists = (base / fname).exists()
        if not exists and allow_legacy:
            for legacy in spec.get("legacy_filenames") or ():
                if (base / legacy).exists():
                    exists = True
                    break
        files[fname] = exists
        if not exists:
            missing_errors.append({
                "rule": spec["rule_missing"],
                "message": f"缺失 {spec['label']} ({fname})",
            })
    return {
        "covers_ready": all(files.values()),
        "files": files,
        "missing_errors": missing_errors,
    }

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
auto_heal_linter.py - 工业级反 AI 腔调自动质检与自愈闭环引擎
集成统计学方差分析、AI 废话词识别与自动断句重构，实现「检测 -> 打分 -> 自动微调自愈」全闭环。
"""

import os
import sys
import re
import json
import math
import argparse
from pathlib import Path

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# 停用词（**单字**集合，仅用于分句层面的字符过滤）
STOP_WORDS = set("的了是在我就你都他也不她它们这那有和与或但如果"
                 "虽然但是而且因为所以可以已经还是就是只是可能应该"
                 "一个没有什么没很也又再从上中下前后左右里外")

# 从单一事实源 (外部写作技能优先，本地 scripts/config 兼容兜底) 引入 AI 机械套话词库
CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"
TOOLS_DIR = Path(__file__).resolve().parent.parent / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))
try:
    from _env_loader import load_repo_env  # noqa: E402
    load_repo_env(CONFIG_DIR.parent.parent)
except Exception:
    pass
_BSW_COMPLIANCE_DIR = (
    Path(
        os.environ.get("BIQIAOBAO_SCRIPT_WRITER_DIR")
        or str(Path.home() / ".agents" / "skills" / "biqiaobao-script-writer")
    ).expanduser()
    / "scripts"
    / "compliance"
)
sys.path.insert(0, str(CONFIG_DIR))
if _BSW_COMPLIANCE_DIR.is_dir():
    sys.path.insert(0, str(_BSW_COMPLIANCE_DIR))

try:
    from compliance_rules import AI_BUZZWORDS_MAP, ENGINE as RULE_ENGINE, RULES
except ImportError as _ex:
    AI_BUZZWORDS_MAP = {}
    RULES = None
    RULE_ENGINE = None
    _fallback_rules = CONFIG_DIR / "lint_rules.example.json"
    try:
        if _fallback_rules.is_file():
            _fb = json.loads(_fallback_rules.read_text(encoding="utf-8"))
            AI_BUZZWORDS_MAP = dict(_fb.get("ai_buzzwords") or {})
            print(
                f"ℹ️ [auto_heal_linter] 未检测到外部规则库，已加载本地默认套话规则 "
                f"({len(AI_BUZZWORDS_MAP)} 条)",
                file=sys.stderr,
            )
        else:
            print(f"⚠️ [auto_heal_linter] 外部规则库缺失且无本地默认规则: {_ex}", file=sys.stderr)
    except (OSError, ValueError) as _fb_exc:
        print(f"⚠️ [auto_heal_linter] 本地默认规则读取失败: {_fb_exc}", file=sys.stderr)


# ---------------------------------------------------------------------------
# 反 AI 味门禁阈值：唯一事实源 scripts/config/anti_ai_thresholds.json
# 2026-10-16 起本文件不得再硬编码阈值（统一由此 SSOT 驱动 gatekeeper 与本模块）。
# ---------------------------------------------------------------------------
_THRESHOLDS_PATH = CONFIG_DIR / "anti_ai_thresholds.json"


def _load_anti_ai_thresholds(path: Path = _THRESHOLDS_PATH) -> dict:
    """一次性读取阈值 SSOT，返回展平后的字典。失败时回退到与历史门禁行为一致的默认值。"""
    flat = {
        "cv_min": 0.35, "ttr_min": 0.65, "buzzword_max": 0,
        "sl_golden_min": 8, "sl_golden_max": 15,
        "sl_transition_max": 24, "sl_hard_max": 25, "sl_force_split_at": 28,
        "line_recommend_min": 10, "line_recommend_max": 28,
        "line_hard_min": 3, "line_hard_max": 40,
        "script_warn_min": 220, "script_warn_max": 650,
        "script_hard_min": 60, "script_hard_max": 720,
        "script_recommend_min": 240, "script_recommend_max": 600,
    }
    try:
        with open(path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        gate = cfg.get("gate", {})
        s_len = cfg.get("sentence_length", {})
        s_lines = cfg.get("line_count", {})
        s_script = cfg.get("script_length", {})
        if isinstance(gate.get("cv_min"), (int, float)):
            flat["cv_min"] = gate["cv_min"]
        if isinstance(gate.get("ttr_min"), (int, float)):
            flat["ttr_min"] = gate["ttr_min"]
        if isinstance(gate.get("buzzword_max"), (int, float)):
            flat["buzzword_max"] = gate["buzzword_max"]
        for src, dst in (("golden_min", "sl_golden_min"), ("golden_max", "sl_golden_max"),
                         ("transition_max", "sl_transition_max"), ("hard_max", "sl_hard_max"),
                         ("force_split_at", "sl_force_split_at")):
            if isinstance(s_len.get(src), (int, float)):
                flat[dst] = s_len[src]
        for src, dst in (("recommend_min", "line_recommend_min"),
                         ("recommend_max", "line_recommend_max"),
                         ("hard_min", "line_hard_min"), ("hard_max", "line_hard_max")):
            if isinstance(s_lines.get(src), (int, float)):
                flat[dst] = s_lines[src]
        for src, dst in (("warn_min", "script_warn_min"), ("warn_max", "script_warn_max"),
                         ("hard_min", "script_hard_min"), ("hard_max", "script_hard_max"),
                         ("recommend_min", "script_recommend_min"),
                         ("recommend_max", "script_recommend_max")):
            if isinstance(s_script.get(src), (int, float)):
                flat[dst] = s_script[src]
        return flat
    except Exception as _ex:                                    # noqa: BLE001
        print(f"⚠️ [auto_heal_linter] 阈值 SSOT 加载失败 {path}: {_ex!r} —— 回退内置默认值",
              file=sys.stderr)
        return flat


GATE_TH = _load_anti_ai_thresholds()

#: 口播文案总字数与分句数区间（由同一 SSOT 派生，供 gatekeeper 复用）
SCRIPT_LEN = {
    "warn_min": GATE_TH["script_warn_min"], "warn_max": GATE_TH["script_warn_max"],
    "hard_min": GATE_TH["script_hard_min"], "hard_max": GATE_TH["script_hard_max"],
    "recommend_min": GATE_TH["script_recommend_min"],
    "recommend_max": GATE_TH["script_recommend_max"],
}
LINE_LEN = {
    "recommend_min": GATE_TH["line_recommend_min"],
    "recommend_max": GATE_TH["line_recommend_max"],
    "hard_min": GATE_TH["line_hard_min"],
    "hard_max": GATE_TH["line_hard_max"],
}

def count_chars(text: str) -> int:
    return len(re.findall(r'[\u4e00-\u9fff\u3400-\u4dbf]', text))

def calc_cv(values: list) -> float:
    if not values or len(values) < 2:
        return 0.0
    mean = sum(values) / len(values)
    if mean == 0:
        return 0.0
    variance = sum((x - mean) ** 2 for x in values) / len(values)
    std = math.sqrt(variance)
    return std / mean

def split_sentences(text: str) -> list:
    QUOTES = '\u0022\u201c\u201d\u201e\u201f\u2018\u2019\u300c\u300d\u300e\u300f'
    narrative = re.sub(rf'[{QUOTES}][^{QUOTES}]*[{QUOTES}]', '', text)
    segments = re.split(r'[，,。！？…\s\n]+', narrative)
    return [count_chars(seg) for seg in segments if count_chars(seg) >= 2]

def calc_ttr(text: str) -> float:
    QUOTES = '\u0022\u201c\u201d\u201e\u201f\u2018\u2019\u300c\u300d\u300e\u300f'
    narrative = re.sub(rf'[{QUOTES}][^{QUOTES}]*[{QUOTES}]', '', text)
    chars = re.findall(r'[\u4e00-\u9fff]', narrative)
    if len(chars) < 10:
        return 1.0
    bigrams = []
    for i in range(len(chars) - 1):
        w = chars[i] + chars[i + 1]
        # 修正：STOP_WORDS 全为**单字**，而 w 恒为**二字** bigram，
        # 原写法 `if w not in STOP_WORDS` 恒为 True，过滤分支永不执行（TTR 被系统性高估）。
        # 改为「只要 bigram 的任一字属于停用字即跳过」，让停用词表真正生效。
        if w[0] in STOP_WORDS or w[1] in STOP_WORDS:
            continue
        bigrams.append(w)
    return len(set(bigrams)) / len(bigrams) if bigrams else 1.0

def calc_burstiness(sent_lens: list) -> float:
    if len(sent_lens) < 2:
        return 0.0
    diffs = [abs(sent_lens[i] - sent_lens[i - 1]) for i in range(1, len(sent_lens))]
    return sum(diffs) / len(diffs)

def evaluate_metrics(text: str) -> dict:
    lengths = split_sentences(text)
    cv = calc_cv(lengths)
    ttr = calc_ttr(text)
    burst = calc_burstiness(lengths)

    # 检查 AI 词命中：优先走规则引擎（支持变体、词界、分级）
    found_buzzwords = []
    if RULE_ENGINE is not None:
        found_buzzwords = sorted({f.match for f in RULE_ENGINE.scan(text)
                                 if f.group == "style.ai.buzzwords" and not f.exempted_by})
    else:
        # 引擎不可用时的兼容路径（词表为空则不产生命中，但绝不静默假装通过）
        found_buzzwords = [bw for bw in AI_BUZZWORDS_MAP if bw in text]

    is_cv_pass = cv >= GATE_TH["cv_min"]
    is_ttr_pass = ttr >= GATE_TH["ttr_min"]
    is_buzz_pass = len(found_buzzwords) <= GATE_TH["buzzword_max"]
    overall_pass = is_cv_pass and is_ttr_pass and is_buzz_pass

    return {
        "cv": round(cv, 3),
        "ttr": round(ttr, 3),
        "burstiness": round(burst, 2),
        "found_buzzwords": found_buzzwords,
        "is_cv_pass": is_cv_pass,
        "is_ttr_pass": is_ttr_pass,
        "is_buzz_pass": is_buzz_pass,
        "overall_pass": overall_pass,
        "sentence_lengths": lengths
    }

def _rule_based_smooth_heal(text: str) -> str:
    """语法意群平滑启发式自愈：在保持句子语义完整的前提下切分气口，拉升方差并平替套话"""
    # 套话平替：优先走规则引擎（span 逆序替换，避免偏移串扰 + 白名单豁免 + 变体覆盖）
    if RULE_ENGINE is not None:
        healed, _applied = RULE_ENGINE.apply_heal(text)
    else:
        healed = text
        for bw, repl in AI_BUZZWORDS_MAP.items():
            clean_repl = repl.split("/")[0].strip() if "/" in repl else repl
            healed = healed.replace(bw, clean_repl)

    lines = [l.strip() for l in healed.split("\n") if l.strip()]
    reconstructed_lines = []

    # 常用逻辑转折与气口切分词（启发式，非违禁词；如需扩展改此处即可）
    BREATH_TOKENS = ["，但是", "，结果", "，其实", "，只要", "，就会", "，直接", "，千万", "，导致", "，说白了", "，反而"]
    
    for idx, line in enumerate(lines):
        # 移除行内多余句号，改用逗号连接
        cleaned = re.sub(r'([^\d])。', r'\1，', line)
        if cleaned.endswith("，"):
            cleaned = cleaned[:-1] + "。"
            
        # 超长行（>=28字）且含逗号时，按语法意群在语义自然转折处切分，而非粗暴砍断
        if len(cleaned) >= 28 and "，" in cleaned:
            split_done = False
            # 1. 优先在逻辑连词处断句
            for token in BREATH_TOKENS:
                if token in cleaned:
                    parts = cleaned.split(token, 1)
                    p1 = parts[0] + "，"
                    p2 = token.lstrip("，") + parts[1]
                    if len(p1) >= 6 and len(p2) >= 6:
                        reconstructed_lines.append(p1)
                        reconstructed_lines.append(p2)
                        split_done = True
                        break
                        
            if split_done:
                continue
                
            # 2. 次选靠近句子中点的逗号进行对称分句
            comma_indices = [m.start() for m in re.finditer(r'，', cleaned)]
            if comma_indices:
                mid_point = len(cleaned) / 2
                best_idx = min(comma_indices, key=lambda x: abs(x - mid_point))
                p1 = cleaned[:best_idx] + "，"
                p2 = cleaned[best_idx + 1:]
                if len(p1) >= 6 and len(p2) >= 6:
                    reconstructed_lines.append(p1)
                    reconstructed_lines.append(p2)
                    continue
                    
        reconstructed_lines.append(cleaned)
        
    return "\n".join(reconstructed_lines)

def auto_heal_text(text: str) -> str:
    """自动自愈：语法意群平滑断句自愈（语义级口语化重构由在场的 Agent 直接改稿，无内置 LLM 调用）"""
    metrics = evaluate_metrics(text)
    if metrics.get("overall_pass", False):
        return text

    return _rule_based_smooth_heal(text)


def process_file(file_path: str, auto_apply: bool = False):
    with open(file_path, "r", encoding="utf-8-sig") as f:
        original_text = f.read()
        
    before_eval = evaluate_metrics(original_text)
    
    print(f"📊 【质检文件】: {os.path.basename(file_path)}")
    print(f"   · 句长方差 (CV): {before_eval['cv']} {'✅ [PASS]' if before_eval['is_cv_pass'] else '❌ [FAIL - 节奏过于匀速]'}")
    print(f"   · 词汇多样性 (TTR): {before_eval['ttr']} {'✅ [PASS]' if before_eval['is_ttr_pass'] else '⚠️ [WARN]'}")
    print(f"   · 突发性 (Burstiness): {before_eval['burstiness']}")
    print(f"   · 命中 AI 机械词: {before_eval['found_buzzwords'] if before_eval['found_buzzwords'] else '无 (✅ 纯净)'}")
    
    if before_eval['overall_pass']:
        print("\n🎉 质检通过：该文本自然口语化良好，无机械 AI 腔调！")
        return original_text
        
    print("\n⚡ 触发自动自愈重构引擎 (Auto-Heal)...")
    healed_text = auto_heal_text(original_text)
    after_eval = evaluate_metrics(healed_text)
    
    print("\n📈 【自愈前后指标对比】")
    print(f"   · CV 句长方差 : {before_eval['cv']} ➔ {after_eval['cv']} ({'✅ 达标' if after_eval['is_cv_pass'] else '需进一步调整'})")
    print(f"   · AI 词残留   : {len(before_eval['found_buzzwords'])} 个 ➔ {len(after_eval['found_buzzwords'])} 个")
    
    if auto_apply:
        with open(file_path, "w", encoding="utf-8") as f:
            f.write(healed_text)
        print(f"💾 已将自愈后的纯净文本回写至: {file_path}")
        
    return healed_text

def main():
    parser = argparse.ArgumentParser(description="反 AI 腔调自动质检与自愈闭环引擎")
    parser.add_argument("file", help="待质检的文本/脚本文件路径")
    parser.add_argument("--fix", "-f", action="store_true", help="是否自动回写自愈后的文本")
    args = parser.parse_args()
    
    if not os.path.exists(args.file):
        print(f"❌ 文件不存在: {args.file}")
        sys.exit(1)
        
    process_file(args.file, args.fix)

if __name__ == "__main__":
    main()

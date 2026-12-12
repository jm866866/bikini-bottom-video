#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gatekeeper.py - 全工作区统一视频管线质量门禁（Quality Gate）仲裁引擎
支持 script / audio / storyboard / render 四大阶段的自动化门禁断言与自愈闭环。

退出码标准契约 (Exit Code Contract):
  0: PASS (门禁完全通过)
  1: AUTO_HEALED (已自动内环自愈并修正源文件)
  2: HARD_REJECT (硬性指标不达标，已输出结构化驳回清单)
  3: FATAL_BREAK (文件丢失或严重基础设施异常)
"""

import sys
import json
import re
import argparse
import os
from pathlib import Path

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# 引入项目配置、全局 SSOT 真身与质检模块
ROOT_DIR = Path(__file__).resolve().parent.parent.parent
CONFIG_DIR = ROOT_DIR / "scripts" / "config"
LINT_DIR = ROOT_DIR / "scripts" / "lint"
TOOLS_DIR = ROOT_DIR / "scripts" / "tools"
_GLOBAL_SKILLS_DIR = Path.home() / ".agents" / "skills"
_BSW_COMPLIANCE_DIR = (
    Path(os.environ.get("BIQIAOBAO_SCRIPT_WRITER_DIR") or str(_GLOBAL_SKILLS_DIR / "biqiaobao-script-writer"))
    / "scripts" / "compliance"
)
_SOCIAL_PKG_DIR = (
    Path(os.environ.get("SOCIAL_PUBLISH_PACK_SKILL_DIR") or os.environ.get("CN_SOCIAL_PACKAGE_SKILL_DIR") or str(_GLOBAL_SKILLS_DIR / "social-publish-pack"))
    / "scripts"
)

for _p in (TOOLS_DIR, LINT_DIR, CONFIG_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
try:
    from _env_loader import load_repo_env  # noqa: E402
    load_repo_env(ROOT_DIR)
except Exception:
    pass
# 全局真身优先插入队列最前（优先消费全局 SSOT，本地仅作兼容兜底）
for _gp in (_SOCIAL_PKG_DIR, _BSW_COMPLIANCE_DIR):
    if _gp.is_dir() and str(_gp) not in sys.path:
        sys.path.insert(0, str(_gp))

SEMANTIC_CATALOG_PATH = CONFIG_DIR / "assets_semantic_catalog.json"
_SEMANTIC_CATALOG_CACHE = {"loaded": False, "data": {}}


def _load_semantic_catalog_for_gate() -> dict:
    """加载视觉语义资产目录（Gate 3 图文对齐判据的唯一事实源）。

    目录缺失时返回空 dict，Gate 3 自动跳过语义校验（保持纯内存 mock 用例可用），
    绝不因缺目录把整个门禁打挂。
    """
    if _SEMANTIC_CATALOG_CACHE["loaded"]:
        return _SEMANTIC_CATALOG_CACHE["data"]
    data = {}
    try:
        if SEMANTIC_CATALOG_PATH.exists():
            with open(SEMANTIC_CATALOG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
    except (OSError, json.JSONDecodeError) as exc:   # noqa: BLE001
        print(f"⚠️ [gatekeeper] 语义资产目录读取失败，Gate 3 语义校验跳过: {exc}", file=sys.stderr)
        data = {}
    _SEMANTIC_CATALOG_CACHE["loaded"] = True
    _SEMANTIC_CATALOG_CACHE["data"] = data
    return data

try:
    from compliance_rules import FORBIDDEN_WORDS_MAP, AI_BUZZWORDS_MAP, ENGINE as RULE_ENGINE, RULES
except ImportError as _ex:
    # 规则库真身通常位于外部写作技能 biqiaobao-script-writer；未安装时回退到本地
    # 默认规则 scripts/config/lint_rules.example.json（而非空规则静默降级）。
    FORBIDDEN_WORDS_MAP = {}
    AI_BUZZWORDS_MAP = {}
    RULES = None
    RULE_ENGINE = None
    _fallback_rules = CONFIG_DIR / "lint_rules.example.json"
    try:
        if _fallback_rules.is_file():
            _fb = json.loads(_fallback_rules.read_text(encoding="utf-8"))
            FORBIDDEN_WORDS_MAP = dict(_fb.get("forbidden_words") or {})
            AI_BUZZWORDS_MAP = dict(_fb.get("ai_buzzwords") or {})
            print(
                f"ℹ️ [gatekeeper] 未检测到外部规则库，已加载本地默认规则 ({_fallback_rules.name})："
                f"{len(FORBIDDEN_WORDS_MAP)} 违禁词 / {len(AI_BUZZWORDS_MAP)} 套话",
                file=sys.stderr,
            )
        else:
            print(f"⚠️ [gatekeeper] 外部规则库缺失且无本地默认规则，风控扫描降级: {_ex}", file=sys.stderr)
    except (OSError, ValueError) as _fb_exc:
        print(f"⚠️ [gatekeeper] 本地默认规则读取失败，风控扫描降级: {_fb_exc}", file=sys.stderr)

try:
    from auto_heal_linter import evaluate_metrics, auto_heal_text, GATE_TH, SCRIPT_LEN, LINE_LEN
except ImportError:
    evaluate_metrics = None
    auto_heal_text = None
    GATE_TH = {"cv_min": 0.35, "ttr_min": 0.65,
               "sl_golden_min": 8, "sl_golden_max": 15,
               "sl_transition_max": 24, "sl_hard_max": 25, "sl_force_split_at": 28}
    SCRIPT_LEN = {"warn_min": 220, "warn_max": 650, "hard_min": 60, "hard_max": 720,
                  "recommend_min": 240, "recommend_max": 600}
    LINE_LEN = {"recommend_min": 10, "recommend_max": 28, "hard_min": 3, "hard_max": 40}

try:
    from acoustic_linter import analyze_loudness_ebur128, validate_audio_slices, get_audio_duration
except ImportError:
    analyze_loudness_ebur128 = None
    validate_audio_slices = None
    get_audio_duration = None

try:
    from social_package import (
        audit_social_package_file,
        KUAISHOU_DEFAULT_MAX_CHARS,
    )
except ImportError:
    audit_social_package_file = None
    KUAISHOU_DEFAULT_MAX_CHARS = 150

EXIT_PASS = 0
EXIT_AUTO_HEALED = 1
EXIT_HARD_REJECT = 2
EXIT_FATAL = 3

# ---------------------------------------------------------------------------
# Gate 1 追加规则：口播套话与节奏红线（2026-12-09）
# 这些模式在真实产线文案里反复出现，且风控词库管不到（它们不是「违禁词」，
# 而是「一眼 AI/营销号」的腔调），因此单独编码为可执行断言。
# ---------------------------------------------------------------------------

#: 开场第一句禁用的营销号开场白
SCRIPT_FORBIDDEN_OPENER_RE = re.compile(r"^\s*(今天给大家分享|你知道.{1,15}吗[？?]?$)")
#: 结尾禁用的引流话术（任意行命中即拦）
SCRIPT_FORBIDDEN_CLOSER_RE = re.compile(r"关注我了解更多")
#: AI 总结腔 / 鸡汤腔
SCRIPT_AI_CLICHE_RE = re.compile(r"(总而言之|简而言之|你值得更好的|相信只要你坚持)")
#: 「不是 A 而是 B」句式（同一篇 >= 3 次即告警，属于模板化反问腔）
SCRIPT_NEGATION_OVERUSE_RE = re.compile(r"不是.{1,12}(?:而是|是)")
SCRIPT_NEGATION_OVERUSE_MAX = 3

#: timeline.json 中代表「非真实语音边界」的时间轴来源（大小写不敏感）
ESTIMATED_TIMING_SOURCE_RE = re.compile(r"estimated|char_weight|fallback|heuristic", re.IGNORECASE)

# ---------------------------------------------------------------------------
# 授权/空投类题材的「自相矛盾 CTA」检测（2026-12-09）
# 讲授权/代扣/空投骗局的稿子，最危险的写法是让观众「停顿 N 秒后再点确认」——
# 这跟「别点」的全片主旨直接打架，观众照做就真的中招。
# 因此：题材命中 + 行内出现「停 N 秒再点确认」式 CTA + 同一行**没有**任何
# 条件/拒绝措辞 → 告警（warning，不阻断，交给人工复核）。
# ---------------------------------------------------------------------------

#: 触发题材锁定的关键词（授权 / 代扣 / 空投）
UNSAFE_APPROVAL_TOPIC_RE = re.compile(r"授权|代扣|空投")
#: 「停顿一下再点确认」式行动号召
UNSAFE_APPROVAL_CTA_RE = re.compile(r"停.{0,4}秒.{0,6}(?:再|后)点(?:确认|确定)")
#: 条件 / 拒绝 / 抉择措辞（同一行出现即视为安全的条件式表达）
CONDITIONAL_REFUSAL_RE = re.compile(r"决定|取消|拒绝|别点|不点|是否")


def _load_diagnostic_thresholds() -> dict:
    """读取 scripts/config/anti_ai_thresholds.json 的 diagnostic 段（节奏诊断参考线）。"""
    defaults = {"period_over_comma_max": 0.3}
    try:
        with open(CONFIG_DIR / "anti_ai_thresholds.json", "r", encoding="utf-8") as f:
            cfg = json.load(f)
        diag = cfg.get("diagnostic") or {}
        if isinstance(diag.get("period_over_comma_max"), (int, float)):
            defaults["period_over_comma_max"] = float(diag["period_over_comma_max"])
    except (OSError, ValueError) as exc:                        # noqa: BLE001
        print(f"⚠️ [gatekeeper] 诊断阈值读取失败，回退默认值 {defaults}: {exc}", file=sys.stderr)
    return defaults


_DIAGNOSTIC_TH = _load_diagnostic_thresholds()


def _count_internal_periods(lines) -> int:
    """统计「句中」句号数：行尾收尾的句号不算，只算把一句话硬拆成多句的句号。"""
    total = 0
    for line in lines:
        stripped = line.rstrip()
        body = stripped[:-1] if stripped.endswith("。") else stripped
        total += body.count("。")
    return total


def validate_timeline_timing_source(timeline_path, allow_estimated: bool = False) -> list:
    """校验 timeline.json 的 timingSource 是否全部来自真实语音边界。

    估算式时间轴（字数权重 / 启发式 / 兜底分支）会让整条声画卡点错位，
    一旦混进产线，成片的字幕与配音会整体漂移且无人察觉。

    Args:
        timeline_path: timeline.json 路径（可为 str / Path）。
        allow_estimated: True 时放行估算来源（仅用于调试与历史素材回放）。

    Returns:
        违规条目列表（每项含 rule/message），空列表表示合规。
    """
    from pathlib import Path as _Path

    path = _Path(timeline_path)
    if not path.is_file():
        return [{
            "rule": "AUDIO_TIMELINE_UNREADABLE",
            "message": f"timeline.json 不存在: {path}",
            "fix_suggestion": "先运行 scripts/tools/auto_align_and_slice.py 产出真实对齐的 timeline.json",
        }]
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        return [{
            "rule": "AUDIO_TIMELINE_UNREADABLE",
            "message": f"timeline.json 解析失败: {exc}",
            "fix_suggestion": "重新生成 timeline.json，确认是合法 UTF-8 JSON",
        }]

    scenes = raw.get("scenes") if isinstance(raw, dict) else raw
    if not isinstance(scenes, list):
        return []

    if allow_estimated:
        return []

    offenders = []
    for pos, scene in enumerate(scenes, start=1):
        if not isinstance(scene, dict):
            continue
        src = str(scene.get("timingSource") or "").strip()
        if src and ESTIMATED_TIMING_SOURCE_RE.search(src):
            sid = scene.get("id") or scene.get("index") or pos
            offenders.append((sid, src))

    if not offenders:
        return []
    return [{
        "rule": "AUDIO_ESTIMATED_TIMING_FORBIDDEN",
        "message": (
            f"timeline 含 {len(offenders)} 个估算式时间轴来源（严禁用于出片）："
            + ", ".join(f"[{sid}]={src}" for sid, src in offenders[:8])
        ),
        "fix_suggestion": (
            "重跑 auto_align_and_slice.py 并确保 Faster-Whisper / Colab Qwen3 SRT 分支可用；"
            "确需调试历史估算素材时显式传 --allow-estimated-timing"
        ),
        "offenders": [{"scene": sid, "timingSource": src} for sid, src in offenders],
    }]


def _looks_like_timeline_json(path) -> bool:
    """判断一个 .json 是否为 timeline.json 结构（数组或 {"scenes": [...]}）。"""
    try:
        if Path(path).suffix.lower() != ".json":
            return False
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    if isinstance(data, list):
        return bool(data) and all(isinstance(row, dict) for row in data)
    if isinstance(data, dict):
        return isinstance(data.get("scenes"), list)
    return False


class QualityGatekeeper:
    def __init__(self, stage: str, target_file: str, ref_file: str = None, auto_heal: bool = True,
                 platform: str = None, extra_rules: list = None, disabled_whitelists: list = None,
                 healed_output_path: str = None, allow_web3: bool = False,
                 kuaishou_max_chars: int = KUAISHOU_DEFAULT_MAX_CHARS,
                 allow_estimated_timing: bool = False):
        self.stage = stage
        self.target_path = Path(target_file).resolve() if target_file else None
        self.ref_path = Path(ref_file).resolve() if ref_file else None
        self.auto_heal = auto_heal
        # 2026-10-31：自愈产物落点。None（默认）= 就地回写 target_file（对可写草稿的
        # 既有契约，CLI 体检个人稿件行为不变）；传入路径 = 只写副本、原稿一字不动。
        # 生产调用方对 raw/ 只读投递箱必须传副本路径，严禁原地回写违反「raw/ 绝对只读」规范。
        self.healed_output_path = healed_output_path
        self.platform = platform
        self.allow_web3 = allow_web3
        self.allow_estimated_timing = allow_estimated_timing
        self.kuaishou_max_chars = kuaishou_max_chars
        self.extra_rules = list(extra_rules or [])
        self.errors = []
        self.warnings = []
        self.healed_actions = []
        self.metrics_summary = {}
        # 规则引擎：支持动态注入规则与禁用指定白名单（热扩容，无需改源码）
        if RULE_ENGINE is not None and (extra_rules or disabled_whitelists):
            try:
                from lint_rules_loader import RuleEngine as _RE
                self.rule_engine = _RE(RULES, extra_rules=extra_rules,
                                       disabled_whitelists=disabled_whitelists)
            except Exception:                       # noqa: BLE001
                self.rule_engine = RULE_ENGINE
        else:
            self.rule_engine = RULE_ENGINE

    def _audit_script_cliches(self, raw_content: str, lines: list) -> None:
        """Gate 1 追加：营销号开场/引流结尾/AI 总结腔（error）+ 模板化句式与句号密度（warning）。

        与风控词库互补：风控管「不能说的词」，这里管「说了就露馅的腔调」。
        """
        # 1) 开场白：查**第一句真正会被念出来的话**。
        # 2026-12-09：原实现取 `raw_content.split("\n", 1)[0]`（物理首行），
        # 只要文稿首行是空行或 `# 标题` 注释，营销号开场白就整条漏检 —— 这是可直接
        # 绕过红线的假绿。改用已过滤空行/注释的 `lines`（口播层第一句）。
        first_line = lines[0] if lines else ""
        m_opener = SCRIPT_FORBIDDEN_OPENER_RE.match(first_line)
        if m_opener:
            self.errors.append({
                "rule": "SCRIPT_FORBIDDEN_OPENER",
                "message": f"开篇第一句命中营销号套话: {m_opener.group(0).strip()!r}",
                "fix_suggestion": "换成具体冲突或反常识钩子（例：先抛结果、再抛代价），不要用「今天给大家分享 / 你知道…吗」",
            })

        # 2) 引流结尾：任意行命中即拦
        closer_hits = [l for l in lines if SCRIPT_FORBIDDEN_CLOSER_RE.search(l)]
        if closer_hits:
            self.errors.append({
                "rule": "SCRIPT_FORBIDDEN_CLOSER",
                "message": f"命中引流话术「关注我了解更多」（共 {len(closer_hits)} 行）: {closer_hits[0][:30]!r}",
                "fix_suggestion": "结尾给可执行的一句话动作（例：核对中间字符），不要用关注/点赞/收藏类引流话术",
            })

        # 3) AI 总结腔 / 鸡汤腔
        cliche_hits = sorted({m.group(0) for m in SCRIPT_AI_CLICHE_RE.finditer(raw_content)})
        if cliche_hits:
            self.errors.append({
                "rule": "SCRIPT_AI_CLICHE_PATTERN",
                "message": f"命中 AI 总结腔/鸡汤腔套话: {', '.join(cliche_hits)}",
                "fix_suggestion": "直接说结论（例：把「总而言之」换成「说白了」或干脆删掉过渡句）",
            })

        # 4) 「不是 A 而是 B」模板腔：同一篇 >= 3 次才告警
        negation_count = len(SCRIPT_NEGATION_OVERUSE_RE.findall(raw_content))
        self.metrics_summary["negation_pattern_count"] = negation_count
        if negation_count >= SCRIPT_NEGATION_OVERUSE_MAX:
            self.warnings.append(
                f"「不是…而是/是…」句式出现 {negation_count} 次（>= {SCRIPT_NEGATION_OVERUSE_MAX}），"
                "模板化反问腔偏重，建议换一种转折写法"
            )

        # 5) 句中句号密度：>= 5 行才判定，句号把一句话硬拆碎是典型 AI 排版习惯
        if len(lines) >= 5:
            commas = raw_content.count("，")
            internal_periods = _count_internal_periods(lines)
            limit = _DIAGNOSTIC_TH["period_over_comma_max"]
            # 逗号为 0 而句中句号 > 0 时比值为无穷大，同样远超参考线，必须告警
            if commas:
                ratio = internal_periods / commas
                self.metrics_summary["period_over_comma"] = round(ratio, 3)
                over = ratio > limit
            else:
                ratio = None
                self.metrics_summary["period_over_comma"] = None
                over = internal_periods > 0
            if over:
                detail = (
                    f"{ratio:.2f} 超过参考线 {limit}（句号 {internal_periods} / 逗号 {commas}）"
                    if ratio is not None
                    else f"句中句号 {internal_periods} 个而逗号为 0（比值无穷大，参考线 {limit}）"
                )
                self.warnings.append(
                    f"句中句号/逗号比 {detail}，句子被句号切得过碎，建议改用逗号连接、只在段末用句号"
                )

    def _audit_unsafe_approval_cta(self, raw_content: str, lines: list) -> None:
        """授权/代扣/空投题材的「停 N 秒再点确认」自相矛盾 CTA 告警。

        只在题材关键词命中时才判定，避免误伤普通「停顿一下再点确认」的正面指引；
        且同行必须没有任何条件/拒绝措辞（「决定」「取消」「是否」等），
        否则那是「先判断再决定点不点」的条件式表述，属于安全写法。
        """
        if not UNSAFE_APPROVAL_TOPIC_RE.search(raw_content):
            return
        hits = []
        for lno, line in enumerate(lines, start=1):
            if UNSAFE_APPROVAL_CTA_RE.search(line) and not CONDITIONAL_REFUSAL_RE.search(line):
                hits.append((lno, line))
        if not hits:
            return
        self.metrics_summary["unsafe_approval_cta_count"] = len(hits)
        first_no, first_text = hits[0]
        self.warnings.append(
            f"[SCRIPT_UNSAFE_APPROVAL_CTA] 第 {first_no} 行出现「停顿后再点确认」式行动号召，"
            f"但全片正在讲授权/代扣/空投骗局（同一行也没有「决定/取消/拒绝/别点/不点/是否」等条件或拒绝措辞）"
            f"，观众照做会真的中招: {first_text[:40]!r}（共 {len(hits)} 行）"
        )

    def audit_script(self) -> int:
        """Gate 1: 文案与叙事层门禁"""
        if not self.target_path.exists():
            self.errors.append({"rule": "FILE_EXISTENCE", "message": f"文案文件不存在: {self.target_path}"})
            return EXIT_FATAL
            
        with open(self.target_path, "r", encoding="utf-8-sig") as f:
            raw_content = f.read()

        # 过滤注释与空行
        lines = [l.strip() for l in raw_content.split("\n") if l.strip() and not l.strip().startswith("#")]
        if not lines:
            self.errors.append({"rule": "EMPTY_SCRIPT", "message": "文案内容为空或仅包含注释"})
            return EXIT_HARD_REJECT

        line_count = len(lines)
        total_chars = sum(len(l) for l in lines)
        estimated_sec = round(total_chars / 5.2, 1)

        self.metrics_summary = {
            "line_count": line_count,
            "total_chars": total_chars,
            "estimated_sec": estimated_sec
        }

        # 0. 口播套话与模板腔红线（2026-12-09 追加，见模块顶部常量说明）
        self._audit_script_cliches(raw_content, lines)
        self._audit_unsafe_approval_cta(raw_content, lines)

        # 1. 结构与时长指标（阈值取自 SSOT: scripts/config/anti_ai_thresholds.json，兼容短快档与深度档）
        if line_count < LINE_LEN["recommend_min"] or line_count > LINE_LEN["recommend_max"]:
            if line_count < LINE_LEN["hard_min"] or line_count > LINE_LEN["hard_max"]:
                self.errors.append({
                    "rule": "SCRIPT_LINE_COUNT_OUT_OF_BOUNDS",
                    "message": f"文案分句数 ({line_count} 句) 严重失衡 (极限范围 {LINE_LEN['hard_min']}~{LINE_LEN['hard_max']} 句，推荐 {LINE_LEN['recommend_min']}~{LINE_LEN['recommend_max']} 句)",
                    "fix_suggestion": "精简或拆分台词，确保一行一句"
                })
            else:
                self.warnings.append(f"文案分句数 ({line_count} 句) 偏离推荐区间 ({LINE_LEN['recommend_min']}~{LINE_LEN['recommend_max']} 句)，请确认预期时长节奏")
            
        if total_chars < SCRIPT_LEN["warn_min"] or total_chars > SCRIPT_LEN["warn_max"]:
            if total_chars < SCRIPT_LEN["hard_min"] or total_chars > SCRIPT_LEN["hard_max"]:
                self.errors.append({
                    "rule": "SCRIPT_TOTAL_CHARS_OUT_OF_BOUNDS",
                    "message": f"文案总字数 ({total_chars} 字, 预估 {estimated_sec}s) 严重超限 (极限范围 {SCRIPT_LEN['hard_min']}~{SCRIPT_LEN['hard_max']} 字，推荐 {SCRIPT_LEN['recommend_min']}~{SCRIPT_LEN['recommend_max']} 字)",
                    "fix_suggestion": f"短视频建议控制在 {SCRIPT_LEN['recommend_min']}~{SCRIPT_LEN['recommend_max']} 字区间"
                })
            else:
                self.warnings.append(f"文案总字数 ({total_chars} 字, 预估 {estimated_sec}s) 偏离推荐标准 ({SCRIPT_LEN['recommend_min']}~{SCRIPT_LEN['recommend_max']} 字)")

        # 2. 单句长度梯度检查（阈值取自 SSOT: scripts/config/anti_ai_thresholds.json）
        long_lines = [(idx + 1, l) for idx, l in enumerate(lines) if len(l) >= GATE_TH["sl_hard_max"]]
        if long_lines:
            for lno, text_chunk in long_lines:
                if len(text_chunk) > GATE_TH["sl_force_split_at"]:
                    self.warnings.append(f"第 {lno} 行长度达 {len(text_chunk)} 字（超过 {GATE_TH['sl_force_split_at']} 字极限线），极易导致口播卡点过载，建议用逗号切分: '{text_chunk[:15]}...'")
                else:
                    self.warnings.append(f"第 {lno} 行长度达 {len(text_chunk)} 字（进入 {GATE_TH['sl_hard_max']}~{GATE_TH['sl_force_split_at']} 字警戒区），建议确认声画卡点节奏: '{text_chunk[:15]}...'")

        # 3. 风控扫描（引擎驱动：动作模式正则 + 分级 + 上下文白名单豁免；
        #    外部规则库未安装时自动回退到本地 scripts/config/lint_rules.example.json 词表扫描）
        risk_findings = []
        if self.rule_engine is not None:
            risk_findings = self.rule_engine.scan(raw_content, platform=self.platform)
            blocking = [f for f in risk_findings if f.is_blocking]
            if blocking:
                self.errors.append({
                    "rule": "FORBIDDEN_COMPLIANCE_WORDS",
                    "message": "命中风控规则: " + ", ".join(
                        f"{f.match}({f.severity})" for f in blocking),
                    "findings": [f.to_dict() for f in blocking],
                    "fix_suggestion": "参见规则库对应 replacement（保意平替）"
                })
            for f in risk_findings:
                if f.exempted_by:
                    self.warnings.append(
                        f"已豁免 {f.severity} 级命中「{f.match}」（白名单 {f.exempted_by}）@ L{f.line}")
                elif not f.is_blocking:
                    tip = f"，建议平替为「{f.replacement}」" if f.replacement else ""
                    self.warnings.append(
                        f"{f.severity} 级命中「{f.match}」（{f.title}）@ L{f.line}{tip}")
            exempted = [f for f in risk_findings if f.exempted_by]
            self.metrics_summary["risk_exempted"] = len(exempted)
            self.metrics_summary["risk_total"] = len(risk_findings)
        elif FORBIDDEN_WORDS_MAP or self.extra_rules:
            self.warnings.append(
                "未检测到外部完整风控引擎，已使用本地基础规则 (scripts/config/lint_rules.example.json) 扫描"
            )
            fallback_hits = []
            raw_lines = raw_content.splitlines()
            for lno, raw_line in enumerate(raw_lines, start=1):
                for bw, rw in FORBIDDEN_WORDS_MAP.items():
                    if bw and bw in raw_line:
                        fallback_hits.append({
                            "rule_id": f"fallback.{bw}",
                            "title": bw,
                            "severity": "critical",
                            "match": bw,
                            "line": lno,
                            "replacement": rw,
                        })
                for er in self.extra_rules:
                    pat = str(er.get("pattern") or "")
                    if pat and re.search(pat, raw_line):
                        fallback_hits.append({
                            "rule_id": str(er.get("id") or f"extra.{pat}"),
                            "title": str(er.get("title") or pat),
                            "severity": str(er.get("severity") or "critical"),
                            "match": pat,
                            "line": lno,
                            "replacement": str(er.get("replacement") or ""),
                        })
            if fallback_hits:
                self.errors.append({
                    "rule": "FORBIDDEN_COMPLIANCE_WORDS",
                    "message": "命中本地风控规则: " + ", ".join(
                        f"{h['match']}({h['severity']})" for h in fallback_hits),
                    "findings": fallback_hits,
                    "fix_suggestion": "参见 scripts/config/lint_rules.example.json 对应替换建议（保意平替）",
                })
            self.metrics_summary["risk_exempted"] = 0
            self.metrics_summary["risk_total"] = len(fallback_hits)
        else:
            # 外部规则引擎与本地默认词表均不可用：显式报错，禁止静默空规则放行
            self.errors.append({
                "rule": "RISK_ENGINE_UNAVAILABLE",
                "message": "风控规则引擎与本地默认规则均不可用，风控扫描未执行（结论不得作为通过依据）",
                "fix_suggestion": "检查 scripts/config/lint_rules.example.json 或外部写作规则库配置"
            })

        # 4. 反 AI 统计学指标
        metrics = evaluate_metrics(raw_content) if evaluate_metrics else {}
        buzzwords = metrics.get("found_buzzwords", [])
        if self.rule_engine is not None:
            # evaluate_metrics 的词表已外置；此处补一轮引擎扫描，让指标与规则库口径一致
            buzzwords = sorted({f.match for f in risk_findings
                                if f.group == "style.ai.buzzwords"})
        self.metrics_summary.update({
            "cv": metrics.get("cv", 0.0),
            "ttr": metrics.get("ttr", 0.0),
            "found_buzzwords": buzzwords if self.rule_engine is not None
            else metrics.get("found_buzzwords", [])
        })

        if metrics and not metrics.get("is_cv_pass", True):
            self.errors.append({
                "rule": "ANTI_AI_CV_VARIANCE_FAIL",
                "message": f"句长方差 (CV={metrics.get('cv')}) 低于 {GATE_TH['cv_min']}，语速与节奏过于机械匀速",
                "fix_suggestion": "采用长短句交替，增加短句断句"
            })

        # TTR 词汇多样性：文档 (AGENTS.md Gate 1 / content-producer.md) 声明 TTR >= 0.65 为
        # Gate 1 断言项，auto_heal_linter.overall_pass 亦已纳入；此前 gatekeeper 缺此规则，
        # 导致 TTR 极低的稿件仍可通过 Gate 1（2026-10-16 实测 TTR=0.077 未产生任何 error）。
        if metrics and not metrics.get("is_ttr_pass", True):
            self.errors.append({
                "rule": "ANTI_AI_TTR_DIVERSITY_FAIL",
                "message": f"词汇多样性 (TTR={metrics.get('ttr')}) 低于 {GATE_TH['ttr_min']}，用词重复度过高",
                "fix_suggestion": "替换高频复用词，增加同义表达与具体名词"
            })

        if self.rule_engine is not None:
            if self.metrics_summary["found_buzzwords"]:
                self.errors.append({
                    "rule": "ANTI_AI_BUZZWORDS_FAIL",
                    "message": f"发现 AI 机械套话: {self.metrics_summary['found_buzzwords']}",
                    "fix_suggestion": "替换为生动口语"
                })
        elif metrics and not metrics.get("is_buzz_pass", True):
            self.errors.append({
                "rule": "ANTI_AI_BUZZWORDS_FAIL",
                "message": f"发现 AI 机械套话: {metrics.get('found_buzzwords')}",
                "fix_suggestion": "替换为生动口语"
            })

        # 5. 内环自愈尝试（仅改写 action=heal 且未被白名单豁免的命中）
        if self.errors and self.auto_heal:
            healed = raw_content
            if self.rule_engine is not None:
                healed, _applied = self.rule_engine.apply_heal(healed)
                if _applied:
                    self.healed_actions.append(
                        "风控保意平替 %d 处：%s" % (len(_applied),
                                              ", ".join(sorted({f.match for f in _applied}))))
            else:
                # 引擎不可用时的旧版兼容路径（词表为空则不产生改写）
                for bw, rw in FORBIDDEN_WORDS_MAP.items():
                    if bw in healed:
                        clean_rw = rw.split("/")[0].strip() if "/" in rw else rw
                        healed = healed.replace(bw, clean_rw)
            # 替换 AI 词并重构长短句
            if auto_heal_text:
                healed = auto_heal_text(healed)

            new_metrics = evaluate_metrics(healed) if evaluate_metrics else {}
            if self.rule_engine is not None:
                still_blocking = [f for f in self.rule_engine.scan(healed, platform=self.platform)
                                  if f.is_blocking]
                clean_now = not still_blocking
            else:
                clean_now = not [w for w in FORBIDDEN_WORDS_MAP.keys() if w in healed]

            # 2026-12-09：套话类规则大多没有平替词（开场白/引流结尾/鸡汤腔），
            # 自愈引擎改不掉它们。若不复核，errors.clear() 会把这类硬伤一并洗白，
            # 产出「AUTO_HEALED 但开场还是『今天给大家分享』」的假通过。
            kept_errors = list(self.errors)
            kept_warnings = list(self.warnings)
            self.errors = []
            self.warnings = []
            healed_lines = [l.strip() for l in healed.split("\n")
                            if l.strip() and not l.strip().startswith("#")]
            self._audit_script_cliches(healed, healed_lines)
            cliche_still_present = bool(self.errors)
            self.errors = kept_errors
            self.warnings = kept_warnings

            if new_metrics.get("overall_pass", True) and clean_now and not cliche_still_present:
                if self.healed_output_path:
                    # 2026-10-31：生产管线模式——自愈产物写副本，原稿（可能位于
                    # raw/ 只读投递箱）一字不动，下游渲染统一消费副本。
                    out_target = Path(self.healed_output_path)
                    out_target.parent.mkdir(parents=True, exist_ok=True)
                    with open(out_target, "w", encoding="utf-8") as f:
                        f.write(healed)
                    self.healed_actions.append(
                        f"自愈产物已写入副本: {out_target}（原稿未改动，符合 raw/ 只读规范）")
                else:
                    with open(self.target_path, "w", encoding="utf-8") as f:
                        f.write(healed)
                if not self.healed_actions:
                    self.healed_actions.append("已自动完成风控平替与反 AI 节奏自愈重构")
                self.errors.clear()
                return EXIT_AUTO_HEALED

        return EXIT_HARD_REJECT if self.errors else EXIT_PASS

    def _audit_timeline_timing(self) -> None:
        """定位并校验 timeline.json 的 timingSource（见 validate_timeline_timing_source）。"""
        candidates = []
        if _looks_like_timeline_json(self.target_path):
            candidates.append(self.target_path)
        else:
            sibling = self.target_path / "timeline.json" if self.target_path.is_dir() else self.target_path.parent / "timeline.json"
            if sibling.is_file():
                candidates.append(sibling)
        if self.ref_path and self.ref_path.is_file() and _looks_like_timeline_json(self.ref_path):
            candidates.append(self.ref_path)

        for cand in candidates:
            for finding in validate_timeline_timing_source(
                cand, allow_estimated=self.allow_estimated_timing
            ):
                self.errors.append(finding)
            if candidates:
                self.metrics_summary["timeline_checked"] = str(cand)

    def audit_audio(self) -> int:
        """Gate 2: 音频与声学时序层门禁"""
        if not self.target_path.exists():
            self.errors.append({"rule": "AUDIO_NOT_FOUND", "message": f"音频路径不存在: {self.target_path}"})
            return EXIT_FATAL

        # 2026-12-09：估算式时间轴（字数权重/启发式/兜底）必须硬拦。
        # 支持三种入口：① 直接传 timeline.json；② 传音频文件/切片目录时自动找同级 timeline.json。
        self._audit_timeline_timing()

        # Case A: 校验单个完整人声音频（timeline.json 本身不是音频，直接进入纯时间轴校验分支）
        if self.target_path.is_file() and not _looks_like_timeline_json(self.target_path):
            # 2026-10-31：get_audio_duration 失败现在返回 None（acoustic_linter 同步修改），
            # 「测不到时长」按警告跳过断言，不再把工具故障误报成 AUDIO_DURATION_TOO_SHORT。
            dur = get_audio_duration(str(self.target_path)) if get_audio_duration else None
            if dur is None:
                self.warnings.append("音频时长未能测得（ffprobe 不可用或读取失败），时长断言已跳过，请人工复核")
            elif dur < 10.0:
                self.errors.append({
                    "rule": "AUDIO_DURATION_TOO_SHORT",
                    "message": f"音频总时长过短 ({dur}s)，不符合短视频规格",
                    "fix_suggestion": "检查配音文件是否完整录制"
                })

            if not analyze_loudness_ebur128:
                self.warnings.append("响度分析器不可用（acoustic_linter 导入失败），LUFS/True Peak 断言未执行，请人工复核音频")
            loudness = analyze_loudness_ebur128(str(self.target_path)) if analyze_loudness_ebur128 else None
            # 2026-10-29：acoustic_linter 已改为「分析失败 → error 非空」，
            #   并在单项未测得时返回 None 而非哨兵值。此处显式区分两种情形，
            #   避免把「测不出来」当成「指标不合格」，也避免警告里出现 `None dBTP`。
            if loudness and loudness.get("error"):
                self.warnings.append(f"响度分析未能完成：{loudness.get('error')}")
            elif loudness:
                self.metrics_summary.update(loudness)
                peak_val = loudness.get("true_peak_dbtp")
                lufs_val = loudness.get("integrated_lufs")
                if peak_val is None:
                    self.warnings.append("真峰值未能测得（ebur128 未输出 Peak 值），建议人工复核音频")
                elif not loudness.get("is_peak_pass", True):
                    self.warnings.append(f"音频真峰值较高 ({peak_val} dBTP)，建议启用限幅器")
                if lufs_val is None:
                    self.warnings.append("集成响度未能测得（ebur128 未输出 I 值），建议人工复核音频")
                elif not loudness.get("is_lufs_pass", True):
                    self.warnings.append(f"集成响度偏离推荐范围 ({lufs_val} LUFS)")
            return EXIT_HARD_REJECT if self.errors else EXIT_PASS

        # Case A2: 直接传入 timeline.json —— 纯时间轴来源校验，不做声学断言
        if self.target_path.is_file():
            self.warnings.append("目标为 timeline.json：已只执行时间轴来源校验，未做声学/切片断言")
            return EXIT_HARD_REJECT if self.errors else EXIT_PASS

        # Case B: 校验切片目录
        elif self.target_path.is_dir():
            expected_lines = 0
            if self.ref_path and self.ref_path.exists():
                with open(self.ref_path, "r", encoding="utf-8-sig") as f:
                    ref_lines = [l.strip() for l in f.readlines() if l.strip() and not l.strip().startswith("#")]
                    expected_lines = len(ref_lines)
                    
            if validate_audio_slices:
                res = validate_audio_slices(str(self.target_path), expected_lines)
                self.metrics_summary.update(res)
                if not res.get("pass"):
                    self.errors.append({
                        "rule": "AUDIO_SLICES_ALIGNMENT_FAIL",
                        "message": res.get("error", "切片校验未通过"),
                        "fix_suggestion": "检查 auto_align_and_slice.py 切片逻辑并重新分句"
                    })
            else:
                # 2026-10-31：校验器缺失从「静默放行」改为显式打回——与 script 阶段
                # 规则引擎缺失即报错 (RISK_ENGINE_UNAVAILABLE) 的降级口径保持一致。
                self.errors.append({
                    "rule": "AUDIO_LINTER_UNAVAILABLE",
                    "message": "音频切片校验器不可用（acoustic_linter 导入失败），切片 1:1 对齐断言未执行，结论不得作为通过依据",
                    "fix_suggestion": "检查 scripts/lint/acoustic_linter.py 与 ffmpeg 环境后重试"
                })
            return EXIT_HARD_REJECT if self.errors else EXIT_PASS

        return EXIT_FATAL

    def audit_storyboard(self) -> int:
        """Gate 3: 语义分镜与构图资产层门禁"""
        if not self.target_path.exists():
            self.errors.append({"rule": "STORYBOARD_FILE_MISSING", "message": f"分镜文件不存在: {self.target_path}"})
            return EXIT_FATAL

        try:
            if str(self.target_path).endswith(".json"):
                with open(self.target_path, "r", encoding="utf-8") as f:
                    comp_data = json.load(f)
            else:
                import yaml
                with open(self.target_path, "r", encoding="utf-8") as f:
                    comp_data = yaml.safe_load(f)
        except Exception as e:
            self.errors.append({"rule": "STORYBOARD_PARSE_SYNTAX_ERROR", "message": f"分镜数据语法解析失败: {str(e)}"})
            return EXIT_HARD_REJECT

        scenes = comp_data.get("scenes", [])
        if not scenes:
            self.errors.append({"rule": "STORYBOARD_EMPTY_SCENES", "message": "分镜数据中未包含任何有效场景 (scenes)"})
            return EXIT_HARD_REJECT

        # 检查首尾场景结构 (Hook 与复盘黑板)
        first_scene = scenes[0]
        
        # 1. 开篇 Hook 校验
        # 2026-10-31 修：旧判定 `first_scene.get("id") == "scene_1"` 与编排器的
        # 实际命名 `scene_01`（两位序号）永不相等，导致 Hook 判定永远落到
        # `"Hook" in str(first_scene)` 兜底、对正常黄金结构持续产生误报告警
        # （2026-10-31 真实预览实测：14 场景正常编排仍报「未显式标注 Hook」）。
        # 现补充 chapterIndex==0 判定——编排器把第 1 句固定锁为 chapter 0 的 Hook。
        has_hook = (
            first_scene.get("isHook")
            or first_scene.get("chapterIndex") == 0
            or first_scene.get("id") == "scene_1"
            or "Hook" in str(first_scene)
        )
        if not has_hook:
            self.warnings.append("开篇第 1 镜头未显式标注 Hook 动效标识")

        # 2. 逐场景时长与资产有效性检查
        for idx, sc in enumerate(scenes):
            sc_id = sc.get("id", f"scene_{idx+1}")
            dur = sc.get("durationSec")
            if dur is None or not isinstance(dur, (int, float)) or dur <= 0:
                self.errors.append({
                    "rule": "SCENE_DURATION_INVALID",
                    "message": f"场景 [{sc_id}] durationSec 非法: {dur}",
                    "fix_suggestion": "必须为大于 0 的浮点数"
                })
            
            # 角色合法性
            for c in sc.get("characters", []):
                cid = c.get("id")
                if not cid:
                    self.errors.append({"rule": "CHARACTER_ID_MISSING", "message": f"场景 [{sc_id}] 存在未定义 ID 的角色"})

        # 3. 物理资产 404 校验（Gate 3 的核心断言：分镜引用的资产必须真实存在）
        # 对齐工作区一级资产根（assets/）与 output/，只在目录存在时执行，纯内存 mock 用例不受影响。
        missing_assets = []
        assets_root = Path(__file__).resolve().parent.parent.parent
        if (assets_root / "assets").is_dir():
            def _check_asset(sc_id, kind, rel_path):
                if not rel_path or not isinstance(rel_path, str):
                    return
                normalized = rel_path.replace("\\", "/").lstrip("/")
                if not (normalized.startswith("assets/") or normalized.startswith("output/")):
                    return
                if not (assets_root / normalized).exists():
                    missing_assets.append(normalized)
                    self.errors.append({
                        "rule": "STORYBOARD_ASSET_NOT_FOUND",
                        "message": f"场景 [{sc_id}] 引用的{kind}不存在: {rel_path}",
                        "fix_suggestion": "核对工作区 assets/ 下的实际路径后修正分镜或素材引用"
                    })

            for idx, sc in enumerate(scenes):
                sc_id = sc.get("id", f"scene_{idx+1}")
                _check_asset(sc_id, "背景", sc.get("backgroundPath"))
                _check_asset(sc_id, "音频", sc.get("audioPath"))
                for c in sc.get("characters", []) or []:
                    _check_asset(sc_id, "角色资产", c.get("assetPath"))
                for p in sc.get("props", []) or []:
                    _check_asset(sc_id, "道具资产", p.get("assetPath"))

        # 4. 图文语义对齐强门禁（V2.0）
        # 2026-11-10 补：Gate 3 此前只查 Schema/角色 ID/资产存在性，从不核对
        # 「台词里说的东西」与「画面里挂的道具」是否同一件。结果「看到自行车」
        # 可以挂个保险箱（commercial_PNG1）也照样通关，成片图文彻底脱钩。
        # 现按语义目录复核两件事：
        #   ① 台词命中具象名词 -> 挂载道具必须属于该语义标签池（或 generated/ 自愈资产）；
        #   ② 任何场景都不得引用 blacklist 里的脏资产（切图残字/线稿/抠图污染）。
        semantic_catalog = _load_semantic_catalog_for_gate()
        blacklist = set(semantic_catalog.get("blacklist") or [])
        semantic_mismatch = 0
        blacklisted_hits = 0
        missing_props_count = 0
        story_scenes_count = 0
        fallback_scenes_list = []
        consecutive_fallback = 0
        max_consecutive_fallback = 0

        for idx, sc in enumerate(scenes):
            ch_no = sc.get("chapterIndex") or 0
            if ch_no > 0 and not sc.get("reviewBlackboard"):
                story_scenes_count += 1
                if sc.get("propMatchTier") == "fallback":
                    fallback_scenes_list.append(sc.get("id", f"scene_{idx+1}"))
                    consecutive_fallback += 1
                    if consecutive_fallback > max_consecutive_fallback:
                        max_consecutive_fallback = consecutive_fallback
                else:
                    consecutive_fallback = 0

        def _prop_id_of(prop_entry) -> str:
            """从 prop 条目里取语义 ID：优先 id，其次由 assetPath 反推。"""
            pid = prop_entry.get("id")
            if pid:
                return str(pid)
            ap = (prop_entry.get("assetPath") or "").replace("\\", "/")
            m = re.search(r"/props/([^/]+)/([^/]+)\.png$", ap)
            if m:
                cat, name = m.group(1), m.group(2)
                return f"{cat}_{name}"
            return ""

        if semantic_catalog:
            props_sem = semantic_catalog.get("props") or {}
            concrete_index = semantic_catalog.get("concrete_index") or {}
            prop_index = semantic_catalog.get("prop_index") or {}

            # 语义词 -> 允许的道具 ID 全集（含黑名单剔除后的）
            def _allowed_ids_for(keyword):
                allowed = set()
                for name in (concrete_index.get(keyword) or []):
                    allowed.update(props_sem.get(name, {}).get("ids", []))
                # 反向也允许：prop_index 里 tags 含该词的
                for pid, meta in prop_index.items():
                    if keyword in (meta.get("tags_zh") or []):
                        allowed.add(pid)
                return {p for p in allowed if p not in blacklist}

            for idx, sc in enumerate(scenes):
                sc_id = sc.get("id", f"scene_{idx+1}")
                mounted = [_prop_id_of(p) for p in (sc.get("props") or [])]

                # 0) 缺失具象道具硬拦截（禁止静默回退 commercial_PNG1）
                if sc.get("propMatchTier") == "missing":
                    missing_kw = sc.get("requiredPropKeyword") or "未知道具"
                    missing_props_count += 1
                    self.errors.append({
                        "rule": "STORYBOARD_MISSING_PROP_ASSET",
                        "message": (
                            f"场景 [{sc_id}] 需要具象道具「{missing_kw}」，"
                            "但存量库与已自愈库均缺失该资产（已禁止回退 commercial_PNG1）"
                        ),
                        "fix_suggestion": (
                            f"生成白边无字贴纸 PNG 后运行 "
                            f"python scripts/tools/sticker_ingest.py --keyword \"{missing_kw}\" --image <图.png> 入库，"
                            "或在 画面方案.json 中通过 prop_id / no_prop 显式覆写该镜头"
                        ),
                    })
                    continue

                # ① 黑名单拦截（任何场景、任何道具）
                for pid in mounted:
                    if pid and pid in blacklist:
                        blacklisted_hits += 1
                        self.errors.append({
                            "rule": "STORYBOARD_BLACKLISTED_ASSET",
                            "message": f"场景 [{sc_id}] 引用了黑名单脏资产: {pid}",
                            "fix_suggestion": "该资产含切图残字/未上色线稿/抠图污染，请从语义目录候选池重选"
                        })

                # ② 图文语义对齐
                # 触发条件：场景显式声明 requiredPropKeyword，或台词命中具象名词。
                # 但开篇 Hook（chapterIndex==0）与末尾复盘黑板本就是纯文字镜头，
                # 不挂角色与道具是设计使然，不参与图文对齐判定。
                chapter_no = sc.get("chapterIndex") or 0
                has_visual = bool(sc.get("characters")) or bool(sc.get("props"))
                if chapter_no == 0 or sc.get("reviewBlackboard") or not has_visual:
                    continue

                keyword = sc.get("requiredPropKeyword")
                narration = sc.get("narration") or ""
                if not keyword:
                    for tag in concrete_index:
                        if tag and tag in narration:
                            keyword = tag
                            break
                if not keyword:
                    continue

                allowed = _allowed_ids_for(keyword)
                if not allowed:
                    continue          # 语义库对该词没有候选，不构成错配

                is_generated = any(
                    pid.startswith("generated_") or "/props/generated/" in
                    (p.get("assetPath") or "").replace("\\", "/")
                    for pid, p in zip(mounted, sc.get("props") or [])
                )
                matched = any(pid in allowed for pid in mounted) or is_generated

                if not matched:
                    if sc.get("propMatchTier") in ("manual", "manual_none"):
                        self.warnings.append(
                            f"场景 [{sc_id}] 台词含具象名词「{keyword}」，"
                            f"已按人工画面方案覆盖为 {mounted or '（无道具）'}"
                        )
                        continue
                    semantic_mismatch += 1
                    self.errors.append({
                        "rule": "STORYBOARD_PROP_SEMANTIC_MISMATCH",
                        "message": (
                            f"场景 [{sc_id}] 台词含具象名词「{keyword}」，"
                            f"但挂载道具 {mounted or '（无）'} 不在该语义标签池内"
                        ),
                        "fix_suggestion": (
                            f"应选用 {sorted(allowed)[:5]} 之一，或走 prop_auto_healer 自动生图"
                        )
                    })

        # 5. 正文默认兜底道具 (fallback) 密度门禁：防止过半镜头静默回退到 commercial_PNG1/tech_PNG1
        if fallback_scenes_list:
            excessive_ratio = story_scenes_count >= 4 and (len(fallback_scenes_list) > story_scenes_count * 0.50)
            excessive_streak = story_scenes_count >= 4 and max_consecutive_fallback >= 3
            if excessive_ratio or excessive_streak:
                self.errors.append({
                    "rule": "STORYBOARD_EXCESSIVE_FALLBACK_PROPS",
                    "message": (
                        f"正文共 {story_scenes_count} 镜，其中 {len(fallback_scenes_list)} 镜落入默认兜底道具"
                        f"（连续兜底上限 {max_consecutive_fallback} 镜）：{', '.join(fallback_scenes_list)}"
                    ),
                    "fix_suggestion": (
                        "先运行 `python scripts/tools/sticker_ingest.py --scan-missing <画面方案.json> "
                        "--include-fallback --json` 查看这些镜头的台词，调用当前宿主生图工具/插件生成贴纸并用 "
                        "sticker_ingest.py 入库（或对纯反应镜在 画面方案.json 设 no_prop: true / prop_id），再重跑出片"
                    ),
                })
            else:
                self.warnings.append(
                    f"正文中有 {len(fallback_scenes_list)}/{story_scenes_count} 镜使用默认兜底道具 "
                    f"({', '.join(fallback_scenes_list)})，如需进一步定制画面可用生图工具 + sticker_ingest.py 补齐"
                )

        self.metrics_summary = {
            "total_scenes": len(scenes),
            "story_scenes_count": story_scenes_count,
            "total_duration_sec": round(sum(sc.get("durationSec", 0) for sc in scenes), 2),
            "resolution": comp_data.get("resolution", "16:9"),
            "missing_assets_count": len(missing_assets),
            "missing_props_count": missing_props_count,
            "fallback_props_count": len(fallback_scenes_list),
            "semantic_mismatch_count": semantic_mismatch,
            "blacklisted_asset_count": blacklisted_hits,
        }

        return EXIT_HARD_REJECT if self.errors else EXIT_PASS

    def audit_render(self) -> int:
        """Gate 4: 渲染成片与交付物门禁"""
        if not self.target_path.exists():
            self.errors.append({"rule": "OUTPUT_DIR_MISSING", "message": f"交付物目录不存在: {self.target_path}"})
            return EXIT_FATAL

        out_dir = self.target_path if self.target_path.is_dir() else self.target_path.parent
        
        video_mp4 = out_dir / "video.mp4"
        social_pkg = out_dir / "发布文案包.md"

        # 1. 成片检查
        if not video_mp4.exists():
            self.errors.append({"rule": "DELIVERABLE_VIDEO_MISSING", "message": "缺失 1080P 视频成片 (video.mp4)"})
        else:
            v_size = video_mp4.stat().st_size
            if v_size < 500 * 1024: # 小于 500KB
                self.errors.append({"rule": "DELIVERABLE_VIDEO_CORRUPT", "message": f"视频成片体积异常过小 ({round(v_size/1024, 1)} KB)"})
            # 2026-10-31：时长测得 None（ffprobe 失败/文件损坏）按警告人工复核处理，
            # 不再把工具故障伪装成「时长异常」；体积检查仍会拦截明显损坏的小文件。
            v_dur = get_audio_duration(str(video_mp4)) if get_audio_duration else None
            if v_dur is None:
                self.warnings.append("视频成片时长未能测得（ffprobe 失败或文件损坏），请人工复核")
            elif v_dur < 10.0:
                self.errors.append({"rule": "DELIVERABLE_VIDEO_DURATION_INVALID", "message": f"视频成片时长异常 ({v_dur}s)"})

        # 2. 封面检查（优先委托外部封面技能，未安装时自动回退本仓 _cover_contract_fallback）
        covers_ready = False
        _cc_mod = None
        try:
            import importlib.util as _ilu
            _cov_skill_root = Path(
                os.environ.get("BIQIAOBAO_COVER_GENERATOR_DIR")
                or str(Path.home() / ".agents" / "skills" / "biqiaobao-cover-generator")
            ).expanduser()
            _cc_path = _cov_skill_root / "scripts" / "cover_contract.py"
            if _cc_path.is_file():
                _sp = _ilu.spec_from_file_location("_biqiaobao_cover_contract", str(_cc_path))
                if _sp and _sp.loader:
                    _cc_mod = _ilu.module_from_spec(_sp)
                    _sp.loader.exec_module(_cc_mod)
        except Exception:
            _cc_mod = None

        if _cc_mod is None:
            try:
                import _cover_contract_fallback as _cc_mod
            except ImportError:
                _cc_mod = None

        if _cc_mod is not None:
            cov_audit = _cc_mod.audit_cover_presence(out_dir)
            covers_ready = bool(cov_audit.get("covers_ready"))
            self.errors.extend(cov_audit.get("missing_errors") or [])
        else:
            c916, c169 = out_dir / "cover_9_16.png", out_dir / "cover_16_9.png"
            if not c916.exists():
                self.errors.append({"rule": "DELIVERABLE_COVER_9_16_MISSING", "message": "缺失 9:16 竖版双安全区封面（兼容 3:4） (cover_9_16.png)"})
            if not c169.exists():
                self.errors.append({"rule": "DELIVERABLE_COVER_16_9_MISSING", "message": "缺失 16:9 横版双安全区封面（兼容 4:3） (cover_16_9.png)"})
            covers_ready = c916.exists() and c169.exists()

        # 3. 发布文案包检查（外部多平台发布文案技能未安装时在 render 阶段降级提醒而非阻断）
        social_audit = None
        if not social_pkg.exists():
            self.errors.append({"rule": "DELIVERABLE_SOCIAL_PKG_MISSING", "message": "缺失发布文案包 (发布文案包.md)"})
        else:
            social_audit = self._run_social_package_audit(social_pkg, required=False)

        self.metrics_summary = {
            "video_size_mb": round(video_mp4.stat().st_size / (1024*1024), 2) if video_mp4.exists() else 0,
            "covers_ready": covers_ready,
            "social_package_ready": social_pkg.exists(),
            "social_package_passed": (
                None if (social_audit is not None and social_audit.get("skipped"))
                else bool(social_audit and social_audit.get("passed"))
            ),
        }

        return EXIT_HARD_REJECT if self.errors else EXIT_PASS

    def _run_social_package_audit(self, pkg_path: Path, *, required: bool = True) -> dict:
        """执行 发布文案包.md 往返解析 + 国内 5 平台硬规则 & 敏感词风控校验。"""
        if audit_social_package_file is None:
            if required:
                self.errors.append({
                    "rule": "SOCIAL_AUDITOR_UNAVAILABLE",
                    "message": "发布文案包审计器不可用（social-publish-pack 导入失败）",
                    "fix_suggestion": "请安装或通过 SOCIAL_PUBLISH_PACK_SKILL_DIR 指定外部发布文案技能路径",
                })
                return {"passed": False}
            self.warnings.append(
                "未安装可选外部发布文案技能 (social-publish-pack)，已跳过 发布文案包.md 深度平台规则校验"
            )
            return {"passed": True, "skipped": True}

        try:
            report = audit_social_package_file(
                pkg_path,
                allow_web3=self.allow_web3,
                kuaishou_max_chars=self.kuaishou_max_chars,
            )
        except ValueError as exc:
            self.errors.append({
                "rule": "SOCIAL_AUDIT_INVALID_PARAM",
                "message": str(exc),
                "fix_suggestion": "检查 --kuaishou-max-chars 等审计参数范围（1~500）",
            })
            return {"passed": False}

        for err in report.get("errors", []):
            self.errors.append({
                "rule": err.get("rule", "SOCIAL_PACKAGE_RULE_FAIL"),
                "platform": err.get("platform"),
                "field": err.get("field"),
                "message": err.get("message", "发布文案包未通过平台规则校验"),
                "fix_suggestion": "按国内 5 平台原生精简版规则修正 发布文案包.md 后重跑审计",
            })
        for warn in report.get("warnings", []):
            self.warnings.append(
                f"[{warn.get('rule')}] ({warn.get('platform')}.{warn.get('field')}) {warn.get('message')}"
            )
        return report

    def audit_social(self) -> int:
        """独立发布文案包往返审计阶段：支持传入 发布文案包.md 或其所在目录。"""
        if not self.target_path or not self.target_path.exists():
            self.errors.append({
                "rule": "SOCIAL_PACKAGE_NOT_FOUND",
                "message": f"发布文案包路径不存在: {self.target_path}",
            })
            return EXIT_FATAL

        pkg_path = self.target_path / "发布文案包.md" if self.target_path.is_dir() else self.target_path
        if not pkg_path.is_file():
            self.errors.append({
                "rule": "DELIVERABLE_SOCIAL_PKG_MISSING",
                "message": f"未找到发布文案包文件: {pkg_path}",
            })
            return EXIT_FATAL

        report = self._run_social_package_audit(pkg_path)
        self._audit_duplicate_platform_titles(report)
        self.metrics_summary = {
            "social_package": str(pkg_path),
            "allow_web3": self.allow_web3,
            "kuaishou_max_chars": self.kuaishou_max_chars,
            "platforms": report.get("platforms", {}),
            "error_count": len(self.errors),
            "warning_count": len(self.warnings),
        }
        return EXIT_HARD_REJECT if self.errors else EXIT_PASS

    def _audit_duplicate_platform_titles(self, report: dict) -> None:
        """国内多平台标题完全雷同告警（懒人复制粘贴的典型痕迹）。

        抖音 / 小红书 / B站 / 视频号各有各的标题生态，一字不差地复用同一条标题，
        既是偷懒，也会让各平台算法判定为低质搬运。仅告警，不阻断。
        """
        parsed = report.get("parsed") if isinstance(report, dict) else None
        if not isinstance(parsed, dict) or not parsed:
            return

        by_title: dict = {}
        for plat, entry in parsed.items():
            if not isinstance(entry, dict):
                continue
            title = ""
            for key in ("title", "short_title"):
                val = entry.get(key)
                if isinstance(val, str) and val.strip():
                    title = val.strip()
                    break
            if title:
                by_title.setdefault(title, []).append(str(plat))

        dupes = {t: plats for t, plats in by_title.items() if len(plats) >= 3}
        if not dupes:
            return
        for title, plats in sorted(dupes.items()):
            self.warnings.append(
                f"[SOCIAL_DUPLICATE_PLATFORM_TITLES] {len(plats)} 个平台（{', '.join(sorted(plats))}）"
                f"使用完全相同的标题 {title[:40]!r}，疑似跨平台复制粘贴；请按各平台标题生态分别改写"
            )

    def run(self, output_json: bool = False, summary: bool = False) -> int:
        handler_map = {
            "script": self.audit_script,
            "audio": self.audit_audio,
            "storyboard": self.audit_storyboard,
            "render": self.audit_render,
            "social": self.audit_social,
        }

        handler = handler_map.get(self.stage)
        if not handler:
            err_msg = f"未知的门禁阶段 (Stage): {self.stage}"
            if output_json or summary:
                print(json.dumps({"status": "FATAL", "error": err_msg}, ensure_ascii=False))
            else:
                print(f"❌ {err_msg}")
            return EXIT_FATAL

        exit_code = handler()

        status_str = "PASS" if exit_code == EXIT_PASS else ("AUTO_HEALED" if exit_code == EXIT_AUTO_HEALED else ("HARD_REJECT" if exit_code == EXIT_HARD_REJECT else "FATAL"))
        if summary:
            compact = {
                "stage": self.stage,
                "status": status_str,
                "passed": exit_code in (EXIT_PASS, EXIT_AUTO_HEALED),
                "metrics": self.metrics_summary,
                "errors": [{"rule": e.get("rule"), "message": e.get("message")} for e in self.errors],
                "warning_count": len(self.warnings),
            }
            print(json.dumps(compact, ensure_ascii=False))
            return exit_code

        report = {
            "stage": self.stage,
            "target": str(self.target_path),
            "exit_code": exit_code,
            "status": status_str,
            "passed": exit_code in (EXIT_PASS, EXIT_AUTO_HEALED),
            "healed": len(self.healed_actions) > 0,
            "healed_details": self.healed_actions,
            "metrics": self.metrics_summary,
            "errors": self.errors,
            "warnings": self.warnings
        }

        if output_json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            self._print_human_report(report)

        return exit_code

    def _print_human_report(self, report: dict):
        status_icon = "✅" if report["exit_code"] == EXIT_PASS else ("⚡" if report["exit_code"] == EXIT_AUTO_HEALED else "❌")
        print("=" * 75)
        print(f"{status_icon} 【视频管线质量门禁 (Gatekeeper)】 阶段: [{self.stage.upper()}] | 状态: {report['status']}")
        print(f"📁 目标文件: {report['target']}")
        print("=" * 75)
        
        if report["metrics"]:
            print("📊 【核心量化指标】:")
            for k, v in report["metrics"].items():
                print(f"   • {k}: {v}")
                
        if report["healed_details"]:
            print("\n⚡ 【已触发内环自愈 (Auto-Healed)】:")
            for h in report["healed_details"]:
                print(f"   • {h}")

        if report["warnings"]:
            print("\n⚠️ 【警告提示 (Warnings)】:")
            for w in report["warnings"]:
                print(f"   • {w}")

        if report["errors"]:
            print("\n🚫 【硬性打回缺陷清单 (Hard Rejections)】:")
            for err in report["errors"]:
                print(f"   • [{err.get('rule')}] {err.get('message')}")
                if err.get("fix_suggestion"):
                    print(f"     └── 💡 修正建议: {err.get('fix_suggestion')}")

        print("=" * 75)


def _cli_extra_rule(spec: str) -> dict:
    """--add-rule "id|标题|severity|词1|词2..." → 动态注入规则（不落盘）。

    2026-10-31：与 lint_rules_loader._parse_add_rule 此前是两份近乎相同的实现
    （本版多一个 group 字段），现复用 loader 版消除漂移，仅补 group 标记。
    """
    from lint_rules_loader import _parse_add_rule
    rule = _parse_add_rule(spec)
    rule["group"] = "cli.dynamic"
    return rule


def main():
    parser = argparse.ArgumentParser(description="视频管线质量门禁（Quality Gate）仲裁引擎")
    parser.add_argument(
        "--stage", required=True,
        choices=["script", "audio", "storyboard", "render", "social"],
        help="质检阶段（social 专用于 发布文案包.md 往返解析与国内 5 平台硬规则审计）",
    )
    parser.add_argument("--file", required=True, help="待质检文件或目录路径")
    parser.add_argument("--ref-file", default=None, help="参考文件路径 (如文案对照文件)")
    parser.add_argument("--no-auto-heal", action="store_true", help="禁用规则级自动自愈")
    parser.add_argument("--json", action="store_true", help="以结构化 JSON 格式输出")
    parser.add_argument("--summary", action="store_true", help="输出精简单行 JSON 摘要（低 Token 消耗模式）")
    # 规则热扩容（无需修改源码即可扩展/豁免规则库）
    parser.add_argument("--platform", default=None,
                        help="目标平台标识（douyin/kuaishou/xiaohongshu/bilibili/shipinhao），用于平台差异化规则")
    parser.add_argument("--add-rule", action="append", default=[], type=_cli_extra_rule,
                        metavar='"id|标题|severity|词1|词2"', help="动态注入风控规则（可重复）")
    parser.add_argument("--ignore", action="append", default=[], metavar="WL_ID",
                        help="临时禁用指定白名单 id（可重复），用于复核误伤")
    parser.add_argument("--allow-web3", action="store_true",
                        help="social/render 阶段：显式放行发布文案包外显中的 Web3/web3（默认严禁拦截）")
    parser.add_argument("--kuaishou-max-chars", type=int, default=KUAISHOU_DEFAULT_MAX_CHARS,
                        help="social/render 阶段：快手合并计字上限（默认 150 保守线，最高可放宽至 500）")
    parser.add_argument("--allow-estimated-timing", action="store_true",
                        help="audio 阶段：放行估算式 timingSource（字数权重/启发式/兜底），仅用于调试历史素材，默认严禁")
    args = parser.parse_args()

    gatekeeper = QualityGatekeeper(
        stage=args.stage,
        target_file=args.file,
        ref_file=args.ref_file,
        auto_heal=not args.no_auto_heal,
        platform=args.platform,
        extra_rules=args.add_rule or None,
        disabled_whitelists=args.ignore or None,
        allow_web3=args.allow_web3,
        kuaishou_max_chars=args.kuaishou_max_chars,
        allow_estimated_timing=args.allow_estimated_timing,
    )

    if args.add_rule:
        print("ℹ️ 已动态注入规则 %d 条: %s"
              % (len(args.add_rule), [r["id"] for r in args.add_rule]), file=sys.stderr)
    if args.ignore:
        print("ℹ️ 已临时禁用白名单: %s" % args.ignore, file=sys.stderr)

    code = gatekeeper.run(output_json=args.json, summary=args.summary)
    sys.exit(code)

if __name__ == "__main__":
    main()

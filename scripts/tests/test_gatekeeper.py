#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_gatekeeper.py - 质量门禁与自动打回重试机制自动化回归测试套件
验证 Gatekeeper 在 4 个阶段中的 Pass、Auto-Heal、Hard-Reject、Fatal 各种分支行为。
"""

import sys
import json
import shutil
import tempfile
import unittest
from pathlib import Path

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8")

# 导入待测组件（含全局 SSOT 真身）
ROOT_DIR = Path(__file__).resolve().parent.parent.parent
GLOBAL_SKILLS = Path.home() / ".agents" / "skills"

# 本套测试依赖外部写作技能的规则库（compliance / lint_rules_loader）；
# 纯开源仓库未安装该外部技能时整组跳过，保证 pytest 开箱全绿。
if not (GLOBAL_SKILLS / "biqiaobao-script-writer").is_dir():
    import pytest
    pytest.skip("optional external skill biqiaobao-script-writer not installed", allow_module_level=True)

sys.path.insert(0, str(GLOBAL_SKILLS / "biqiaobao-script-writer" / "scripts" / "compliance"))
sys.path.insert(0, str(GLOBAL_SKILLS / "social-publish-pack" / "scripts"))
sys.path.insert(0, str(ROOT_DIR / "scripts" / "lint"))
sys.path.insert(0, str(ROOT_DIR / "scripts" / "config"))
sys.path.insert(0, str(ROOT_DIR / "scripts" / "tools"))

from gatekeeper import (
    QualityGatekeeper,
    EXIT_PASS,
    EXIT_AUTO_HEALED,
    EXIT_HARD_REJECT,
    validate_timeline_timing_source,
)
from lint_rules_loader import validate_rules, RuleEngine

class TestGatekeeperQualityGates(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="test_gatekeeper_")
        self.test_path = Path(self.test_dir)

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    # -------------------------------------------------------------
    # Stage 1: 文案与叙事层测试
    # -------------------------------------------------------------
    def test_script_golden_pass(self):
        """测试标准达标口播文案：应直接 PASS (Exit 0)"""
        sample_script = self.test_path / "passing_script.txt"
        sample_script.write_text(
            "注意看，今天蟹老板清点金库时差点晕过去！\n"
            "昨晚他随手从历史流水里复制了个收款号。\n"
            "谁知道，痞老板早就伪造了头尾六位一模一样的假号。\n"
            "只差中间几个字母。\n"
            "蟹老板一按确认，整箱金币瞬间飞进海霸王口袋！\n"
            "派大星蹲在门口数硬币，全程没看懂发生了啥。\n"
            "珊迪冲进来一查记录，当场揪出这招地址投毒。\n"
            "记住，转账千万别图省事直接抄流水，把常用供货方存进白名单。\n"
            "核对中间字符，守住你的每一枚金币！\n",
            encoding="utf-8",
        )
        gk = QualityGatekeeper(stage="script", target_file=str(sample_script), auto_heal=False)
        code = gk.run(output_json=True)
        self.assertEqual(code, EXIT_PASS)
        self.assertEqual(len(gk.errors), 0)

    def test_script_auto_heal_mechanism(self):
        """测试自愈双模式（2026-10-31 契约更新）：

        模式 1（默认，无 healed_output_path）：就地回写 target_file —— 对可写草稿的
        既有行为保持不变（向后兼容）。
        模式 2（healed_output_path 传入）：自愈产物只写副本，原稿一字不动 ——
        生产管线用此模式，避免改写 raw/ 只读投递箱内的 文案.txt。
        """
        raw_text = (
            "注意看，今天蟹老板突然发现金库空了！\n"
            "值得注意的是，昨天他在集市上买币进货海草。\n"
            "总而言之，整个流程完全没有做任何代码审计。\n"
            "海绵宝宝赶紧跑过来帮忙核对账本记录。\n"
            "章鱼哥在一旁冷眼旁观甚至翻了个白眼。\n"
            "原来他们遇到了一条暗中的钓鱼链接陷阱。\n"
            "对方利用毫秒级插队截胡掏空了全部资产。\n"
            "珊迪立刻启动了应急排查与安全防护机制。\n"
            "派大星拿着空钱包急得坐在地上哇哇大哭。\n"
            "蟹老板终于意识到盲目点击链接有多么危险。\n"
            "大家一起升级了冷钱包物理隔离保险箱防护。\n"
            "记住遇到不明链接坚决拒绝点击并定期排查。"
        )

        # ---- 模式 1：默认就地回写（向后兼容） ----
        test_file = self.test_path / "dirty_script.txt"
        test_file.write_text(raw_text, encoding="utf-8")

        gk = QualityGatekeeper(stage="script", target_file=str(test_file), auto_heal=True)
        code = gk.run(output_json=True)
        self.assertEqual(code, EXIT_AUTO_HEALED)
        self.assertTrue(len(gk.healed_actions) > 0)

        # 校验写回后的文件已清除了违规词
        healed_text = test_file.read_text(encoding="utf-8")
        self.assertNotIn("买币", healed_text)
        self.assertNotIn("值得注意的是", healed_text)

        # ---- 模式 2：副本模式，原稿不得被改动 ----
        original_file = self.test_path / "raw_inbox_copy.txt"
        original_file.write_text(raw_text, encoding="utf-8")
        healed_copy = self.test_path / "out_dir" / "文案.txt"

        gk2 = QualityGatekeeper(stage="script", target_file=str(original_file),
                                auto_heal=True, healed_output_path=str(healed_copy))
        code2 = gk2.run(output_json=True)
        self.assertEqual(code2, EXIT_AUTO_HEALED)

        # 副本存在且已清除违规词
        self.assertTrue(healed_copy.exists(), "自愈副本应被写入 healed_output_path")
        copy_text = healed_copy.read_text(encoding="utf-8")
        self.assertNotIn("买币", copy_text)
        self.assertNotIn("值得注意的是", copy_text)
        # 原稿一字不动（raw/ 只读规范）
        self.assertEqual(original_file.read_text(encoding="utf-8"), raw_text,
                         "副本模式下原稿不得被改动")
        self.assertTrue(any("副本" in h for h in gk2.healed_actions))

    def test_script_hard_reject_no_auto_heal(self):
        """测试禁用 auto_heal 时，包含违规词的文案应触发 HARD_REJECT (Exit 2)"""
        raw_text = "蟹老板在币圈炒币暴富稳赚不赔！\n" * 12
        test_file = self.test_path / "forbidden_script.txt"
        test_file.write_text(raw_text, encoding="utf-8")

        gk = QualityGatekeeper(stage="script", target_file=str(test_file), auto_heal=False)
        code = gk.run(output_json=True)
        self.assertEqual(code, EXIT_HARD_REJECT)
        self.assertTrue(any(e["rule"] == "FORBIDDEN_COMPLIANCE_WORDS" for e in gk.errors))

    def test_script_line_count_out_of_bounds(self):
        """测试行数与总字数越界触发 HARD_REJECT (Exit 2)，并验证 2 分钟深度机制稿通过 Gate 1"""
        short_text = "只有一句话。\n"
        test_file = self.test_path / "short_script.txt"
        test_file.write_text(short_text, encoding="utf-8")

        gk = QualityGatekeeper(stage="script", target_file=str(test_file), auto_heal=False)
        code = gk.run(output_json=True)
        self.assertEqual(code, EXIT_HARD_REJECT)

        # 超过 40 行或超过 720 字应触发 HARD_REJECT
        too_many_lines = self.test_path / "too_many_lines.txt"
        too_many_lines.write_text("\n".join(["短句测试。" if i % 2 else "这是一段正常长度的测试台词内容句子。" for i in range(41)]), encoding="utf-8")
        gk_many = QualityGatekeeper(stage="script", target_file=str(too_many_lines), auto_heal=False)
        self.assertEqual(gk_many.run(output_json=True), EXIT_HARD_REJECT)
        self.assertTrue(any(e["rule"] == "SCRIPT_LINE_COUNT_OUT_OF_BOUNDS" for e in gk_many.errors))

        # 28 行 / ~400 字的深度机制稿应直接 PASS
        deep_lines = [
            "蟹老板把整整一季营业额锁进多层防盗大金库里。",
            "别眨眼。",
            "痞老板假扮采购员拿出一枚贝壳试探清算参数值。",
            "竟撬动了。",
            "海绵宝宝翻看账本发现每次进货都在推高货架单价。",
            "标价牌没动。",
            "章鱼哥核对流水才算清按库存比例定单价的暗规则。",
            "库存越少越贵。",
            "痞老板趁结算还没落盘借来半港银元扫光柜台海草。",
            "货架搬空了。",
            "账面单价立刻窜到天上去比平时高出整整两倍多呢。",
            "全港都看傻。",
            "他拿着这份虚高估价单冲进隔壁典当行借走大批现金。",
            "转头还清海草。",
            "整套借还划转流程竟然在同一笔结算里头尾全闭合。",
            "不留半点痕迹。",
            "等珊迪冲进柜台查验账目借来的银元早就原路归位。",
            "金库少了一截。",
            "这就是借贷操纵预言机的套路专打单一池瞬时估值。",
            "公开账本不问来路。",
            "珊迪立马把即时报价换成跨时段加权平均参考报价。",
            "大额划转还要冷却。",
            "专门钻空子的投机漏洞这次从根上被彻底堵死了呀。",
            "别信单池瞬时价。",
            "粗心掌柜总盯着眼前数字结果整座金库被连锅端走。",
            "拉长采样周期。",
            "凡是直接拿单池即时价做抵押估值的合约都会露馅。",
            "多对照历史均值。",
        ]
        deep_file = self.test_path / "deep_script.txt"
        deep_file.write_text("\n".join(deep_lines) + "\n", encoding="utf-8")
        gk_deep = QualityGatekeeper(stage="script", target_file=str(deep_file), auto_heal=False)
        code_deep = gk_deep.run(output_json=True)
        self.assertEqual(code_deep, EXIT_PASS, f"深度稿应 PASS，实际 errors={gk_deep.errors}")
        self.assertEqual(len(gk_deep.errors), 0)

        # 验证 --summary 输出紧凑单行 JSON 且保留关键判定字段
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            code_sum = QualityGatekeeper(stage="script", target_file=str(deep_file), auto_heal=False).run(summary=True)
        self.assertEqual(code_sum, EXIT_PASS)
        compact = json.loads(buf.getvalue().strip())
        self.assertEqual(compact["status"], "PASS")
        self.assertIn("warning_count", compact)
        self.assertEqual(len(buf.getvalue().strip().splitlines()), 1)

    # -------------------------------------------------------------
    # Stage 3: 分镜与资产层测试
    # -------------------------------------------------------------
    def test_storyboard_valid(self):
        """测试结构合法的分镜数据：应返回 PASS (Exit 0)"""
        valid_storyboard = {
            "title": "测试分镜",
            "resolution": "16:9",
            "scenes": [
                {
                    "id": "scene_1",
                    "durationSec": 3.5,
                    "isHook": True,
                    "characters": [{"id": "mr_krabs", "pose": "shocked"}]
                },
                {
                    "id": "scene_2",
                    "durationSec": 4.0,
                    "characters": [{"id": "spongebob", "pose": "working"}]
                }
            ]
        }
        sb_file = self.test_path / "valid_comp.json"
        sb_file.write_text(json.dumps(valid_storyboard), encoding="utf-8")

        gk = QualityGatekeeper(stage="storyboard", target_file=str(sb_file))
        code = gk.run(output_json=True)
        self.assertEqual(code, EXIT_PASS)

    def test_storyboard_asset_not_found(self):
        """测试分镜引用的物理资产在 public 下不存在时触发 STORYBOARD_ASSET_NOT_FOUND (Exit 2)"""
        missing_storyboard = {
            "title": "资产缺失分镜",
            "resolution": "16:9",
            "scenes": [
                {
                    "id": "scene_1",
                    "durationSec": 3.5,
                    "isHook": True,
                    "backgroundPath": "assets/__definitely_missing__/nope.png",
                    "characters": [
                        {"id": "mr_krabs", "pose": "shocked",
                         "assetPath": "assets/__definitely_missing__/char.png"}
                    ],
                }
            ]
        }
        sb_file = self.test_path / "missing_asset_comp.json"
        sb_file.write_text(json.dumps(missing_storyboard), encoding="utf-8")

        gk = QualityGatekeeper(stage="storyboard", target_file=str(sb_file))
        code = gk.run(output_json=True)
        # assets/ 目录不存在时该断言整体跳过，用例自动降级为「只校验结构」
        assets_dir = ROOT_DIR / "assets"
        if not assets_dir.is_dir():
            self.skipTest("assets/ 不存在，资产 404 校验不适用")
        self.assertEqual(code, EXIT_HARD_REJECT)
        self.assertTrue(any(e["rule"] == "STORYBOARD_ASSET_NOT_FOUND" for e in gk.errors))
        self.assertGreaterEqual(gk.metrics_summary.get("missing_assets_count", 0), 2)

    def test_storyboard_prop_semantic_mismatch(self):
        """测试「台词说自行车、画面挂保险箱」触发 STORYBOARD_PROP_SEMANTIC_MISMATCH (Exit 2)

        V2.0 图文对齐强门禁：台词命中具象名词时，挂载道具必须在语义标签池内。
        改造前此类错配可一路渲染到成片，图文彻底脱钩。
        """
        catalog_path = ROOT_DIR / "scripts" / "config" / "assets_semantic_catalog.json"
        if not catalog_path.exists():
            self.skipTest("语义资产目录不存在，图文对齐校验不适用")

        bad_storyboard = {
            "title": "图文错配分镜",
            "resolution": "16:9",
            "scenes": [
                {
                    "id": "scene_01",
                    "chapterIndex": 0,
                    "durationSec": 3.5,
                    "narration": "注意看，今天蟹老板发现金库空了",
                    "characters": [],
                    "props": [],
                },
                {
                    "id": "scene_02",
                    "chapterIndex": 1,
                    "durationSec": 4.0,
                    "narration": "海绵宝宝推开门，看到一辆崭新的自行车",
                    "requiredPropKeyword": "自行车",
                    "characters": [
                        {"id": "junior_dev", "pose": "PNG17",
                         "assetPath": "assets/bikini-bottom/characters/junior_dev/PNG17.png"}
                    ],
                    # 故意挂保险箱（默认兜底图），而非任何 bicycles 候选
                    "props": [
                        {"id": "commercial_PNG1",
                         "assetPath": "assets/bikini-bottom/props/commercial/PNG1.png",
                         "x": 0.74, "y": 0.76, "scale": 0.44, "at": 0.0, "duration": 4.0}
                    ],
                },
            ],
        }
        sb_file = self.test_path / "semantic_mismatch.json"
        sb_file.write_text(json.dumps(bad_storyboard), encoding="utf-8")

        gk = QualityGatekeeper(stage="storyboard", target_file=str(sb_file))
        code = gk.run(output_json=True)
        self.assertEqual(code, EXIT_HARD_REJECT)
        self.assertTrue(any(e["rule"] == "STORYBOARD_PROP_SEMANTIC_MISMATCH" for e in gk.errors),
                        f"应报图文语义错配，实际错误: {gk.errors}")
        self.assertGreaterEqual(gk.metrics_summary.get("semantic_mismatch_count", 0), 1)

    def test_storyboard_blacklisted_asset(self):
        """测试引用黑名单脏资产触发 STORYBOARD_BLACKLISTED_ASSET (Exit 2)"""
        catalog_path = ROOT_DIR / "scripts" / "config" / "assets_semantic_catalog.json"
        if not catalog_path.exists():
            self.skipTest("语义资产目录不存在，黑名单校验不适用")

        bad_storyboard = {
            "title": "黑名单资产分镜",
            "resolution": "16:9",
            "scenes": [
                {
                    "id": "scene_01",
                    "chapterIndex": 1,
                    "durationSec": 4.0,
                    # 台词不含具象名词，确保只触发黑名单规则，不混淆语义错配
                    "narration": "他把东西塞进了口袋",
                    "characters": [
                        {"id": "junior_dev", "pose": "PNG17",
                         "assetPath": "assets/bikini-bottom/characters/junior_dev/PNG17.png"}
                    ],
                    "props": [
                        # vehicles_PNG24 是切图残字脏资产
                        {"id": "vehicles_PNG24",
                         "assetPath": "assets/bikini-bottom/props/vehicles/PNG24.png",
                         "x": 0.74, "y": 0.76, "scale": 0.44, "at": 0.0, "duration": 4.0}
                    ],
                },
            ],
        }
        sb_file = self.test_path / "blacklisted_asset.json"
        sb_file.write_text(json.dumps(bad_storyboard), encoding="utf-8")

        gk = QualityGatekeeper(stage="storyboard", target_file=str(sb_file))
        code = gk.run(output_json=True)
        self.assertEqual(code, EXIT_HARD_REJECT)
        self.assertTrue(any(e["rule"] == "STORYBOARD_BLACKLISTED_ASSET" for e in gk.errors),
                        f"应报黑名单资产，实际错误: {gk.errors}")
        self.assertGreaterEqual(gk.metrics_summary.get("blacklisted_asset_count", 0), 1)

    def test_storyboard_invalid_duration(self):
        """测试非法 durationSec (负数/空值) 触发 HARD_REJECT (Exit 2)"""
        invalid_storyboard = {
            "title": "非法时长分镜",
            "scenes": [
                {"id": "scene_1", "durationSec": -1.0, "characters": []}
            ]
        }
        sb_file = self.test_path / "invalid_comp.json"
        sb_file.write_text(json.dumps(invalid_storyboard), encoding="utf-8")

        gk = QualityGatekeeper(stage="storyboard", target_file=str(sb_file))
        code = gk.run(output_json=True)
        self.assertEqual(code, EXIT_HARD_REJECT)
        self.assertTrue(any(e["rule"] == "SCENE_DURATION_INVALID" for e in gk.errors))

    # -------------------------------------------------------------
    # Stage 4: 渲染成片与交付物门禁测试
    # -------------------------------------------------------------
    def test_render_missing_artifacts(self):
        """测试空目录或缺失成片时触发 HARD_REJECT (Exit 2)"""
        empty_out_dir = self.test_path / "output_empty"
        empty_out_dir.mkdir(exist_ok=True)

        gk = QualityGatekeeper(stage="render", target_file=str(empty_out_dir))
        code = gk.run(output_json=True)
        self.assertEqual(code, EXIT_HARD_REJECT)
        self.assertTrue(any(e["rule"] == "DELIVERABLE_VIDEO_MISSING" for e in gk.errors))

    def test_render_complete_artifacts(self):
        """测试四件套齐全且视频合法的交付物目录：应返回 PASS (Exit 0)"""
        out_dir = self.test_path / "output_full"
        out_dir.mkdir(exist_ok=True)

        video = out_dir / "video.mp4"
        # 使用 ffmpeg 生成一个 11 秒的真实合法 1080P MP4 视频
        import subprocess
        cmd = [
            "ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=size=1920x1080:rate=30",
            "-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=44100",
            "-t", "11", "-c:v", "libx264", "-b:v", "2500k", "-pix_fmt", "yuv420p", "-c:a", "aac",
            str(video)
        ]
        subprocess.run(cmd, capture_output=True, check=True)
        
        c916 = out_dir / "cover_9_16.png"
        c916.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 1024)
        
        c169 = out_dir / "cover_16_9.png"
        c169.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 1024)
        
        from social_package import generate_package
        generate_package(
            "注意看，今天蟹老板清点金库时发现授权被滥用。\n记住定期排查撤销闲置权限。",
            main_title="无限授权防坑指南",
            out_dir=str(out_dir),
        )

        gk = QualityGatekeeper(stage="render", target_file=str(out_dir))
        code = gk.run(output_json=True)
        self.assertEqual(code, EXIT_PASS)
        self.assertTrue(gk.metrics_summary.get("social_package_passed"))

        # 验证缺失 cover_9_16.png 时触发 DELIVERABLE_COVER_9_16_MISSING
        c916.unlink()
        gk_missing_cov = QualityGatekeeper(stage="render", target_file=str(out_dir))
        self.assertEqual(gk_missing_cov.run(output_json=True), EXIT_HARD_REJECT)
        self.assertTrue(any(e["rule"] == "DELIVERABLE_COVER_9_16_MISSING" for e in gk_missing_cov.errors))

        # 验证全局 verify_delivery.py --summary 输出紧凑单行 JSON（含真实双安全区封面）
        from PIL import Image
        Image.new("RGB", (1080, 1920), (10, 10, 10)).save(c916, format="PNG")
        Image.new("RGB", (1920, 1080), (10, 10, 10)).save(c169, format="PNG")
        inspect_script = GLOBAL_SKILLS / "hyperframes-render-verify" / "scripts" / "verify_delivery.py"
        proc_ins = subprocess.run(
            [
                sys.executable, str(inspect_script), str(video),
                "--width", "1920", "--height", "1080", "--fps", "30",
                "--cover-9-16", str(c916), "--cover-16-9", str(c169),
                "--social-pack", str(out_dir / "发布文案包.md"), "--summary",
            ],
            capture_output=True, text=True, encoding="utf-8", check=True,
        )
        ins_compact = json.loads(proc_ins.stdout.strip())
        assert ins_compact["ok"] is True
        assert ins_compact["cover_9_16_ok"] is True and ins_compact["cover_16_9_ok"] is True and ins_compact["social_pack_passed"] is True
        assert "platforms" not in ins_compact

    def test_social_stage_roundtrip_pass_and_reject(self):
        """测试独立 social 阶段对已落盘 发布文案包.md 的往返解析与 5 平台硬规则拦截"""
        from social_package import generate_package

        pkg_file = Path(generate_package(
            "注意看，今天蟹老板清点金库时发现授权被滥用。\n记住定期排查撤销闲置权限。",
            main_title="无限授权防坑指南",
            out_dir=str(self.test_path),
        ))

        gk_ok = QualityGatekeeper(stage="social", target_file=str(pkg_file))
        self.assertEqual(gk_ok.run(output_json=True), EXIT_PASS)

        # 破坏快手分栏（塞入超长合并文案）+ 外显注入 Web3
        bad_md = pkg_file.read_text(encoding="utf-8").replace(
            "### 2.2 快手 (`kuaishou`)\n",
            "### 2.2 快手 (`kuaishou`)\n",
        )
        # 在 B站标签中注入 web3 与 #
        bad_md = bad_md.replace("商业思维,", "#web3,商业思维,", 1)
        pkg_file.write_text(bad_md, encoding="utf-8")

        gk_bad = QualityGatekeeper(stage="social", target_file=str(pkg_file))
        self.assertEqual(gk_bad.run(output_json=True), EXIT_HARD_REJECT)
        rules = {e["rule"] for e in gk_bad.errors}
        self.assertIn("EXPLICIT_WEB3_FORBIDDEN", rules)
        self.assertIn("BILI_TAG_CONTAINS_HASH", rules)

        # 显式放行 Web3 时，EXPLICIT_WEB3_FORBIDDEN 消失，但 BILI_TAG_CONTAINS_HASH 仍硬拦
        gk_allow = QualityGatekeeper(stage="social", target_file=str(pkg_file), allow_web3=True)
        self.assertEqual(gk_allow.run(output_json=True), EXIT_HARD_REJECT)
        rules_allow = {e["rule"] for e in gk_allow.errors}
        self.assertNotIn("EXPLICIT_WEB3_FORBIDDEN", rules_allow)
        self.assertIn("BILI_TAG_CONTAINS_HASH", rules_allow)

class TestScriptClicheAndRhythmRules(unittest.TestCase):
    """Gate 1 追加规则（2026-12-09）：营销号开场 / 引流结尾 / AI 总结腔 / 模板腔 / 句号密度。

    每条规则都覆盖通过与失败两条路径；夹具统一满足结构门禁（行数/字数/CV/TTR），
    确保断言只观测被测规则，不被结构类 error 混淆。
    """

    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="test_gk_cliche_")
        self.test_path = Path(self.test_dir)

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    # 长短句交替的合格底稿（CV/TTR 均达标），first / last / extra 可按用例替换
    BASE_BODY = [
        "注意看，今天蟹老板清点金库时差点晕过去",     # 19
        "他慌了",                                      # 3
        "昨晚他随手从历史流水里复制了个收款号",         # 18
        "只差中间几个字母",                            # 8
        "痞老板早就伪造了头尾六位一模一样的假号",       # 18
        "一按确认，整箱金币瞬间飞进海霸王口袋",         # 18
        "派大星蹲在门口数硬币全程没看懂发生了啥",       # 19
        "珊迪冲进来一查记录当场揪出这招地址投毒",       # 19
        "记住转账千万别图省事直接抄流水",               # 16
        "把常用供货方存进白名单",                      # 10
        "核对中间字符，守住你的每一枚金币",             # 16
        "比奇堡的居民们也学会了互相提醒防范",           # 17
    ]

    def _write(self, name: str, text: str) -> Path:
        f = self.test_path / name
        f.write_text(text, encoding="utf-8")
        return f

    def _run(self, text: str, **kw):
        f = self._write("case.txt", text)
        gk = QualityGatekeeper(stage="script", target_file=str(f), **{"auto_heal": False, **kw})
        return gk, gk.run(output_json=True)

    def _rules(self, gk) -> set:
        return {e["rule"] for e in gk.errors}

    def _body(self, first: str = None, last: str = None, extra: list = None) -> str:
        lines = list(self.BASE_BODY)
        if first is not None:
            lines[0] = first
        if last is not None:
            lines[-1] = last
        if extra:
            lines.extend(extra)
        return "\n".join(lines) + "\n"

    # -- 夹具自检 ------------------------------------------------------
    def test_fixture_baseline_is_clean(self):
        """前置自检：底稿本身不得触发任何新增规则或结构类 error。"""
        gk, code = self._run(self._body())
        self.assertEqual(code, EXIT_PASS, f"底稿应 PASS，实际 errors={gk.errors}")
        self.assertFalse([e for e in gk.errors if e["rule"].startswith("SCRIPT_")])

    # -- SCRIPT_FORBIDDEN_OPENER ---------------------------------------
    def test_forbidden_opener_rejected(self):
        """失败路径：开篇第一句是「今天给大家分享」必须硬拦。"""
        gk, code = self._run(self._body(first="今天给大家分享一个地址投毒的故事"))
        self.assertEqual(code, EXIT_HARD_REJECT)
        self.assertIn("SCRIPT_FORBIDDEN_OPENER", self._rules(gk))

    def test_forbidden_opener_question_form_rejected(self):
        """失败路径：「你知道…吗」式设问开场同样必须硬拦。"""
        gk, _ = self._run(self._body(first="你知道地址投毒是什么吗"))
        self.assertIn("SCRIPT_FORBIDDEN_OPENER", self._rules(gk))

    def test_opener_only_checked_on_first_line(self):
        """边界：同样的句式出现在第 3 行不算开场，不得误报。"""
        lines = list(self.BASE_BODY)
        lines[2] = "今天给大家分享一个地址投毒的故事"
        gk, _ = self._run("\n".join(lines) + "\n")
        self.assertNotIn("SCRIPT_FORBIDDEN_OPENER", self._rules(gk))

    def test_opener_boundary_short_question_not_matched(self):
        """边界：「你知道吗」超过 15 字上限时不命中开场规则（避免误伤长句）。"""
        long_q = "你知道为什么只差中间几个字母就能把钱全搬走吗"
        self.assertGreater(len(long_q), 15)
        gk, _ = self._run(self._body(first=long_q))
        self.assertNotIn("SCRIPT_FORBIDDEN_OPENER", self._rules(gk))

    def test_forbidden_opener_after_comment_header_rejected(self):
        """失败路径（QA 缺陷 2）：首行是 `# 标题` 注释时，第二句的营销号开场白仍必须硬拦。

        旧实现只取物理首行，注释/空行开头的文稿可以整条绕过 SCRIPT_FORBIDDEN_OPENER。
        """
        text = "# 地址投毒选题\n今天给大家分享一个地址投毒的故事\n" + "\n".join(self.BASE_BODY[1:]) + "\n"
        gk, code = self._run(text)
        self.assertEqual(code, EXIT_HARD_REJECT)
        self.assertIn("SCRIPT_FORBIDDEN_OPENER", self._rules(gk))

    def test_forbidden_opener_after_leading_blank_line_rejected(self):
        """失败路径（QA 缺陷 2 边界）：开头有空行时同样不得漏检。"""
        text = "\n\n" + self._body(first="今天给大家分享一个地址投毒的故事")
        gk, _ = self._run(text)
        self.assertIn("SCRIPT_FORBIDDEN_OPENER", self._rules(gk))

    # -- SCRIPT_FORBIDDEN_CLOSER ---------------------------------------
    def test_forbidden_closer_rejected(self):
        """失败路径：结尾引流话术必须硬拦。"""
        gk, code = self._run(self._body(last="关注我了解更多防坑技巧"))
        self.assertEqual(code, EXIT_HARD_REJECT)
        self.assertIn("SCRIPT_FORBIDDEN_CLOSER", self._rules(gk))

    def test_forbidden_closer_mid_script_also_rejected(self):
        """失败路径：引流话术出现在中间行同样必须硬拦（不限结尾）。"""
        lines = list(self.BASE_BODY)
        lines[5] = "关注我了解更多"
        gk, _ = self._run("\n".join(lines) + "\n")
        self.assertIn("SCRIPT_FORBIDDEN_CLOSER", self._rules(gk))

    def test_no_closer_passes(self):
        """通过路径：结尾给可执行动作，不得误报。"""
        gk, _ = self._run(self._body(last="核对中间字符再点确认"))
        self.assertNotIn("SCRIPT_FORBIDDEN_CLOSER", self._rules(gk))

    # -- SCRIPT_AI_CLICHE_PATTERN --------------------------------------
    def test_ai_cliche_each_phrase_rejected(self):
        """失败路径：四种 AI 总结腔/鸡汤腔逐一必须硬拦。"""
        for phrase in ("总而言之", "简而言之", "你值得更好的", "相信只要你坚持"):
            gk, _ = self._run(self._body(extra=[phrase + "，这就是地址投毒的套路"]))
            self.assertIn("SCRIPT_AI_CLICHE_PATTERN", self._rules(gk), phrase)

    def test_no_ai_cliche_passes(self):
        """通过路径：口语化过渡不命中。"""
        gk, _ = self._run(self._body(extra=["说白了，这就是地址投毒的套路"]))
        self.assertNotIn("SCRIPT_AI_CLICHE_PATTERN", self._rules(gk))

    def test_cliche_survives_auto_heal(self):
        """回归：自愈引擎平替不掉无替换词的套话时，不得把该 error 洗白成 AUTO_HEALED。"""
        gk = QualityGatekeeper(stage="script", target_file=str(self._write("heal.txt", self._body(
            last="关注我了解更多"))), auto_heal=True)
        code = gk.run(output_json=True)
        self.assertEqual(code, EXIT_HARD_REJECT)
        self.assertIn("SCRIPT_FORBIDDEN_CLOSER", self._rules(gk))

    # -- 「不是…而是…」模板腔 ------------------------------------------
    def test_negation_overuse_warns_at_three(self):
        """失败路径（warning）：同一篇出现 3 次「不是…而是」必须告警。"""
        text = self._body(extra=[
            "这不是失误而是设计",
            "不是他笨而是套路深",
            "不是运气差而是没核对",
        ])
        gk, _ = self._run(text)
        self.assertTrue(any("不是" in w for w in gk.warnings), gk.warnings)
        self.assertEqual(gk.metrics_summary.get("negation_pattern_count"), 3)

    def test_negation_twice_does_not_warn(self):
        """边界：2 次不告警（阈值是 >= 3）。"""
        text = self._body(extra=["这不是失误而是设计", "不是他笨而是套路深"])
        gk, _ = self._run(text)
        self.assertFalse(any("不是…而是" in w or "句式出现" in w for w in gk.warnings))
        self.assertEqual(gk.metrics_summary.get("negation_pattern_count"), 2)

    # -- SCRIPT_PERIOD_RATIO_HIGH --------------------------------------
    def test_period_ratio_warns_when_internal_periods_dominate(self):
        """失败路径（warning）：句中句号远多于逗号（> 0.3）必须告警。"""
        lines = [
            "注意看，蟹老板清点金库。差点晕过去",
            "他慌了。整箱金币。全飞了",
            "痞老板伪造假号。只差中间几个字母",
            "珊迪冲进来一查记录。当场揪出地址投毒",
            "记住转账。千万别图省事。直接抄流水",
            "把常用供货方。存进白名单",
        ]
        gk, _ = self._run("\n".join(lines) + "\n")
        self.assertTrue(any("句中句号/逗号比" in w for w in gk.warnings), gk.warnings)
        self.assertGreater(gk.metrics_summary.get("period_over_comma"), 0.3)

    def test_period_ratio_warns_when_zero_commas(self):
        """边界：逗号为 0 而句中句号 > 0 时比值无穷大，同样必须告警。"""
        lines = [
            "注意看。蟹老板清点金库。差点晕过去",
            "他慌了。整箱金币。全飞了",
            "痞老板伪造假号。只差中间几个字母",
            "珊迪冲进来一查记录。当场揪出地址投毒",
            "记住转账。千万别图省事。直接抄流水",
            "把常用供货方。存进白名单",
        ]
        gk, _ = self._run("\n".join(lines) + "\n")
        self.assertTrue(any("逗号为 0" in w for w in gk.warnings), gk.warnings)
        self.assertIsNone(gk.metrics_summary.get("period_over_comma"))

    def test_period_ratio_silent_for_comma_style(self):
        """通过路径：全逗号连接、只在段末收尾的稿件不得告警。"""
        gk, _ = self._run(self._body())
        self.assertFalse(any("句中句号/逗号比" in w for w in gk.warnings))

    def test_period_ratio_skipped_for_short_scripts(self):
        """边界：< 5 行的短稿不判定句号密度，避免噪音。"""
        gk, _ = self._run("注意看。蟹老板。金库空了\n他慌了\n一按确认全飞了\n记住核对中间字符\n")
        self.assertFalse(any("句中句号/逗号比" in w for w in gk.warnings))


class TestUnsafeApprovalCta(unittest.TestCase):
    """授权/代扣/空投题材的「停顿后再点确认」自相矛盾 CTA（warning，不阻断）。"""

    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="test_gk_cta_")
        self.test_path = Path(self.test_dir)

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    BASE_BODY = [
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
    ]

    def _run(self, extra_line: str, topic_word: str = "空投"):
        body = list(self.BASE_BODY)
        # 让题材关键词落在正文里（不含条件措辞），确保只由被测行决定结论
        body[3] = f"这就是{topic_word}骗局的老套路"
        lines = body + [extra_line]
        f = self.test_path / "case.txt"
        f.write_text("\n".join(lines) + "\n", encoding="utf-8")
        gk = QualityGatekeeper(stage="script", target_file=str(f), auto_heal=False)
        gk.run(output_json=True)
        return gk

    @staticmethod
    def _cta_hits(gk):
        return [w for w in gk.warnings if "SCRIPT_UNSAFE_APPROVAL_CTA" in w]

    def test_unsafe_cta_warns(self):
        """失败路径：题材命中 + 「停三秒再点确认」且无拒绝措辞 → 必须告警。"""
        gk = self._run("这个空投页面，停顿三秒再点确认就行")
        hits = self._cta_hits(gk)
        self.assertTrue(hits, gk.warnings)
        self.assertEqual(gk.metrics_summary.get("unsafe_approval_cta_count"), 1)

    def test_unsafe_cta_is_warning_only_and_does_not_block(self):
        """边界：命中时只能产生 warning，不得把稿件打成 HARD_REJECT。"""
        gk = self._run("这个空投页面，停顿三秒再点确认就行")
        self.assertEqual(len(gk.errors), 0, gk.errors)
        self.assertEqual({e["rule"] for e in gk.errors}, set())

    def test_conditional_phrasing_does_not_warn(self):
        """通过路径：同一行带「决定/是否」等条件措辞 → 条件式表达，不告警。"""
        gk = self._run("这个空投页面，先停三秒，再决定要不要点确认")
        self.assertEqual(self._cta_hits(gk), [], gk.warnings)

    def test_refusal_words_suppress_warning(self):
        """边界：拒绝类措辞逐个都应豁免，避免误伤安全写法。"""
        for guard in ("取消", "拒绝", "别点", "不点", "是否"):
            with self.subTest(guard=guard):
                gk = self._run(f"这个空投页面，停三秒再点确认之前先{guard}")
                self.assertEqual(self._cta_hits(gk), [], (guard, gk.warnings))

    def test_non_scam_topic_does_not_warn(self):
        """边界：题材关键词完全不命中时，同样的 CTA 不告警（避免误伤普通指引）。"""
        body = list(self.BASE_BODY)
        body[3] = "这就是普通转账的常规流程"
        f = self.test_path / "no_topic.txt"
        f.write_text("\n".join(body + ["转账页面，停三秒再点确认"]) + "\n", encoding="utf-8")
        gk = QualityGatekeeper(stage="script", target_file=str(f), auto_heal=False)
        gk.run(output_json=True)
        self.assertEqual(self._cta_hits(gk), [], gk.warnings)

    def test_every_topic_keyword_triggers(self):
        """边界：授权 / 代扣 / 空投 三个题材词都必须能触发。"""
        for word in ("授权", "代扣", "空投"):
            gk = self._run("这个页面，停顿三秒再点确认就行", topic_word=word)
            self.assertTrue(self._cta_hits(gk), word)


class TestSocialDuplicatePlatformTitles(unittest.TestCase):
    """国内多平台标题完全雷同告警（warning，不阻断）。"""

    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="test_gk_duptitle_")
        self.test_path = Path(self.test_dir)

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    NARRATION = "注意看，今天蟹老板清点金库时发现授权被滥用。\n记住定期排查撤销闲置权限。"

    @staticmethod
    def _dup_hits(gk):
        return [w for w in gk.warnings if "SOCIAL_DUPLICATE_PLATFORM_TITLES" in w]

    def test_diverse_titles_do_not_warn(self):
        """通过路径：各平台标题互不相同时不得告警。"""
        from social_package import generate_package

        pkg = generate_package(self.NARRATION, main_title="无限授权防坑指南",
                               out_dir=str(self.test_path / "diverse"))
        gk = QualityGatekeeper(stage="social", target_file=str(pkg))
        gk.run(output_json=True)
        self.assertEqual(self._dup_hits(gk), [], gk.warnings)

    def test_three_identical_titles_warn(self):
        """失败路径：3 个平台标题一字不差 → 必须告警，且不阻断。"""
        from social_package import generate_package

        pkg = generate_package(
            self.NARRATION, main_title="无限授权防坑指南",
            out_dir=str(self.test_path / "dup"),
            platform_overrides={
                "douyin": {"title": "同一个标题"},
                "xiaohongshu": {"title": "同一个标题"},
                "bilibili": {"title": "同一个标题"},
            },
        )
        gk = QualityGatekeeper(stage="social", target_file=str(pkg))
        code = gk.run(output_json=True)

        hits = self._dup_hits(gk)
        self.assertTrue(hits, gk.warnings)
        self.assertIn("3 个平台", hits[0])
        self.assertEqual(len(gk.errors), 0, gk.errors)
        self.assertEqual(code, EXIT_PASS)

    def test_two_identical_titles_do_not_warn(self):
        """边界：只有 2 个平台雷同（阈值是 >= 3）不得告警。"""
        from social_package import generate_package

        pkg = generate_package(
            self.NARRATION, main_title="无限授权防坑指南",
            out_dir=str(self.test_path / "two"),
            platform_overrides={
                "douyin": {"title": "同一个标题"},
                "xiaohongshu": {"title": "同一个标题"},
            },
        )
        gk = QualityGatekeeper(stage="social", target_file=str(pkg))
        gk.run(output_json=True)
        self.assertEqual(self._dup_hits(gk), [], gk.warnings)

    def test_duplicate_check_reads_short_title_field(self):
        """边界：视频号只有 short_title 字段，也必须参与雷同判定。"""
        gk = QualityGatekeeper(stage="social", target_file=str(self.test_path / "x.md"))
        report = {
            "parsed": {
                "douyin": {"title": "同一个标题"},
                "xiaohongshu": {"title": "同一个标题"},
                "shipinhao": {"short_title": "同一个标题"},
            }
        }
        gk._audit_duplicate_platform_titles(report)
        self.assertTrue(self._dup_hits(gk), gk.warnings)

    def test_duplicate_check_ignores_blank_titles(self):
        """边界：空标题不得参与雷同统计（否则缺字段会被误判成复制粘贴）。"""
        gk = QualityGatekeeper(stage="social", target_file=str(self.test_path / "y.md"))
        report = {
            "parsed": {
                "douyin": {"title": ""},
                "xiaohongshu": {"title": "   "},
                "bilibili": {"title": ""},
            }
        }
        gk._audit_duplicate_platform_titles(report)
        self.assertEqual(self._dup_hits(gk), [], gk.warnings)


class TestTimelineTimingSource(unittest.TestCase):
    """Gate 2 追加规则：估算式 timingSource 硬拦（2026-12-09）。"""

    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="test_gk_timing_")
        self.test_path = Path(self.test_dir)

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def _timeline(self, name: str, sources: list) -> Path:
        rows = [
            {
                "index": i + 1,
                "id": f"scene_{i + 1:02d}",
                "narration": f"第{i + 1}句",
                "startSec": round(i * 3.0, 2),
                "durationSec": 2.5,
                "audioPath": f"output/current/audio/scene_{i + 1:03d}.mp3",
                "timingSource": src,
            }
            for i, src in enumerate(sources)
        ]
        p = self.test_path / name
        p.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        return p

    # -- validate_timeline_timing_source -------------------------------
    def test_real_timing_sources_pass(self):
        """通过路径：whisper / qwen3-colab-srt 等真实来源 0 违规。"""
        p = self._timeline("ok.json", ["whisper", "qwen3-colab-srt", "whisper"])
        self.assertEqual(validate_timeline_timing_source(p), [])

    def test_each_estimated_source_is_rejected(self):
        """失败路径：estimated / char_weight / fallback / heuristic 逐一必须拦下。"""
        for bad in ("estimated", "char-weight-fallback", "char_weight", "HEURISTIC", "fallback"):
            p = self._timeline("bad.json", ["whisper", bad])
            findings = validate_timeline_timing_source(p)
            self.assertTrue(findings, bad)
            self.assertEqual(findings[0]["rule"], "AUDIO_ESTIMATED_TIMING_FORBIDDEN", bad)

    def test_allow_estimated_overrides(self):
        """边界：allow_estimated=True 时放行（仅调试历史素材）。"""
        p = self._timeline("bad.json", ["char-weight-fallback"])
        self.assertEqual(validate_timeline_timing_source(p, allow_estimated=True), [])

    def test_dict_wrapped_scenes_supported(self):
        """边界：{"scenes": [...]} 形态同样识别。"""
        p = self.test_path / "wrapped.json"
        p.write_text(json.dumps({"scenes": [{"id": "s1", "timingSource": "char-weight-fallback"}]},
                                ensure_ascii=False), encoding="utf-8")
        self.assertTrue(validate_timeline_timing_source(p))

    def test_missing_timeline_reports_unreadable(self):
        """失败路径：文件不存在时给出可读错误而非抛异常。"""
        findings = validate_timeline_timing_source(self.test_path / "nope.json")
        self.assertEqual(findings[0]["rule"], "AUDIO_TIMELINE_UNREADABLE")

    def test_corrupt_json_reports_unreadable(self):
        """失败路径：非法 JSON 给出可读错误。"""
        p = self.test_path / "broken.json"
        p.write_text("{not json", encoding="utf-8")
        self.assertEqual(validate_timeline_timing_source(p)[0]["rule"], "AUDIO_TIMELINE_UNREADABLE")

    def test_scene_without_timing_source_is_tolerated(self):
        """边界：老 timeline 没有 timingSource 字段时不误报（只拦显式估算值）。"""
        p = self.test_path / "legacy.json"
        p.write_text(json.dumps([{"index": 1, "id": "s1"}], ensure_ascii=False), encoding="utf-8")
        self.assertEqual(validate_timeline_timing_source(p), [])

    # -- audit_audio 集成 ----------------------------------------------
    def test_audit_audio_stage_on_timeline_json_directly(self):
        """失败路径：--stage audio --file <timeline.json> 直接命中估算来源必须 HARD_REJECT。"""
        p = self._timeline("direct.json", ["char-weight-fallback"])
        gk = QualityGatekeeper(stage="audio", target_file=str(p))
        code = gk.run(output_json=True)
        self.assertEqual(code, EXIT_HARD_REJECT)
        self.assertTrue(any(e["rule"] == "AUDIO_ESTIMATED_TIMING_FORBIDDEN" for e in gk.errors))

    def test_audit_audio_stage_on_real_timeline_passes_timing_gate(self):
        """通过路径：真实来源的 timeline.json 不产生时间轴类 error。"""
        p = self._timeline("real.json", ["whisper", "whisper"])
        gk = QualityGatekeeper(stage="audio", target_file=str(p))
        gk.run(output_json=True)
        self.assertFalse([e for e in gk.errors if e["rule"].startswith("AUDIO_ESTIMATED")])

    def test_audit_audio_picks_up_sibling_timeline(self):
        """失败路径：传切片目录时自动校验同级 timeline.json。"""
        slices = self.test_path / "audio"
        slices.mkdir()
        self._timeline("timeline.json", ["char-weight-fallback"])
        # _timeline 写在 test_path 下，这里改名到 slices 同级
        (self.test_path / "timeline.json").replace(slices / "timeline.json")

        gk = QualityGatekeeper(stage="audio", target_file=str(slices))
        gk.run(output_json=True)
        self.assertTrue(any(e["rule"] == "AUDIO_ESTIMATED_TIMING_FORBIDDEN" for e in gk.errors))

    def test_allow_estimated_timing_flag_constructor(self):
        """边界：构造参数 allow_estimated_timing=True 时放行。"""
        p = self._timeline("flag.json", ["char-weight-fallback"])
        gk = QualityGatekeeper(stage="audio", target_file=str(p), allow_estimated_timing=True)
        gk.run(output_json=True)
        self.assertFalse([e for e in gk.errors if e["rule"] == "AUDIO_ESTIMATED_TIMING_FORBIDDEN"])


class TestRiskRuleEngine(unittest.TestCase):
    """风控规则引擎回归：防止裸子串匹配的四类缺陷复发。

    本组用例直接源自 2026-09-27 在**真实产线文案**上实测到的误伤与漏判，
    每条都有明确的「改造前行为」注释，改造后必须保持修复状态。
    """

    RISK_LINE = "私钥冷钱包离线保管好"
    # 直取真实误伤原文（content/草稿/视频/2026-06-23-赛勒抄底-口播稿.md L32）：
    # 该句同时含「币圈」与「不构成买卖建议 / 仓位管理」，用于验证免责声明白名单真实生效。
    DISCLAIMER_LINE = "币圈波动极大，请严格做好仓位管理，DYOR"

    @classmethod
    def setUpClass(cls):
        cls.rules_path = GLOBAL_SKILLS / "biqiaobao-script-writer" / "configs" / "lint_rules.json"
        cls.rules = json.loads(cls.rules_path.read_text(encoding="utf-8"))
        cls.engine = RuleEngine(cls.rules)

    def setUp(self):
        self.test_dir = tempfile.mkdtemp(prefix="test_risk_engine_")
        self.test_path = Path(self.test_dir)

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    @staticmethod
    def _valid_script(var_line: str = "") -> str:
        """构造满足 Gate 1 全部结构约束的合格文案。

        必须同时满足：分句数 3~40、总字数 60~720、且 CV 方差 >= 0.35
        （门禁要求句长错落，故刻意采用长短句交替，避免误触 ANTI_AI_CV_VARIANCE_FAIL）。
        """
        base = [
            "注意看，今天蟹老板突然发现金库空了",     # 17
            "他慌了",                                  # 4
            "海绵宝宝赶紧跑过来帮忙仔细核对账本记录", # 20
            "章鱼哥翻了个白眼",                        # 9
            "原来他们遇到了一条暗中的钓鱼链接陷阱",   # 19
            "珊迪启动了应急排查机制",                  # 12
            "派大星拿着空钱包坐在地上哇哇大哭",       # 17
            "蟹老板这才意识到盲目点击链接有多么危险", # 20
            var_line or "大家一起升级保险箱做好资产防护",  # ~17
            "记住不明链接坚决拒绝点击并定期排查",     # 18
            "他决定以后每天都检查一遍账本明细",       # 17
            "比奇堡的居民们也学会了互相提醒防范",     # 18
        ]
        return "\n".join(base) + "\n"

    def _run(self, text: str, **kw):
        f = self.test_path / "case.txt"
        f.write_text(text, encoding="utf-8")
        gk = QualityGatekeeper(stage="script", target_file=str(f),
                               **{"auto_heal": False, **kw})
        return gk, gk.run(output_json=True), f

    # -- 误伤防护（真实产线实测案例）------------------------------------
    def test_fixture_meets_gate1_structure(self):
        """前置自检：夹具本身必须通过结构与 CV 门禁，否则后续用例结论无效"""
        f = self.test_path / "fixture.txt"
        f.write_text(self._valid_script(self.RISK_LINE), encoding="utf-8")
        gk = QualityGatekeeper(stage="script", target_file=str(f), auto_heal=False)
        gk.run(output_json=True)
        self.assertFalse([e for e in gk.errors if e["rule"].startswith("SCRIPT_")],
                         "夹具不应触发结构类门禁: %s" % gk.errors)
        self.assertFalse([e for e in gk.errors if e["rule"] == "ANTI_AI_CV_VARIANCE_FAIL"],
                         "夹具 CV=%s 未达 0.35" % gk.metrics_summary.get("cv"))

    def test_safety_education_not_blocked(self):
        """安全科普句「冷钱包」不得被阻断（改造前：误判违禁并改写成「离线硬件存储」）"""
        gk, code, _ = self._run(self._valid_script(self.RISK_LINE))
        self.assertNotEqual(code, EXIT_HARD_REJECT)
        self.assertFalse([e for e in gk.errors if e["rule"] == "FORBIDDEN_COMPLIANCE_WORDS"])
        self.assertGreaterEqual(gk.metrics_summary.get("risk_exempted", 0), 1,
                                "应至少产生 1 处白名单豁免")

    def test_disclaimer_not_blocked(self):
        """风险免责声明不得被阻断（改造前：实测误伤 2026-06-23 赛勒抄底口播稿 L32）"""
        gk, code, _ = self._run(self._valid_script(self.DISCLAIMER_LINE))
        self.assertNotEqual(code, EXIT_HARD_REJECT)
        self.assertFalse([e for e in gk.errors if e["rule"] == "FORBIDDEN_COMPLIANCE_WORDS"])
        self.assertGreaterEqual(gk.metrics_summary.get("risk_exempted", 0), 1,
                                "「币圈」应被 wl.disclaimer 豁免")

    def test_whitelist_does_not_leak_across_lines(self):
        """白名单豁免窗口不得跨行串扰（实测曾把相邻行「买币」错误豁免，导致自愈被跳过）"""
        findings = self.engine.scan("代码审计很重要\n他在集市上买币进货海草\n")
        maibi = [f for f in findings if f.match == "买币"]
        self.assertTrue(maibi, "「买币」应被引擎命中")
        self.assertEqual(maibi[0].exempted_by, "",
                         "「买币」位于另一行，不应被上一行的「代码审计」豁免")

    # -- 漏判修复 -------------------------------------------------------
    def test_case_insensitive_variants_detected(self):
        """英文缩写大小写变体必须命中（改造前：只认大写 MEV/DeFi/DEX，小写全漏判）"""
        for probe, expect in [("mev", "mev"), ("Mev", "Mev"), ("DEFI", "DEFI"),
                              ("DeFi", "DeFi"), ("dex", "dex"), ("cex", "cex")]:
            hits = [f.match for f in self.engine.scan("关于 %s 的机制解析" % probe)]
            self.assertIn(expect, hits, "变体 %s 应被命中" % probe)
        # Web3 留给 AI 按平台/语境自行语义决策，词库不做机械一刀切阻断
        self.assertFalse(any(f.is_blocking for f in self.engine.scan("Web3 商业科普介绍")))

    def test_word_boundary_avoids_false_positive(self):
        """词界保护：LPGA 不得被 LP 误伤（改造前：裸子串 `\"LP\" in text` 必然误判）"""
        hits = [f.match for f in self.engine.scan("LPGA 高尔夫赛事年度回顾")]
        self.assertNotIn("LP", hits)

    def test_true_violation_still_blocked(self):
        """真违禁内容必须仍被阻断（确认豁免没有把闸门整体放宽）"""
        gk, code, _ = self._run(self._valid_script("蟹老板在币圈炒币暴富稳赚不赔"))
        self.assertEqual(code, EXIT_HARD_REJECT)
        self.assertTrue(any(e["rule"] == "FORBIDDEN_COMPLIANCE_WORDS" for e in gk.errors))

    # -- 热扩容 ---------------------------------------------------------
    def test_add_rule_hot_extension(self):
        """--add-rule 动态注入规则：不修改源码即可新增风控词"""
        gk, code, _ = self._run(
            self._valid_script("比奇堡新出的传销盘项目千万别碰"),
            extra_rules=[{"id": "cli.test.chuanxiao", "title": "传销盘",
                          "severity": "critical", "action": "heal",
                          "pattern": "传销盘", "replacement": "违规项目",
                          "group": "cli.dynamic"}])
        self.assertEqual(code, EXIT_HARD_REJECT)
        self.assertTrue(any(e["rule"] == "FORBIDDEN_COMPLIANCE_WORDS" for e in gk.errors))

    def test_add_rule_absent_by_default(self):
        """对照组：不注入规则时，同一文案不得被阻断（证明上一条确实由注入规则触发）"""
        gk, code, _ = self._run(self._valid_script("比奇堡新出的传销盘项目千万别碰"))
        self.assertNotEqual(code, EXIT_HARD_REJECT)

    def test_ignore_whitelist_reproduces_false_positive(self):
        """--ignore 临时禁用白名单：可复现误伤，证明白名单确实在生效。

        注意：「冷钱包」为 medium 级（可平替、非硬违禁），因此**禁用白名单也不会阻断**——
        真正的可观测差异是「豁免失效」，即豁免数归零且该命中转为可改写（should_heal=True）。
        """
        text = self._valid_script(self.RISK_LINE)
        normal = [f for f in self.engine.scan(text) if f.match == "冷钱包"]
        self.assertTrue(normal, "「冷钱包」应被引擎命中")
        self.assertEqual(normal[0].exempted_by, "wl.safety.education",
                         "安全科普语境下「冷钱包」应被豁免")
        self.assertFalse(normal[0].should_heal, "被豁免的命中不应参与改写")

        ignored_engine = RuleEngine(self.rules, disabled_whitelists=["wl.safety.education"])
        ignored = [f for f in ignored_engine.scan(text) if f.match == "冷钱包"]
        self.assertEqual(ignored[0].exempted_by, "", "禁用白名单后不应再豁免")
        self.assertTrue(ignored[0].should_heal, "禁用白名单后应恢复为可改写")
        # 且改写会真实发生（证明豁免确实在阻止改写）
        healed, applied = ignored_engine.apply_heal(text)
        self.assertIn("冷钱包", [f.match for f in applied])
        self.assertNotIn("冷钱包", healed)

    # -- 规则库自身完整性 ------------------------------------------------
    def test_rule_integrity(self):
        """规则库结构自检：无重复 id、正则可编译、severity/action 合法"""
        self.assertEqual(validate_rules(self.rules), [])


if __name__ == "__main__":
    unittest.main()

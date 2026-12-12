"""封面文字合规校验回归测试：严禁在封面上出现 Web3/web3。"""
import json
import sys
from pathlib import Path

import pytest

TOOLS_DIR = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS_DIR))

import composite_cover as cc  # noqa: E402


@pytest.mark.parametrize(
    "bad_text",
    [
        "Web3真相",
        "web3科普",
        "WEB3",
        "什么是 Web 3",
        "$100瞬间蒸发",
        "＄500瞬间蒸发",
        "₿崩盘真相",
        "BTC暴跌",
        "什么是DeFi",
        "出U被冻卡",
        "永续合约爆仓",
        "庄家砸盘真相",
        "资金池崩了",
        "土狗归零",
        "炒币陷阱",
        "一夜暴富",
        "稳赚不赔",
        "交易所跑路",
    ],
)
def test_cover_rejects_web3_text(tmp_path, bad_text):
    """正常阻断：封面标题含 Web3/$/＄/₿/涉币或收益承诺高危词时必须直接报错拒出图。"""
    out = tmp_path / "out.png"
    with pytest.raises(ValueError, match="--allow-web3"):
        cc.render_rich_navy_cover(
            bg_image_path=str(tmp_path / "missing.png"),
            output_path=str(out),
            top_title=bad_text,
        )
    assert not out.exists()


@pytest.mark.parametrize("bad_ellipsis", ["只是复制粘贴…", "为什么会...", "账面归零..."])
def test_cover_rejects_ellipsis_truncation(tmp_path, bad_ellipsis):
    """红线阻断：封面文字含省略号截断时无论是否 --allow-web3 均必须报错拒出图。"""
    out = tmp_path / "ellipsis.png"
    with pytest.raises(ValueError, match="省略号"):
        cc.render_cyan_classic_cover(
            bg_image_path=str(tmp_path / "missing.png"),
            output_path=str(out),
            bottom_concept=bad_ellipsis,
            allow_web3=True,
        )
    assert not out.exists()


@pytest.mark.parametrize("gray_text", ["链上真相", "链上防骗小实验", "区块链揭秘"])
def test_cover_rejects_chain_gray_words(tmp_path, gray_text):
    """全局 cover_contract 国内封面灰区词拦截：链上/区块链默认拒出图，传 --allow-web3 可放行。"""
    out = tmp_path / "gray.png"
    with pytest.raises(ValueError, match="--allow-web3"):
        cc.render_dark_question_cover(
            bg_image_path=str(tmp_path / "missing.png"),
            output_path=str(out),
            question_line1="为什么",
            question_line2=gray_text,
            bottom_tag="经济学：比奇堡的故事",
        )
    assert not out.exists()


@pytest.mark.parametrize(
    "safe_text",
    ["method拆解", "solution对比", "index法则", "智能合约漏洞", "商业真相", "比奇堡故事", "买USB线的坑"],
)
def test_cover_no_false_positive_on_safe_substrings(safe_text):
    """边界路径：英文单词子串（ETH/SOL/DEX/U）及合规词（智能合约）不应误伤。"""
    cc.assert_cover_text_compliant(safe_text)


@pytest.mark.parametrize("ratio_size", [(1080, 1920), (1920, 1080), (1080, 1440)])
def test_all_three_styles_render_cleanly(tmp_path, ratio_size):
    """回归验证：dark_question / cyan_classic / rich_navy 三流派均可在 9:16 / 16:9 / 3:4 正常出图且尺寸精准。"""
    from PIL import Image

    w, h = ratio_size
    out_dq = tmp_path / f"dq_{w}x{h}.png"
    out_cc = tmp_path / f"cc_{w}x{h}.png"
    out_rn = tmp_path / f"rn_{w}x{h}.png"
    cc.render_dark_question_cover(
        bg_image_path=str(tmp_path / "missing.png"),
        output_path=str(out_dq),
        question_line1="为什么",
        question_line2="越降价越难买",
        bottom_tag="经济学：比奇堡的故事",
        target_size=ratio_size,
    )
    cc.render_cyan_classic_cover(
        bg_image_path=str(tmp_path / "missing.png"),
        output_path=str(out_cc),
        top_title="比奇堡故事",
        bottom_concept="诱饵效应",
        target_size=ratio_size,
    )
    cc.render_rich_navy_cover(
        bg_image_path=str(tmp_path / "missing.png"),
        output_path=str(out_rn),
        top_title="商业真相",
        top_subtitle="比奇堡里的经济真相",
        bottom_concept="锚定陷阱",
        bottom_subtext="规则背后的算盘",
        target_size=ratio_size,
    )
    for p in (out_dq, out_cc, out_rn):
        assert p.exists() and p.stat().st_size > 0
        with Image.open(p) as im:
            assert im.size == ratio_size


def test_cli_requires_explicit_copy_and_supports_dual_safezone_qa_and_crops(tmp_path):
    """固化契约：CLI 默认锁定 dark_question + 默认 9:16，支持 --cover-json、--qa-safezone 与 --emit-crops。"""
    import json
    from PIL import Image

    out_missing = tmp_path / "missing_copy.png"
    with pytest.raises(SystemExit):
        cc.main(["--bg", str(tmp_path / "missing.png"), "--out", str(out_missing)])
    assert not out_missing.exists()

    bg = tmp_path / "bg_full.png"
    Image.new("RGB", (1080, 1920), (24, 92, 130)).save(bg, format="PNG")

    cfg = tmp_path / "cover_lines.json"
    cfg.write_text(
        json.dumps(
            {
                "style": "dark_question",
                "line1": "只签一次名",
                "line2": "钱咋全易主？",
                "seriesTag": "经济学：比奇堡的故事",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # 1) 默认 --ratio 为 9:16 (1080×1920)，并校验 --qa-safezone 与 --emit-crops
    v_dir = tmp_path / "vert"
    out_916 = v_dir / "cover_9_16.png"
    rc_v = cc.main(["--cover-json", str(cfg), "--bg", str(bg), "--out", str(out_916), "--qa-safezone", "--emit-crops"])
    assert rc_v == 0 and out_916.is_file()
    with Image.open(out_916) as im:
        assert im.size == (1080, 1920)
    assert (v_dir / "qa_vertical_safezone.png").is_file()
    assert (v_dir / "cover_3_4.png").is_file()
    with Image.open(v_dir / "cover_3_4.png") as im:
        assert im.size == (1080, 1440)

    # 2) 横版 16:9 (1920×1080) + --qa-safezone + --emit-crops
    bg_h = tmp_path / "bg_h.png"
    Image.new("RGB", (1920, 1080), (24, 92, 130)).save(bg_h, format="PNG")
    h_dir = tmp_path / "horiz"
    out_169 = h_dir / "cover_16_9.png"
    rc_h = cc.main(["--cover-json", str(cfg), "--ratio", "16:9", "--bg", str(bg_h), "--out", str(out_169), "--qa-safezone", "--emit-crops"])
    assert rc_h == 0 and out_169.is_file()
    with Image.open(out_169) as im:
        assert im.size == (1920, 1080)
    assert (h_dir / "qa_horizontal_safezone.png").is_file()
    assert (h_dir / "cover_4_3.png").is_file()
    with Image.open(h_dir / "cover_4_3.png") as im:
        assert im.size == (1440, 1080)

    # 3) 兼容旧版 --ratio 3:4
    out_legacy = tmp_path / "legacy_3_4.png"
    rc_l = cc.main(["--cover-json", str(cfg), "--ratio", "3:4", "--bg", str(bg), "--out", str(out_legacy)])
    assert rc_l == 0
    with Image.open(out_legacy) as im:
        assert im.size == (1080, 1440)


def _image_pixels(im):
    """兼容 Pillow 9-11 (.getdata) 与 Pillow 12-14+ (.get_flattened_data)。"""
    fn = getattr(im, "get_flattened_data", None)
    return list(fn() if callable(fn) else im.getdata())


def test_dual_safezone_text_stays_inside_safe_box_and_gradient_seamless(tmp_path):
    """边界验证：9:16 上下出血无文字与硬接缝；16:9 超长短句自适应缩字不越过左右安全边距。"""
    from PIL import Image

    bg = tmp_path / "uniform_ocean.png"
    Image.new("RGB", (1080, 1920), (20, 110, 145)).save(bg, format="PNG")
    out_916 = tmp_path / "dq_916.png"
    cc.render_dark_question_cover(
        bg_image_path=str(bg),
        output_path=str(out_916),
        question_line1="一分钱没押",
        question_line2="成董事长了？",
        bottom_tag="经济学：比奇堡的故事",
        target_size=(1080, 1920),
    )
    with Image.open(out_916) as im:
        rgb = im.convert("RGB")
        # 上下出血区 (y < 240, y >= 1680) 绝不能出现亮黄/纯白文字像素
        top_bleed_px = _image_pixels(rgb.crop((0, 0, 1080, 238)))
        bot_bleed_px = _image_pixels(rgb.crop((0, 1682, 1080, 1920)))
        assert not any(r > 180 and g > 160 for r, g, _b in top_bleed_px), "9:16 顶部出血区发现文字泄漏"
        assert not any(r > 180 and g > 180 and b > 180 for r, g, b in bot_bleed_px), "9:16 底部出血区发现文字泄漏"
        # 护字暗渐变在 y=240 与 y=1680 处平滑连续（相邻行平均亮度差 < 3）
        row239 = sum(sum(rgb.getpixel((x, 239))) for x in range(0, 1080, 10)) / 108
        row240 = sum(sum(rgb.getpixel((x, 240))) for x in range(0, 1080, 10)) / 108
        row1679 = sum(sum(rgb.getpixel((x, 1679))) for x in range(0, 1080, 10)) / 108
        row1680 = sum(sum(rgb.getpixel((x, 1680))) for x in range(0, 1080, 10)) / 108
        assert abs(row240 - row239) < 3.0
        assert abs(row1680 - row1679) < 3.0

    # 16:9 超长标题也必须严守 x: 240..1680 内
    bg_h = tmp_path / "uniform_ocean_h.png"
    Image.new("RGB", (1920, 1080), (20, 110, 145)).save(bg_h, format="PNG")
    out_169 = tmp_path / "dq_169_long.png"
    cc.render_dark_question_cover(
        bg_image_path=str(bg_h),
        output_path=str(out_169),
        question_line1="只是随手签了一个超长测试授权",
        question_line2="为什么账面余额直接全部搬空了？",
        bottom_tag="经济学：比奇堡的故事",
        target_size=(1920, 1080),
    )
    with Image.open(out_169) as im:
        rgb = im.convert("RGB")
        left_bleed = _image_pixels(rgb.crop((0, 0, 240, 1080)))
        right_bleed = _image_pixels(rgb.crop((1680, 0, 1920, 1080)))
        assert not any(r > 180 and g > 160 for r, g, _b in left_bleed), "16:9 左侧 4:3 出血区出现文字越界"
        assert not any(r > 180 and g > 160 for r, g, _b in right_bleed), "16:9 右侧 4:3 出血区出现文字越界"


def test_hook_warning_flags_abstract_dead_words():
    """抽象概念死词应给出告警，强冲突短句零告警。"""
    warns = cc.check_cover_hook_warnings("商业真相", "签名撞车")
    assert len(warns) == 1 and "签名撞车" in warns[0]
    assert cc.check_cover_hook_warnings("用错一个数", "钱咋全搬空？") == []


def test_cover_allows_compliant_business_text(tmp_path):
    """正常路径：纯中文合规标题可正常合成 3:4 与 16:9 封面。"""
    out_34 = tmp_path / "c34.png"
    out_169 = tmp_path / "c169.png"
    cc.render_rich_navy_cover(
        bg_image_path=str(tmp_path / "missing.png"),
        output_path=str(out_34),
        top_title="商业真相",
        top_subtitle="比奇堡里的金融真相",
        bottom_concept="锚定陷阱",
        bottom_subtext="1:1储备 vs 归零骗局",
        target_size=(1080, 1440),
    )
    cc.render_rich_navy_cover(
        bg_image_path=str(tmp_path / "missing.png"),
        output_path=str(out_169),
        top_title="商业真相",
        top_subtitle="比奇堡里的金融真相",
        bottom_concept="锚定陷阱",
        bottom_subtext="1:1储备 vs 归零骗局",
        target_size=(1920, 1080),
    )
    assert out_34.exists() and out_34.stat().st_size > 0
    assert out_169.exists() and out_169.stat().st_size > 0


def test_cover_allow_web3_override(tmp_path):
    """海外或特例场景显式传 allow_web3=True 时必须放行。"""
    out = tmp_path / "overseas.png"
    cc.render_rich_navy_cover(
        bg_image_path=str(tmp_path / "missing.png"),
        output_path=str(out),
        top_title="Web3真相",
        top_subtitle="比奇堡里的金融真相",
        bottom_concept="锚定陷阱",
        bottom_subtext="1:1储备 vs 归零骗局",
        target_size=(1920, 1080),
        allow_web3=True,
    )
    assert out.exists() and out.stat().st_size > 0


# ---------------------------------------------------------------- 类型化流派预设

CANONICAL_PRESETS = ("dark_question", "rich_navy", "cyan_classic")
CANONICAL_ALIASES = {"black_yellow": "dark_question", "deep_blue": "rich_navy", "sky_blue": "cyan_classic"}


def test_load_cover_presets_schema_integrity():
    """正常路径：预设文件可加载，三大流派、别名、画布与提示词槽位齐全。"""
    data = cc.load_cover_presets()

    assert data["default_account_preset"] == "dark_question"
    assert set(data["presets"]) == set(CANONICAL_PRESETS)
    assert data["aliases"] == CANONICAL_ALIASES

    for name, preset in data["presets"].items():
        assert preset["canonical"] is True, name
        assert preset["alias"] == CANONICAL_ALIASES_INV[name]
        assert preset["benchmark_account"]
        assert preset["recommendation"]
        assert preset["series_tag"]
        assert hasattr(cc, preset["render_fn"]), f"{name} 的 render_fn 不存在: {preset['render_fn']}"
        # palette 必须全是 #RRGGBB
        for key, value in preset["palette"].items():
            assert isinstance(value, str) and value.startswith("#") and len(value) == 7, (name, key, value)
        # 提示词模板：参考版 + 参数化版 + 槽位列表三者自洽
        tpl = preset["prompt_templates"]
        assert tpl["reference"] and tpl["parameterized"]
        for slot in tpl["slots"]:
            assert "{" + slot + "}" in tpl["parameterized"], (name, slot)


CANONICAL_ALIASES_INV = {v: k for k, v in CANONICAL_ALIASES.items()}


def test_cover_presets_canvas_matches_dual_safe_zones():
    """边界：预设里的画布与安全区必须与 cover_contract.DUAL_SAFE_ZONES 完全一致，防止两份真身漂移。"""
    data = cc.load_cover_presets()

    assert data["canvas"]["9:16"]["safe_box"] == [0, 240, 1080, 1680]
    assert data["canvas"]["16:9"]["safe_box"] == [240, 0, 1680, 1080]
    assert (data["canvas"]["9:16"]["width"], data["canvas"]["9:16"]["height"]) == (1080, 1920)
    assert (data["canvas"]["16:9"]["width"], data["canvas"]["16:9"]["height"]) == (1920, 1080)
    assert (data["canvas"]["3:4"]["width"], data["canvas"]["3:4"]["height"]) == (1080, 1440)

    for ratio_key, zone in cc.DUAL_SAFE_ZONES.items():
        preset_canvas = data["canvas"][ratio_key]
        assert [preset_canvas["width"], preset_canvas["height"]] == list(zone["canvas"]), ratio_key
        assert preset_canvas["safe_box"] == list(zone["safe_box"]), ratio_key


def test_load_cover_presets_missing_file_raises(tmp_path):
    """失败路径：预设文件不存在必须 FileNotFoundError。"""
    with pytest.raises(FileNotFoundError):
        cc.load_cover_presets(tmp_path / "nope.json")


def test_load_cover_presets_invalid_json_raises(tmp_path):
    """失败路径：非法 JSON 必须 ValueError（不是裸 JSONDecodeError）。"""
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="解析失败"):
        cc.load_cover_presets(bad)


def test_load_cover_presets_missing_top_level_key_raises(tmp_path):
    """失败路径：缺必备顶层键必须 ValueError。"""
    bad = tmp_path / "partial.json"
    bad.write_text(json.dumps({"presets": {}}), encoding="utf-8")
    with pytest.raises(ValueError, match="缺少必备顶层键"):
        cc.load_cover_presets(bad)


def test_list_presets_cli_exits_zero_without_bg_or_out(capsys):
    """CLI：--list-presets 不需要 --bg/--out，打印 JSON 摘要后 exit 0。"""
    rc = cc.main(["--list-presets"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["default_account_preset"] == "dark_question"
    assert set(payload["presets"]) == set(CANONICAL_PRESETS)
    assert payload["aliases"] == CANONICAL_ALIASES


def test_cli_still_requires_bg_and_out_without_list_presets(tmp_path):
    """回归：不传 --list-presets 时缺 --bg/--out 必须仍然报错（不能被新开关放宽）。"""
    with pytest.raises(SystemExit):
        cc.main([])
    with pytest.raises(SystemExit):
        cc.main(["--bg", str(tmp_path / "x.png")])


# ---------------------------------------------------------------- --validate-cover-json

def test_list_presets_exposes_cover_lines_example(capsys):
    """--list-presets 必须自带封面文案 JSON 范例（免得再去翻文档猜字段名）。"""
    rc = cc.main(["--list-presets"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)

    example = payload["cover_lines_example"]
    assert example == {
        "style": "dark_question",
        "line1": "免费领空投",
        "line2": "点一下钱包归零",
        "seriesTag": "经济学：比奇堡的故事",
    }


def test_validate_cover_json_accepts_compliant_payload(tmp_path, capsys):
    """正常路径：合规封面文案 JSON 校验通过并 exit 0。"""
    cfg = tmp_path / "ok.json"
    cfg.write_text(json.dumps({
        "style": "dark_question",
        "line1": "只签一次名",
        "line2": "钱咋全易主？",
        "seriesTag": "经济学：比奇堡的故事",
    }, ensure_ascii=False), encoding="utf-8")

    rc = cc.main(["--validate-cover-json", str(cfg)])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["errors"] == []


def test_validate_cover_json_defaults_style_to_locked_preset(tmp_path, capsys):
    """边界：缺省 style 时锁定账号唯一风格 dark_question，不得判非法。"""
    cfg = tmp_path / "no_style.json"
    cfg.write_text(json.dumps({"line1": "只签一次名", "line2": "钱咋全易主？"}, ensure_ascii=False), encoding="utf-8")

    rc = cc.main(["--validate-cover-json", str(cfg)])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True


@pytest.mark.parametrize(
    "payload,needle",
    [
        ({"line1": "", "line2": "点一下"}, "line1"),
        ({"line1": "只签一次名", "line2": "   "}, "line2"),
        ({"line1": 123, "line2": "点一下"}, "line1"),
        ({"style": "not_a_real_style", "line1": "a", "line2": "b"}, "style"),
        ({"line1": "Web3真相", "line2": "点一下"}, "高危限流词"),
        ({"line1": "链上防骗", "line2": "点一下"}, "高危限流词"),
        ({"line1": "为什么会这样...", "line2": "点一下"}, "省略号"),
    ],
)
def test_validate_cover_json_rejects_bad_payloads(tmp_path, capsys, payload, needle):
    """失败路径：空行 / 非字符串 / 非法风格 / OCR 高危词 / 省略号截断一律 exit 1。"""
    cfg = tmp_path / "bad.json"
    cfg.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    rc = cc.main(["--validate-cover-json", str(cfg)])
    assert rc == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False
    assert any(needle in e for e in out["errors"]), out["errors"]


def test_validate_cover_json_allow_web3_relaxes_ocr_but_not_ellipsis(tmp_path, capsys):
    """边界：--allow-web3 放行 Web3/链上灰区词，但省略号截断永久硬拦。"""
    web3_cfg = tmp_path / "web3.json"
    web3_cfg.write_text(json.dumps({"line1": "Web3真相", "line2": "点一下"}, ensure_ascii=False), encoding="utf-8")
    assert cc.main(["--validate-cover-json", str(web3_cfg), "--allow-web3"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True

    ellipsis_cfg = tmp_path / "ellipsis.json"
    ellipsis_cfg.write_text(json.dumps({"line1": "为什么会这样...", "line2": "点一下"}, ensure_ascii=False), encoding="utf-8")
    assert cc.main(["--validate-cover-json", str(ellipsis_cfg), "--allow-web3"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False
    assert any("省略号" in e for e in out["errors"]), out["errors"]


@pytest.mark.parametrize(
    "content,needle",
    [("{not json", "解析失败"), ('["not", "an", "object"]', "顶层必须是对象")],
)
def test_validate_cover_json_handles_unreadable_files(tmp_path, capsys, content, needle):
    """失败路径：文件不存在 / 非法 JSON / 顶层非对象都必须给出明确错误而非抛异常。"""
    cfg = tmp_path / "broken.json"
    cfg.write_text(content, encoding="utf-8")

    rc = cc.main(["--validate-cover-json", str(cfg)])
    assert rc == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False
    assert any(needle in e for e in out["errors"]), out["errors"]


def test_validate_cover_json_missing_file_reports_error(tmp_path, capsys):
    """失败路径：路径不存在必须 exit 1 并说明文件缺失。"""
    rc = cc.main(["--validate-cover-json", str(tmp_path / "nope.json")])
    assert rc == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False
    assert any("不存在" in e for e in out["errors"]), out["errors"]


def test_validate_cover_json_warns_on_abstract_dead_words(tmp_path, capsys):
    """边界：抽象概念死词只进 warnings，不得把合法文案判成阻断。"""
    cfg = tmp_path / "dead_words.json"
    cfg.write_text(json.dumps({
        "style": "dark_question",
        "line1": "签名撞车",
        "line2": "钱咋全易主？",
    }, ensure_ascii=False), encoding="utf-8")

    rc = cc.main(["--validate-cover-json", str(cfg)])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["errors"] == []
    assert any("签名撞车" in w for w in out["warnings"]), out["warnings"]


def test_validate_cover_json_does_not_relax_bg_out_requirement(tmp_path):
    """回归：不传 --validate-cover-json / --list-presets 时缺 --bg/--out 必须仍然报错。

    反向确认：带 --validate-cover-json 时**不得**因为缺 --bg/--out 而报错
    （它与 --list-presets 一样是纯静态校验，不出图）。
    """
    cfg = tmp_path / "ok.json"
    cfg.write_text(json.dumps({"line1": "只签一次名", "line2": "钱咋全易主？"}, ensure_ascii=False), encoding="utf-8")

    # 带 --validate-cover-json：不需要 --bg / --out，直接 exit 0
    assert cc.main(["--validate-cover-json", str(cfg)]) == 0
    # 不带任何短路开关：缺 --bg/--out 仍必须报错
    with pytest.raises(SystemExit):
        cc.main([])

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""build_asset_catalog.py — 生成 / 校验全量视觉语义资产目录

背景（V2.0 升级）：物理资产库共 544 件道具 + 376 张角色姿态，文件名全是
`PNG1..PNG131` 这类盲盒编号。旧编排器只能靠「commercial_PNG1」这种硬编码兜底，
于是出现「算盘当金币、大喇叭当监控屏」的语义错配。

本脚本把人眼核实过的语义固化为 `scripts/config/assets_semantic_catalog.json`：
  • backgrounds           —— 12 个语义场景 -> 真实背景编号（含候选轮换池）
  • props                 —— 具象实物 / 商业隐喻两级语义条目（含 tags_zh、placement、scale）
  • blacklist             —— 切图残字 / 未上色线稿 / 抠图污染，严禁编排器选用
  • character_pose_clusters —— 按角色 + 情绪分组的姿态簇，供相邻镜头轮换
  • prop_index            —— 全量 544 件道具的落地索引（由 manifest 扫描生成）

用法：
    python scripts/tools/build_asset_catalog.py           # 生成/覆盖目录
    python scripts/tools/build_asset_catalog.py --check   # 只校验，不写盘（CI/审计用）
"""

import os
import sys
import json
import argparse

if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8")

TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.abspath(os.path.join(TOOLS_DIR, "..", ".."))
ASSETS_DIR = os.path.join(ROOT_DIR, "assets", "bikini-bottom")
MANIFEST_PATH = os.path.join(ASSETS_DIR, "assets_manifest.json")
CATALOG_PATH = os.path.join(ROOT_DIR, "scripts", "config", "assets_semantic_catalog.json")

CATALOG_VERSION = "2.0.0"


# ---------------------------------------------------------------------------
# 1. 背景语义映射（V2.0 人工视觉核实，修正此前 6 条全部指错的映射）
# ---------------------------------------------------------------------------
# 结构：语义 key -> {"primary": 主用编号, "pool": 候选轮换池, "desc": 画面描述}
# primary 必须出现在 pool 首元素（统一由脚本保证，避免两处漂移）。
BACKGROUNDS = {
    "underwater_trading_floor": {
        "pool": ["PNG1"],
        "desc": "海底证券交易大厅：巨型红绿 K 线屏 + 满地金币，适用于行情/交易/订单簿/插队场景",
    },
    "underwater_chum_bucket_lab": {
        "pool": ["PNG2"],
        "desc": "海霸王地下黑客机房：绿色 CRT 监控矩阵，适用于痞老板/黑客/偷看/监听场景",
    },
    "underwater_conch_street": {
        "pool": ["PNG3"],
        "desc": "比奇堡贝壳街菠萝屋室外全景（室外偶遇/街道场景）",
    },
    "underwater_pineapple_house": {
        "pool": ["PNG3", "PNG4", "PNG5"],
        "desc": "比奇堡贝壳街菠萝屋室外全景，候选轮换池 PNG3/PNG4/PNG5",
    },
    "underwater_diner_hall_generated": {
        "pool": ["PNG6"],
        "desc": "蟹堡王餐厅大堂：船型收银台 + 菜单黑板，适用于日常消费/买海草/点单场景",
    },
    "underwater_jellyfish_fields": {
        "pool": ["PNG7"],
        "desc": "水母田户外草地",
    },
    "underwater_krusty_krab_kitchen": {
        "pool": ["PNG8"],
        "desc": "蟹堡王后厨煎肉台，适用于打工/做汉堡/流水线场景",
    },
    "underwater_office_hall_generated": {
        "pool": ["PNG9"],
        "desc": "蟹老板办公室：贝壳办公桌 + 船舵 + 文件柜，适用于算账/合同/风控审核场景",
    },
    "underwater_boardroom": {
        "pool": ["PNG10"],
        "desc": "海底会议室：长圆桌 + 蓝图",
    },
    "underwater_sandy_treedome_lab": {
        "pool": ["PNG11"],
        "desc": "珊迪玻璃圆顶树屋实验室，适用于珊迪/架构师/技术破局场景",
    },
    "underwater_secret_vault": {
        "pool": ["PNG12"],
        "desc": "海底红外激光秘密金库大门，适用于金库/被盗/冷钱包/核心资产场景",
    },
    "underwater_downtown_street": {
        "pool": ["PNG13"],
        "desc": "比奇堡市中心商业街，适用于逛街/看到自行车/户外偶遇场景",
    },
}

# 旧 key 兼容别名（历史 composition-data.json 与 handoff 文档里可能仍出现）
BACKGROUND_ALIASES = {
    "underwater_home": "underwater_pineapple_house",
    "underwater_street": "underwater_conch_street",
}


# ---------------------------------------------------------------------------
# 2. 脏资产黑名单（切图残字 / 未上色线稿 / 抠图污染）
# ---------------------------------------------------------------------------
BLACKLIST = [
    # 道具残字 / 线稿 / 裁切残缺 / 低清糊图
    "vehicles_PNG9", "vehicles_PNG14", "vehicles_PNG24", "vehicles_PNG26",
    "vehicles_PNG35", "vehicles_PNG38", "vehicles_PNG41", "vehicles_PNG43",
    "vehicles_PNG44", "vehicles_PNG52", "vehicles_PNG53", "vehicles_PNG56",
    "buildings_PNG66",
    "classic_PNG64", "classic_PNG71",
    "commercial_PNG2", "commercial_PNG25", "commercial_PNG66",
    "commercial_PNG67", "commercial_PNG114",
    "tech_PNG66", "tech_PNG72",
    "ui_icons_PNG34", "ui_icons_PNG36", "ui_icons_PNG42",
    # 角色抠图污染（角色侧用 `角色ID/姿态` 形式登记）
    "product_boss/PNG12", "product_boss/PNG15", "product_boss/PNG19",
    "qa_reviewer/PNG3",
]


# ---------------------------------------------------------------------------
# 3. 道具语义条目（Tier 1 = exact 具象实物 / Tier 2 = metaphor 商业隐喻）
# ---------------------------------------------------------------------------
# 每条：name_zh 中文名、tags_zh 同义词标签、ids 真实资产 ID、placement 空间锚点、
#       scale 默认缩放、tier 检索层级。
def _p(name_zh, tags_zh, ids, placement, scale, tier, category):
    return {
        "name_zh": name_zh,
        "tags_zh": tags_zh,
        "ids": ids,
        "placement": placement,
        "scale": scale,
        "tier": tier,
        "category": category,
    }


PROPS = {
    # ---- 载具与交通工具（ground / 0.44）----
    "自行车": _p("自行车", ["自行车", "单车", "脚踏车", "独轮车", "骑车"],
                 ["vehicles_PNG28", "vehicles_PNG37"], "ground", 0.44, "exact", "vehicles"),
    "摩托车": _p("摩托车", ["摩托车", "机车"],
                 ["vehicles_PNG23"], "ground", 0.44, "exact", "vehicles"),
    "电动车": _p("电动车", ["电动车", "电瓶车", "外卖车", "滑板车"],
                 ["vehicles_PNG7"], "ground", 0.44, "exact", "vehicles"),
    "火箭": _p("火箭", ["火箭", "暴涨", "冲天", "ToTheMoon"],
               ["vehicles_PNG18", "vehicles_PNG19", "vehicles_PNG21", "vehicles_PNG46"],
               "float", 0.44, "exact", "vehicles"),
    "运钞车": _p("运钞车", ["运钞车", "装甲车"],
                 ["vehicles_PNG2"], "ground", 0.44, "exact", "vehicles"),
    "潜艇": _p("潜艇", ["潜艇", "潜水艇"],
               ["vehicles_PNG20"], "ground", 0.44, "exact", "vehicles"),
    "公交车": _p("公交车", ["公交车", "巴士", "校车"],
                 ["vehicles_PNG11", "vehicles_PNG12"], "ground", 0.44, "exact", "vehicles"),
    "出租车": _p("出租车", ["出租车", "的士"],
                 ["vehicles_PNG8"], "ground", 0.44, "exact", "vehicles"),
    "货轮": _p("货轮", ["货轮", "集装箱船", "货船", "进货船", "拖船"],
               ["vehicles_PNG29", "vehicles_PNG31", "vehicles_PNG50"], "ground", 0.44, "exact", "vehicles"),
    "拖拉机": _p("拖拉机", ["拖拉机", "农机"],
                 ["vehicles_PNG17", "vehicles_PNG27", "vehicles_PNG36", "vehicles_PNG42"],
                 "ground", 0.44, "exact", "vehicles"),
    "救护车": _p("救护车", ["救护车"],
                 ["vehicles_PNG39"], "ground", 0.44, "exact", "vehicles"),
    "消防车": _p("消防车", ["消防车"],
                 ["vehicles_PNG54", "vehicles_PNG55"], "ground", 0.44, "exact", "vehicles"),
    "警船": _p("警船", ["警船", "警车"],
               ["vehicles_PNG15", "vehicles_PNG16"], "ground", 0.44, "exact", "vehicles"),
    "垃圾车": _p("垃圾车", ["垃圾车", "垃圾船"],
                 ["vehicles_PNG51", "vehicles_PNG57"], "ground", 0.44, "exact", "vehicles"),
    "卡丁车": _p("卡丁车", ["卡丁车", "赛车"],
                 ["vehicles_PNG45"], "ground", 0.44, "exact", "vehicles"),
    "船车": _p("船车", ["船车", "泡芙船", "敞篷船"],
               ["vehicles_PNG4", "vehicles_PNG25", "vehicles_PNG32", "vehicles_PNG33", "vehicles_PNG49"],
               "ground", 0.44, "exact", "vehicles"),
    "快递配送车": _p("快递配送车", ["配送车", "外卖车", "邮政车", "汉堡货车", "物流配送", "空投"],
                     ["vehicles_PNG5", "vehicles_PNG6", "vehicles_PNG10", "vehicles_PNG13", "vehicles_PNG47"],
                     "ground", 0.44, "exact", "vehicles"),
    "货车罐车": _p("货车罐车", ["卡车", "平板车", "拖车", "罐车", "运输车", "救援拖车"],
                   ["vehicles_PNG22", "vehicles_PNG30", "vehicles_PNG40"],
                   "ground", 0.44, "exact", "vehicles"),
    "复古面包车": _p("复古面包车", ["面包车", "冲浪车", "房车", "旅行车"],
                     ["vehicles_PNG34", "vehicles_PNG48"],
                     "ground", 0.44, "exact", "vehicles"),

    # ---- 商业、金融与合同 ----
    "智能合约": _p("智能合约", ["智能合约", "授权合同", "协议", "免密协议", "绿色通道", "无限授权", "免密"],
                   ["commercial_PNG27", "commercial_PNG37", "commercial_PNG58"],
                   "handheld", 0.40, "metaphor", "commercial"),
    "机密合同": _p("机密合同", ["机密合同", "秘方合同", "合同", "契约", "账单", "欠条", "卷轴"],
                   ["commercial_PNG47", "commercial_PNG52", "commercial_PNG55", "commercial_PNG80",
                    "commercial_PNG6", "commercial_PNG36", "commercial_PNG48", "commercial_PNG53",
                    "commercial_PNG57", "commercial_PNG102"],
                   "handheld", 0.40, "exact", "commercial"),
    "保险箱": _p("保险箱", ["保险箱", "保险柜", "金库"],
                 ["commercial_PNG1", "commercial_PNG5", "commercial_PNG70", "commercial_PNG74",
                  "commercial_PNG9", "commercial_PNG78"],
                 "ground", 0.44, "exact", "commercial"),
    "链条金库": _p("链条金库", ["链条金库", "上锁金库", "硬件隔离", "多重签名锁"],
                   ["tech_chained_bronze_vault_lockbox", "tech_locked_bronze_vault_safe_sticker",
                    "tech_vault_lockbox_with_chains", "tech_chained_vintage_bronze_vault_loc\u2026"],
                   "ground", 0.44, "metaphor", "tech"),
    "算盘": _p("算盘", ["算盘", "算账", "记账"],
               ["commercial_PNG3", "commercial_PNG18", "commercial_PNG73", "commercial_PNG88"],
               "handheld", 0.40, "exact", "commercial"),
    "宝箱": _p("宝箱", ["宝箱", "金币宝箱", "财富", "金库满溢"],
               ["commercial_PNG4", "commercial_PNG8", "commercial_PNG40", "commercial_PNG89",
                "ui_icons_PNG5", "ui_icons_PNG30", "ui_icons_PNG130"],
               "ground", 0.44, "exact", "commercial"),
    "钱袋": _p("钱袋", ["钱袋", "金币袋", "资金池", "战利品"],
               ["commercial_PNG20", "commercial_PNG21", "commercial_PNG81", "commercial_PNG83",
                "commercial_PNG104", "commercial_PNG7"],
               "handheld", 0.40, "exact", "commercial"),
    "金币": _p("金币", ["金币", "筹码", "本金", "手续费", "差价", "硬币"],
               ["commercial_PNG15", "commercial_PNG107", "commercial_PNG108", "commercial_PNG110",
                "commercial_PNG112", "commercial_PNG16", "commercial_PNG19", "commercial_PNG113",
                "commercial_PNG116"],
               "handheld", 0.40, "exact", "commercial"),
    "钞票": _p("钞票", ["钞票", "美钞", "现金", "砸钱", "巨款"],
               ["commercial_PNG51", "commercial_PNG56", "commercial_PNG87", "commercial_PNG98",
                "commercial_PNG79"],
               "handheld", 0.40, "exact", "commercial"),
    "收银机": _p("收银机", ["收银机", "结算台"],
                 ["commercial_PNG24", "commercial_PNG64", "commercial_PNG90", "commercial_PNG96",
                  "commercial_PNG99"],
                 "ground", 0.44, "exact", "commercial"),
    "计算器": _p("计算器", ["计算器"],
                 ["commercial_PNG76"], "handheld", 0.40, "exact", "commercial"),
    "价格牌": _p("价格牌", ["价格牌", "标价", "涨价", "变贵", "报价"],
                 ["commercial_PNG77", "commercial_PNG82", "commercial_PNG92", "commercial_PNG103"],
                 "handheld", 0.40, "exact", "commercial"),
    "空钱包": _p("空钱包", ["空钱包", "破钱包", "钱包"],
                 ["commercial_PNG29"], "handheld", 0.40, "exact", "commercial"),
    "账本": _p("账本", ["账本", "账目", "分布式账本"],
               ["commercial_PNG63", "commercial_PNG86", "commercial_PNG94", "commercial_PNG105"],
               "handheld", 0.40, "exact", "commercial"),
    "印章": _p("印章", ["印章", "批准", "盖章", "拒绝", "驳回"],
               ["commercial_PNG28", "commercial_PNG41", "commercial_PNG49", "commercial_PNG59"],
               "handheld", 0.40, "exact", "commercial"),
    "跑路": _p("跑路", ["跑路", "拔网线", "RugPull", "骗局"],
               ["commercial_PNG43", "ui_icons_PNG100", "ui_icons_PNG101", "ui_icons_PNG102"],
               "float", 0.36, "metaphor", "commercial"),
    "钻石": _p("钻石", ["钻石", "钻石手", "宝石", "矿石"],
               ["commercial_PNG11", "commercial_PNG93", "commercial_PNG100", "commercial_PNG101",
                "classic_PNG43"],
               "handheld", 0.40, "exact", "commercial"),
    "珍珠": _p("珍珠", ["珍珠", "贝壳珍珠", "资产储备", "红利"],
               ["classic_PNG40", "commercial_PNG62", "commercial_PNG72", "commercial_PNG91"],
               "handheld", 0.40, "exact", "commercial"),
    "法槌": _p("法槌", ["法槌", "审判", "监管", "传票", "罚单"],
               ["commercial_PNG30", "commercial_PNG31", "commercial_PNG39", "commercial_PNG42",
                "commercial_PNG50", "commercial_PNG60", "commercial_PNG84"],
               "handheld", 0.40, "exact", "commercial"),
    "营业执照": _p("营业执照", ["营业执照", "牌照", "合规牌照", "资质证书"],
                   ["commercial_PNG38", "commercial_PNG109", "commercial_PNG111"],
                   "handheld", 0.40, "exact", "commercial"),
    "许可证": _p("许可证", ["许可证", "执照", "建筑许可", "存在证明", "钓鱼证"],
                 ["commercial_PNG13", "commercial_PNG22", "commercial_PNG34",
                  "commercial_PNG35", "commercial_PNG68"],
                 "handheld", 0.40, "exact", "commercial"),
    "传票": _p("传票", ["传票", "法律文书", "离婚协议", "起诉状", "法院传票"],
               ["commercial_PNG46", "commercial_PNG95"],
               "handheld", 0.40, "exact", "commercial"),
    "产权契约": _p("产权契约", ["产权契约", "房产证", "地契", "所有权", "确权"],
                   ["commercial_PNG33", "commercial_PNG45"],
                   "handheld", 0.40, "exact", "commercial"),
    "债券": _p("债券", ["债券", "利息本金", "国债", "固收", "债权"],
               ["commercial_PNG10"], "handheld", 0.40, "exact", "commercial"),
    "税单": _p("税单", ["税单", "欠税", "税收", "罚单", "催缴单"],
               ["commercial_PNG75"], "handheld", 0.40, "exact", "commercial"),
    "预算桌面": _p("预算桌面", ["预算", "财务报表", "开支核算", "审计桌面"],
                   ["commercial_PNG106"], "handheld", 0.40, "exact", "commercial"),
    "机密档案": _p("机密档案", ["机密档案", "卷宗", "档案堆", "机密文件"],
                   ["commercial_PNG14", "commercial_PNG65"],
                   "handheld", 0.40, "exact", "commercial"),
    "证物袋": _p("证物袋", ["证物袋", "取证", "证据", "留痕"],
                 ["commercial_PNG12"], "handheld", 0.40, "exact", "commercial"),
    "护照": _p("护照", ["护照", "比奇堡护照", "身份证明", "KYC", "通关"],
               ["commercial_PNG44"], "handheld", 0.40, "exact", "commercial"),
    "考勤卡": _p("考勤卡", ["考勤卡", "打卡", "打工人", "工时卡"],
                 ["commercial_PNG71"], "handheld", 0.40, "exact", "commercial"),
    "布告栏": _p("布告栏", ["布告栏", "公告牌", "便签墙", "信息板"],
                 ["commercial_PNG115"], "ground", 0.44, "exact", "commercial"),
    "白手套": _p("白手套", ["白手套", "资金代持", "幕后操盘", "手套"],
                 ["commercial_PNG85"], "handheld", 0.40, "metaphor", "commercial"),
    "床垫藏钱": _p("床垫藏钱", ["床垫藏钱", "私房钱", "囤币", "藏匿资金"],
                   ["commercial_PNG17"], "ground", 0.44, "metaphor", "commercial"),
    "账号牌": _p("账号牌", ["账号", "@符号", "钱包地址", "域名", "社交标识"],
                 ["commercial_PNG26"], "handheld", 0.40, "metaphor", "commercial"),
    "水晶球": _p("水晶球", ["水晶球", "玻璃球", "预测", "气泡球"],
                 ["commercial_PNG97"], "handheld", 0.40, "metaphor", "commercial"),
    "蟹徽章卡": _p("蟹徽章卡", ["螃蟹徽章", "会员卡", "勋章卡"],
                   ["commercial_PNG23"], "handheld", 0.40, "exact", "commercial"),
    "展台底座": _p("展台底座", ["底座", "展台", "实木底座", "台座"],
                   ["commercial_PNG32", "commercial_PNG54"],
                   "ground", 0.40, "exact", "commercial"),
    "印泥盒": _p("印泥盒", ["印泥盒", "印台", "盖章印泥"],
                 ["commercial_PNG61"], "handheld", 0.40, "exact", "commercial"),
    "订书机": _p("订书机", ["订书机", "办公文具", "装订"],
                 ["commercial_PNG69"], "handheld", 0.40, "exact", "commercial"),

    # ---- 科技、黑客与区块链 ----
    "监控屏幕": _p("监控屏幕", ["监控屏幕", "订单簿", "盯梢", "K线屏", "暴跌屏", "交易终端", "插队", "偷看"],
                   ["tech_PNG3", "tech_PNG10", "tech_PNG16", "tech_PNG28", "tech_PNG36",
                    "tech_PNG37", "tech_PNG38", "tech_PNG6"],
                   "handheld", 0.40, "metaphor", "tech"),
    "黑客终端": _p("黑客终端", ["黑客终端", "绿色电脑", "代码屏", "监听", "复古电脑"],
                   ["tech_PNG42", "tech_PNG46", "tech_PNG63", "tech_PNG79", "tech_PNG89"],
                   "handheld", 0.40, "metaphor", "tech"),
    "冷钱包": _p("冷钱包", ["冷钱包", "硬件钱包", "U盾", "助记词水晶", "私钥存储"],
                 ["tech_PNG12", "tech_PNG17", "tech_PNG39", "tech_PNG40"],
                 "handheld", 0.40, "metaphor", "tech"),
    "区块链": _p("区块链", ["区块链", "节点", "加密方块", "零知识证明"],
                 ["tech_blockchain_cube_with_floating_nodes", "tech_crypto_blockchain_cube_sticker",
                  "tech_cryptographic_blockchain_cube_wi\u2026", "tech_cryptographic_blockchain_cube_on\u2026"],
                 "float", 0.40, "metaphor", "tech"),
    "矿机": _p("矿机", ["矿机", "挖矿", "算力机"],
               ["tech_PNG41", "tech_PNG62", "tech_PNG77", "tech_PNG93"],
               "ground", 0.44, "exact", "tech"),
    "芯片": _p("芯片", ["芯片", "电路板", "底层算法"],
               ["tech_PNG1", "tech_PNG4", "tech_PNG31", "tech_PNG48", "tech_PNG59"],
               "handheld", 0.40, "exact", "tech"),
    "雷达": _p("雷达", ["雷达", "扫描", "监控雷达"],
               ["tech_PNG5", "tech_PNG15", "tech_PNG44", "tech_PNG82"],
               "handheld", 0.40, "exact", "tech"),
    "机械臂": _p("机械臂", ["机械臂", "夹子", "截胡夹"],
                 ["tech_PNG14", "tech_PNG43", "tech_PNG64", "tech_PNG65", "tech_PNG81"],
                 "handheld", 0.40, "exact", "tech"),
    "服务器": _p("服务器", ["服务器", "机柜"],
                 ["tech_PNG11", "tech_PNG18", "tech_PNG61", "tech_PNG76", "tech_PNG94"],
                 "ground", 0.44, "exact", "tech"),
    "网线": _p("网线", ["网线", "光缆", "电缆"],
               ["tech_PNG19", "tech_PNG47", "tech_PNG68", "tech_PNG74", "tech_PNG86"],
               "handheld", 0.40, "exact", "tech"),
    "喇叭": _p("喇叭", ["喇叭", "广播", "喊单"],
               ["tech_PNG2", "tech_PNG58"],
               "handheld", 0.40, "exact", "tech"),
    "扳手": _p("扳手", ["扳手", "工具", "修复漏洞"],
               ["tech_PNG32"], "handheld", 0.40, "exact", "tech"),
    "显微镜": _p("显微镜", ["显微镜"],
                 ["tech_PNG91"], "handheld", 0.40, "exact", "tech"),
    "照相机": _p("照相机", ["照相机", "快照"],
                 ["tech_PNG33", "tech_PNG35"], "handheld", 0.40, "exact", "tech"),
    "电闸": _p("电闸", ["电闸", "开关"],
               ["tech_PNG22", "tech_PNG29"], "handheld", 0.40, "exact", "tech"),
    "电话": _p("电话", ["电话"],
               ["tech_PNG24", "tech_PNG60", "tech_PNG96"], "handheld", 0.40, "exact", "tech"),
    "潜水头盔": _p("潜水头盔", ["潜水头盔", "头盔", "防护头盔", "抗风险", "深潜"],
                   ["tech_PNG20", "tech_PNG49", "tech_PNG84"],
                   "handheld", 0.40, "exact", "tech"),
    "潜望镜": _p("潜望镜", ["潜望镜", "瞄准镜", "暗中观察", "侦察"],
                 ["tech_PNG30", "tech_PNG73"],
                 "handheld", 0.40, "metaphor", "tech"),
    "电报机": _p("电报机", ["电报机", "发报机", "老旧通信", "链上信号", "操纵台"],
                 ["tech_PNG26", "tech_PNG54", "tech_PNG83", "tech_PNG90"],
                 "handheld", 0.40, "metaphor", "tech"),
    "水母能源": _p("水母能源", ["水母电池", "能量罐", "算力燃料", "能源", "充能"],
                   ["tech_PNG34", "tech_PNG45", "tech_PNG56", "tech_PNG67", "tech_PNG78"],
                   "handheld", 0.40, "metaphor", "tech"),
    "加密燃料": _p("加密燃料", ["加密燃料", "秘方罐", "加密罐", "黑盒配方", "数据压缩"],
                   ["tech_PNG52", "tech_PNG55", "tech_PNG85"],
                   "handheld", 0.40, "metaphor", "tech"),
    "智能海螺": _p("智能海螺", ["智能海螺", "量子海螺", "加密螺壳", "赛博海螺"],
                   ["tech_PNG7", "tech_PNG80"],
                   "handheld", 0.40, "metaphor", "tech"),
    "复古软盘": _p("复古软盘", ["软盘", "老式存储", "过时技术", "历史记录"],
                   ["tech_PNG23", "tech_PNG51"],
                   "handheld", 0.40, "exact", "tech"),
    "录音机": _p("录音机", ["录音机", "磁带机", "留证录音", "存证"],
                 ["tech_PNG53"], "handheld", 0.40, "exact", "tech"),
    "工具箱": _p("工具箱", ["工具箱", "痞老板工具箱", "开发工具", "SDK"],
                 ["tech_PNG25"], "handheld", 0.40, "exact", "tech"),
    "压力仪表": _p("压力仪表", ["仪表盘", "压力表", "舷窗仪表", "指标监控", "泡沫警告"],
                   ["tech_PNG9", "tech_PNG13", "tech_PNG21", "tech_PNG50", "tech_PNG70"],
                   "handheld", 0.40, "metaphor", "tech"),
    "毒液陷阱": _p("毒液陷阱", ["陷阱", "有毒资产", "荧光宝箱", "毒管道", "恶意合约"],
                   ["tech_PNG8", "tech_PNG27"],
                   "handheld", 0.40, "metaphor", "tech"),
    "机械怀表": _p("机械怀表", ["怀表", "倒计时", "时间戳", "锁仓期", "期限"],
                   ["tech_PNG57"], "handheld", 0.40, "metaphor", "tech"),
    "散热风扇": _p("散热风扇", ["散热风扇", "矿机风扇", "降温", "过载"],
                   ["tech_PNG87", "tech_PNG88"],
                   "handheld", 0.40, "exact", "tech"),
    "重型设备": _p("重型设备", ["鼓风车", "冷却主机", "绞盘", "工业机器"],
                   ["tech_PNG69", "tech_PNG92", "tech_PNG95"],
                   "ground", 0.44, "exact", "tech"),
    "硬件外设": _p("硬件外设", ["键盘", "摇杆", "手柄", "交互操作"],
                   ["tech_PNG71", "tech_PNG75"],
                   "handheld", 0.40, "exact", "tech"),

    # ---- 比奇堡经典物品 ----
    "蟹黄堡": _p("蟹黄堡", ["蟹黄堡", "汉堡", "巨无霸", "三明治"],
                 ["classic_PNG50", "classic_PNG54", "classic_PNG55", "classic_PNG78"],
                 "handheld", 0.40, "exact", "classic"),
    "海草": _p("海草", ["海草", "原料", "水草", "海带圈"],
               ["classic_PNG31", "classic_PNG35", "classic_PNG48", "ui_icons_PNG4"],
               "handheld", 0.40, "exact", "classic"),
    "铁锁": _p("铁锁", ["铁锁", "挂锁", "安全锁", "权限锁"],
               ["classic_PNG1", "classic_PNG11", "classic_PNG16", "classic_PNG23"],
               "handheld", 0.40, "exact", "classic"),
    "钥匙": _p("钥匙", ["钥匙", "万能钥匙", "私钥", "授权钥匙"],
               ["classic_PNG22", "classic_PNG7"], "handheld", 0.40, "exact", "classic"),
    "手铐": _p("手铐", ["手铐", "铁链", "枷锁", "债务锁链"],
               ["classic_PNG8", "classic_PNG9", "classic_PNG15", "classic_PNG19", "classic_PNG21"],
               "handheld", 0.40, "exact", "classic"),
    "金铲子": _p("金铲子", ["金铲子", "锅铲", "厨具", "铲子"],
                 ["classic_PNG3", "classic_PNG5", "classic_PNG51", "classic_PNG52", "classic_PNG66"],
                 "handheld", 0.40, "exact", "classic"),
    "铁罐": _p("铁罐", ["铁罐", "罐头", "存钱罐", "海草汁"],
               ["classic_PNG24", "classic_PNG46", "classic_PNG58"],
               "handheld", 0.40, "exact", "classic"),
    "望远镜": _p("望远镜", ["望远镜", "观察", "瞭望"],
                 ["classic_PNG14", "classic_PNG32"], "handheld", 0.40, "exact", "classic"),
    "指南针": _p("指南针", ["指南针", "罗盘", "比特币罗盘", "方向"],
                 ["classic_PNG34", "classic_PNG39", "classic_PNG63", "classic_PNG67", "classic_PNG70"],
                 "handheld", 0.40, "exact", "classic"),
    "藏宝图": _p("藏宝图", ["藏宝图", "路线图", "白皮书", "海图"],
                 ["classic_PNG12", "classic_PNG20", "classic_PNG28", "classic_PNG33",
                  "classic_PNG72", "classic_PNG75", "ui_icons_PNG31"],
                 "handheld", 0.40, "exact", "classic"),
    "水母网": _p("水母网", ["水母网", "捕网"],
                 ["classic_PNG37", "classic_PNG73"], "handheld", 0.40, "exact", "classic"),
    "水母罐": _p("水母罐", ["水母罐"],
                 ["classic_PNG18"], "handheld", 0.40, "exact", "classic"),
    "漂流瓶": _p("漂流瓶", ["漂流瓶", "密信"],
                 ["classic_PNG4", "classic_PNG61", "classic_PNG62"],
                 "handheld", 0.40, "exact", "classic"),
    "救生圈": _p("救生圈", ["救生圈", "兜底"],
                 ["classic_PNG59"], "handheld", 0.40, "exact", "classic"),
    "警戒线": _p("警戒线", ["警戒线", "封锁"],
                 ["classic_PNG6", "classic_PNG53", "classic_PNG77"],
                 "ground", 0.44, "exact", "classic"),
    "矿工帽": _p("矿工帽", ["矿工帽", "挖矿帽"],
                 ["classic_PNG56"], "handheld", 0.40, "exact", "classic"),
    "闹钟": _p("闹钟", ["闹钟"],
               ["classic_PNG47"], "handheld", 0.40, "exact", "classic"),
    "船锚": _p("船锚", ["船锚", "锚定", "稳定币锚", "脱锚", "抛锚"],
               ["classic_PNG25", "classic_PNG30", "classic_PNG36", "classic_PNG41",
                "classic_PNG42", "classic_PNG49", "classic_PNG69"],
               "ground", 0.42, "metaphor", "classic"),
    "船舵": _p("船舵", ["船舵", "掌舵", "方向盘", "掌控"],
               ["classic_PNG74"], "handheld", 0.40, "metaphor", "classic"),
    "提灯": _p("提灯", ["提灯", "煤油灯", "灯笼", "探路", "照明"],
               ["classic_PNG10"], "handheld", 0.40, "exact", "classic"),
    "贝壳海螺": _p("贝壳海螺", ["贝壳", "海螺", "扇贝", "神奇海螺"],
                   ["classic_PNG13", "classic_PNG60"], "handheld", 0.40, "exact", "classic"),
    "羽毛笔": _p("羽毛笔", ["羽毛笔", "墨水瓶", "签字", "起草", "书写"],
                 ["classic_PNG17", "classic_PNG65"], "handheld", 0.40, "exact", "classic"),
    "海盗眼罩": _p("海盗眼罩", ["海盗眼罩", "独眼罩", "海盗", "黑客伪装", "抢劫"],
                   ["classic_PNG26"], "handheld", 0.40, "metaphor", "classic"),
    "木质路牌": _p("木质路牌", ["路牌", "告示牌", "指路牌", "水母田", "路标"],
                   ["classic_PNG27", "classic_PNG57"], "ground", 0.44, "exact", "classic"),
    "珊瑚": _p("珊瑚", ["珊瑚", "珊瑚枝", "海绵礁石", "海底植物"],
               ["classic_PNG29", "classic_PNG44", "ui_icons_PNG8"], "handheld", 0.40, "exact", "classic"),
    "图腾": _p("图腾", ["图腾", "木雕", "提基图腾", "信仰"],
               ["classic_PNG38"], "ground", 0.42, "metaphor", "classic"),
    "泡泡水": _p("泡泡水", ["泡泡水", "吹泡泡", "资产泡沫", "虚火"],
                 ["classic_PNG45"], "handheld", 0.40, "metaphor", "classic"),
    "三叉戟": _p("三叉戟", ["三叉戟", "海神叉", "权杖", "霸权"],
                 ["classic_PNG68"], "handheld", 0.40, "metaphor", "classic"),

    # ---- 建筑地标（ground / 0.48）----
    "菠萝屋": _p("菠萝屋", ["菠萝屋"],
                 ["buildings_PNG2", "buildings_PNG21", "buildings_PNG22", "buildings_PNG40"],
                 "ground", 0.48, "exact", "buildings"),
    "蟹堡王": _p("蟹堡王", ["蟹堡王"],
                 ["buildings_PNG5", "buildings_PNG11", "buildings_PNG26", "buildings_PNG35", "buildings_PNG43"],
                 "ground", 0.48, "exact", "buildings"),
    "海霸王": _p("海霸王", ["海霸王"],
                 ["buildings_PNG27", "buildings_PNG44", "buildings_PNG46", "buildings_PNG7"],
                 "ground", 0.48, "exact", "buildings"),
    "海草汁摊": _p("海草汁摊", ["海草汁摊", "饮料摊"],
                   ["buildings_PNG20", "buildings_PNG52"], "ground", 0.48, "exact", "buildings"),
    "银行": _p("银行", ["银行", "比奇堡银行"],
               ["buildings_PNG63", "buildings_PNG64", "buildings_PNG8"],
               "ground", 0.48, "exact", "buildings"),
    "医院": _p("医院", ["医院"],
               ["buildings_PNG23", "buildings_PNG34"], "ground", 0.48, "exact", "buildings"),
    "警察局": _p("警察局", ["警察局"],
                 ["buildings_PNG58"], "ground", 0.48, "exact", "buildings"),
    "超市": _p("超市", ["超市", "商场"],
               ["buildings_PNG1", "buildings_PNG12", "buildings_PNG17",
                "buildings_PNG37", "buildings_PNG56"],
               "ground", 0.48, "exact", "buildings"),
    "游乐园": _p("游乐园", ["游乐园", "手套乐园"],
                 ["buildings_PNG13", "buildings_PNG32", "buildings_PNG49"],
                 "ground", 0.48, "exact", "buildings"),
    "派大星石头屋": _p("派大星石头屋", ["派大星屋", "石头屋", "派大星家", "宅家"],
                       ["buildings_PNG4", "buildings_PNG42", "buildings_PNG55"],
                       "ground", 0.48, "exact", "buildings"),
    "章鱼哥石像屋": _p("章鱼哥石像屋", ["章鱼哥屋", "石像屋", "复活节岛石像", "高冷"],
                       ["buildings_PNG3", "buildings_PNG24", "buildings_PNG41"],
                       "ground", 0.48, "exact", "buildings"),
    "珊迪树屋": _p("珊迪树屋", ["珊迪树屋", "玻璃穹顶", "安全区", "隔离舱", "实验室"],
                   ["buildings_PNG59", "buildings_PNG60", "buildings_PNG61"],
                   "ground", 0.48, "exact", "buildings"),
    "监狱": _p("监狱", ["监狱", "牢房", "看守所", "判刑", "入狱", "坐牢"],
               ["buildings_PNG10", "buildings_PNG30", "buildings_PNG45", "buildings_PNG57"],
               "ground", 0.48, "exact", "buildings"),
    "驾校": _p("驾校", ["驾校", "泡芙驾校", "学校", "考证", "培训"],
               ["buildings_PNG28"], "ground", 0.48, "exact", "buildings"),
    "图书馆": _p("图书馆", ["图书馆", "档案馆", "资料库", "白皮书馆"],
                 ["buildings_PNG38"], "ground", 0.48, "exact", "buildings"),
    "消防局": _p("消防局", ["消防局", "救火", "紧急救援"],
                 ["buildings_PNG39"], "ground", 0.48, "exact", "buildings"),
    "废品站": _p("废品站", ["废品站", "垃圾场", "垃圾项目", "归零资产", "废墟"],
                 ["buildings_PNG14", "buildings_PNG33", "buildings_PNG50"],
                 "ground", 0.48, "metaphor", "buildings"),
    "热狗亭": _p("热狗亭", ["热狗亭", "小香肠屋", "路边摊", "散户小摊", "小餐车"],
                 ["buildings_PNG18", "buildings_PNG36", "buildings_PNG62"],
                 "ground", 0.48, "exact", "buildings"),
    "酒吧": _p("酒吧", ["酒吧", "硬汉酒吧", "黑市酒馆", "地下交易所"],
               ["buildings_PNG16", "buildings_PNG51"],
               "ground", 0.48, "metaphor", "buildings"),
    "电影院": _p("电影院", ["电影院", "珊瑚礁影院", "剧院", "看戏"],
                 ["buildings_PNG53"], "ground", 0.48, "exact", "buildings"),
    "养老院": _p("养老院", ["养老院", "退休养老", "躺平", "老古董"],
                 ["buildings_PNG54"], "ground", 0.48, "metaphor", "buildings"),
    "海滩营地": _p("海滩营地", ["海滩", "粘液海滩", "度假沙滩"],
                   ["buildings_PNG19"], "ground", 0.48, "exact", "buildings"),
    "灯塔": _p("灯塔", ["灯塔", "海滨木屋", "航标", "指引"],
               ["buildings_PNG9", "buildings_PNG29", "buildings_PNG47"],
               "ground", 0.48, "metaphor", "buildings"),
    "暗夜街区": _p("暗夜街区", ["暗夜街道", "岩底镇", "深海小巷", "暗网街区", "黑夜"],
                   ["buildings_PNG15", "buildings_PNG31", "buildings_PNG48"],
                   "ground", 0.48, "metaphor", "buildings"),
    "小店铺": _p("小店铺", ["小店铺", "贝壳门店", "柜台", "窗口", "服务台"],
                 ["buildings_PNG6", "buildings_PNG65"],
                 "ground", 0.48, "exact", "buildings"),

    # ---- UI 图标与状态贴纸（float / 0.36）----
    "暴跌箭头": _p("暴跌箭头", ["暴跌箭头", "崩盘", "亏损箭头", "CRASH"],
                   ["ui_icons_PNG1", "ui_icons_PNG44", "ui_icons_PNG55", "ui_icons_PNG66"],
                   "float", 0.36, "exact", "ui_icons"),
    "暴涨箭头": _p("暴涨箭头", ["暴涨箭头", "盈利箭头", "PROFIT"],
                   ["ui_icons_PNG9", "ui_icons_PNG23", "ui_icons_PNG103", "ui_icons_PNG126"],
                   "float", 0.36, "exact", "ui_icons"),
    "认证徽章": _p("认证徽章", ["认证", "安全徽章", "VERIFIED", "通过"],
                   ["ui_icons_PNG111", "ui_icons_PNG112", "ui_icons_PNG113", "ui_icons_PNG67"],
                   "float", 0.36, "exact", "ui_icons"),
    "爆炸": _p("爆炸", ["爆炸", "爆仓", "BOOM", "KABOOM"],
               ["ui_icons_PNG20", "ui_icons_PNG71", "ui_icons_PNG119", "ui_icons_PNG129"],
               "float", 0.36, "exact", "ui_icons"),
    "情绪表": _p("情绪表", ["情绪表", "贪婪指数", "HYPE METER"],
                 ["ui_icons_PNG61", "ui_icons_PNG62"], "float", 0.36, "exact", "ui_icons"),
    "问号": _p("问号", ["问号", "疑惑"],
               ["ui_icons_PNG14", "ui_icons_PNG27", "ui_icons_PNG49",
                "ui_icons_PNG63", "ui_icons_PNG75"],
               "float", 0.36, "exact", "ui_icons"),
    "感叹号": _p("感叹号", ["感叹号", "警告", "STOP"],
                 ["ui_icons_PNG45", "ui_icons_PNG46", "ui_icons_PNG47",
                  "ui_icons_PNG48", "ui_icons_PNG90"],
                 "float", 0.36, "exact", "ui_icons"),
    "批准章": _p("批准章", ["批准", "APPROVED", "通过盖章", "审核通过"],
                 ["ui_icons_PNG96", "ui_icons_PNG97", "ui_icons_PNG115"],
                 "float", 0.36, "exact", "ui_icons"),
    "驳回章": _p("驳回章", ["拒绝", "驳回", "DENIED", "不通过", "封杀"],
                 ["ui_icons_PNG50", "ui_icons_PNG98"],
                 "float", 0.36, "exact", "ui_icons"),
    "公证徽章": _p("公证徽章", ["公证", "官方徽章", "官僚徽章", "Notary", "监管"],
                   ["ui_icons_PNG84", "ui_icons_PNG85", "ui_icons_PNG114"],
                   "float", 0.36, "exact", "ui_icons"),
    "奖章好评": _p("奖章好评", ["奖章", "五星", "好评", "奖牌", "升级", "LEVEL UP"],
                   ["ui_icons_PNG12", "ui_icons_PNG26", "ui_icons_PNG65", "ui_icons_PNG77",
                    "ui_icons_PNG81", "ui_icons_PNG116", "ui_icons_PNG117", "ui_icons_PNG128"],
                   "float", 0.36, "exact", "ui_icons"),
    "警徽": _p("警徽", ["警徽", "警察", "执法", "监管介入"],
               ["ui_icons_PNG87"], "float", 0.36, "exact", "ui_icons"),
    "汗滴": _p("汗滴", ["流汗", "汗滴", "水滴", "紧张", "冒汗"],
               ["ui_icons_PNG32", "ui_icons_PNG33", "ui_icons_PNG104", "ui_icons_PNG105",
                "ui_icons_PNG106", "ui_icons_PNG107", "ui_icons_PNG108", "ui_icons_PNG109"],
               "float", 0.36, "exact", "ui_icons"),
    "气泡泡泡": _p("气泡泡泡", ["气泡", "泡泡", "水泡", "泡沫", "定位泡泡"],
                   ["ui_icons_PNG13", "ui_icons_PNG35", "ui_icons_PNG38", "ui_icons_PNG39",
                    "ui_icons_PNG41", "ui_icons_PNG43", "ui_icons_PNG88", "ui_icons_PNG110",
                    "ui_icons_PNG121"],
                   "float", 0.36, "exact", "ui_icons"),
    "对话气泡": _p("对话气泡", ["对话框", "对话气泡", "发言框", "吐槽", "台词框"],
                   ["ui_icons_PNG2", "ui_icons_PNG28", "ui_icons_PNG51", "ui_icons_PNG91",
                    "ui_icons_PNG92", "ui_icons_PNG94", "ui_icons_PNG95", "ui_icons_PNG99",
                    "ui_icons_PNG124"],
                   "float", 0.36, "exact", "ui_icons"),
    "思考云": _p("思考云", ["思考云", "灵光一现", "打盹", "ZZZZ", "幻想", "好主意"],
                 ["ui_icons_PNG10", "ui_icons_PNG25", "ui_icons_PNG37", "ui_icons_PNG80",
                  "ui_icons_PNG82", "ui_icons_PNG93", "ui_icons_PNG127"],
                 "float", 0.36, "exact", "ui_icons"),
    "表情包": _p("表情包", ["Emoji", "笑脸", "哭泣", "爱心眼", "眩晕表情", "嘴巴", "大笑"],
                 ["ui_icons_PNG19", "ui_icons_PNG22", "ui_icons_PNG40", "ui_icons_PNG78",
                  "ui_icons_PNG79", "ui_icons_PNG89"],
                 "float", 0.36, "exact", "ui_icons"),
    "晕眩星星": _p("晕眩星星", ["头晕", "眩晕", "星星", "金星乱冒", "眼冒金星"],
                   ["ui_icons_PNG11", "ui_icons_PNG56", "ui_icons_PNG68", "ui_icons_PNG69",
                    "ui_icons_PNG72", "ui_icons_PNG73"],
                   "float", 0.36, "exact", "ui_icons"),
    "漫画拟声词": _p("漫画拟声词", ["拟声词", "GAME OVER", "ZAP", "GASP", "GO", "撞击", "震惊"],
                     ["ui_icons_PNG17", "ui_icons_PNG24", "ui_icons_PNG29", "ui_icons_PNG57",
                      "ui_icons_PNG58", "ui_icons_PNG59", "ui_icons_PNG60"],
                     "float", 0.36, "exact", "ui_icons"),
    "怒气特效": _p("怒气特效", ["暴怒", "青筋", "喷气", "黑线", "生气", "无语"],
                   ["ui_icons_PNG15", "ui_icons_PNG16", "ui_icons_PNG21"],
                   "float", 0.36, "exact", "ui_icons"),
    "礼花庆祝": _p("礼花庆祝", ["礼花", "庆祝", "撒花", "派对", "恭喜"],
                   ["ui_icons_PNG18"], "float", 0.36, "exact", "ui_icons"),
    "音符": _p("音符", ["音符", "音乐", "配乐", "演奏"],
               ["ui_icons_PNG83"], "float", 0.36, "exact", "ui_icons"),
    "指示箭头": _p("指示箭头", ["波浪箭头", "走向", "曲线箭头", "流程引导"],
                   ["ui_icons_PNG76", "ui_icons_PNG86"],
                   "float", 0.36, "exact", "ui_icons"),
    "船锚剪影": _p("船锚剪影", ["船锚图标", "黑色船锚", "锚定符号"],
                   ["ui_icons_PNG122", "ui_icons_PNG123", "ui_icons_PNG125"],
                   "float", 0.36, "exact", "ui_icons"),
    "小鱼剪影": _p("小鱼剪影", ["小鱼剪影", "鱼群", "鱼形图标", "散户群演"],
                   ["ui_icons_PNG3", "ui_icons_PNG6", "ui_icons_PNG7", "ui_icons_PNG120",
                    "ui_icons_PNG131"],
                   "float", 0.36, "metaphor", "ui_icons"),
    "海马图标": _p("海马图标", ["海马", "神秘海马", "比奇堡海马"],
                   ["ui_icons_PNG64", "ui_icons_PNG70", "ui_icons_PNG74", "ui_icons_PNG118"],
                   "float", 0.36, "exact", "ui_icons"),
}


# ---------------------------------------------------------------------------
# 4. 角色姿态情绪簇
# ---------------------------------------------------------------------------
# 值里出现 `…` 或以 `_` 结尾的条目视为「前缀」，由脚本按 manifest 实际键名展开，
# 避免上游文件名被 OS/工具链截断后写死在目录里对不上。
CHARACTER_POSE_CLUSTERS = {
    "junior_dev": {
        "shocked_see":      ["PNG17", "PNG69", "PNG6", "PNG48"],
        "pointing_show":    ["PNG22", "PNG27", "PNG44", "PNG50", "PNG71"],
        "kline_explain":    ["PNG38", "PNG64", "PNG7", "PNG10", "PNG24"],
        "panic_sell":       ["PNG12", "PNG16", "PNG35"],
        "contract_calc":    ["PNG78", "PNG45", "PNG56", "PNG28", "PNG42"],
        "cooking_work":     ["PNG73", "PNG52", "PNG72", "PNG2"],
        "happy_profit":     ["PNG40", "PNG75", "PNG4", "PNG47", "PNG1"],
    },
    "product_boss": {
        "shocked_price":    ["mr._krabs_shocked_by_price", "mr._krabs_shocked_at_gas",
                             "mr._krabs_reacting_to_prices", "mr._krabs_reacting_to_prices_1"],
        "counting_rich":    ["mr_krabs_counting_cash", "mr_krabs_counting_money",
                             "PNG1", "PNG4", "PNG10", "mr_krabs_holding_gold_coins"],
        "crying_loss":      ["mr_krabs_crying_over_money", "mr_krabs_sobbing_over_money",
                             "PNG5", "PNG9"],
        "contract_offer":   ["mr._krabs_offering_contract", "mr._krabs_offering_vip_contract", "PNG3"],
        "chart_calc":       ["mr_krabs_punching_calculator", "mr._krabs_pointing_at_chart",
                             "mr_krabs_showing_profit_arrow", "PNG14"],
    },
    "qa_reviewer": {
        "revoke_cut":       ["squidward_cutting_auth"],
        "sarcastic_roll":   ["squidward_rolling_eyes_sarcasm", "squidward_rolling_eyes", "PNG7", "PNG10"],
        "panic_crash":      ["character_in_financial_panic", "squidward_panicking_over_stock_c",
                             "squidward_having_a_mental_breakdown"],
    },
    "rival_engineer": {
        "hacker_screen":    ["plankton_typing_on_green_computer", "plankton_typing_on_computer",
                             "PNG12", "PNG16"],
        "steal_key":        ["plankton_holding_master_key", "plankton_holding_golden_key",
                             "PNG1", "PNG10"],
    },
    "sidekick_dev": {
        "empty_wallet":     ["patrick_star_holding_empty_wallet", "patrick_star_shaking_empty_wallet",
                             "PNG12", "PNG13", "PNG2"],
        "bait_hook":        ["patrick_star_grabbing_gold_coin", "patrick_star_reaching_for_coin", "PNG11"],
        "confused_computer": ["patrick_star_mashing_computer", "patrick_star_typing_at_computer", "PNG10"],
    },
    "architect": {
        "security_shield":  ["sandy_cheeks_presenting_crypto_w", "sandy_cheeks_holding_crypto_wallet"],
        "inspect_contract": ["sandy_cheeks_inspecting_contract", "sandy_cheeks_inspecting_contract_1"],
        "explain_board":    ["sandy_cheeks_explaining_discovery", "sandy_cheeks_explaining_financia",
                             "sandy_cheeks_holding_chemical_flask"],
    },
    # 可选群演角色池：比奇堡小鱼/路人居民（是否出场由 Agent 按剧情需要自主抉择）
    "npc_citizens": {
        "crowd_fish":       ["PNG"],
    },
}


# ---------------------------------------------------------------------------
# 5. 构建
# ---------------------------------------------------------------------------
CATEGORY_DEFAULTS = {
    "vehicles":  {"placement": "ground", "scale": 0.44},
    "buildings": {"placement": "ground", "scale": 0.48},
    "commercial": {"placement": "handheld", "scale": 0.40},
    "classic":   {"placement": "handheld", "scale": 0.40},
    "tech":      {"placement": "handheld", "scale": 0.40},
    "ui_icons":  {"placement": "float", "scale": 0.36},
    "generated": {"placement": "handheld", "scale": 0.40},
}

_ELLIPSIS = "\u2026"


def load_manifest():
    with open(MANIFEST_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def _resolve_pose_keys(char_id, spec, pose_map):
    """把语义簇里的条目解析成 manifest 里真实存在的键列表。

    规则：
      ① 精确命中 -> 只取该键（保留作者的精确意图）；
      ② 未命中 -> 按前缀展开全部匹配（如 `squidward_cutting_auth` 展开成
         `…_authorization_…`、`…_1`、`…_2`、`…_3` 四张），基础名排最前。
    返回空列表表示无法解析，由调用方记入 unresolved。
    """
    if spec in pose_map:
        return [spec]
    prefix = spec.split(_ELLIPSIS)[0]
    if prefix.endswith("_"):
        prefix = prefix[:-1]
    candidates = sorted(
        (k for k in pose_map if k.startswith(prefix)),
        key=lambda k: (len(k), k),
    )
    return candidates


def _resolve_prop_key(pid, props_manifest):
    """道具侧解析：上游文件名含 `…` 截断时，按前缀找回真实键名。"""
    if pid in props_manifest:
        return pid
    if _ELLIPSIS not in pid:
        return None
    prefix = pid.split(_ELLIPSIS)[0]
    candidates = sorted((k for k in props_manifest if k.startswith(prefix)), key=lambda k: (len(k), k))
    return candidates[0] if candidates else None


def _load_autohealed(catalog_path=CATALOG_PATH):
    """读取既有目录里由 prop_auto_healer.py 自动注册的条目，重建时予以保留。

    背景：PROPS 是人工核实的静态表，重建会把整份 props 覆盖掉。
    若不保留自愈条目，prop_auto_healer 生成的资产会「只在本次运行有效」，
    下次 build 就被抹掉 —— 与「自动注册供后续永久复用」的承诺相悖。
    """
    if not os.path.exists(catalog_path):
        return {}
    try:
        with open(catalog_path, "r", encoding="utf-8") as f:
            old = json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}
    kept = {}
    for name, entry in (old.get("props") or {}).items():
        if isinstance(entry, dict) and entry.get("autoHealed"):
            kept[name] = entry
    return kept


def build_catalog():
    manifest = load_manifest()
    props_manifest = manifest.get("props", {})
    chars_manifest = manifest.get("characters", {})
    bgs_manifest = manifest.get("backgrounds", {})
    blacklist = set(BLACKLIST)

    warnings = []

    # --- 背景 ---
    backgrounds = {}
    for key, spec in BACKGROUNDS.items():
        pool = [p for p in spec["pool"] if p in bgs_manifest]
        dropped = [p for p in spec["pool"] if p not in bgs_manifest]
        if dropped:
            warnings.append(f"背景 [{key}] 候选不存在已剔除: {dropped}")
        if not pool:
            warnings.append(f"背景 [{key}] 无任何可用候选，跳过")
            continue
        backgrounds[key] = {
            "primary": pool[0],
            "pool": pool,
            "desc": spec["desc"],
            # 供 HyperFrames / 下游直接取路径，避免各自拼字符串
            "assetPath": bgs_manifest[pool[0]],
        }
    for alias, target in BACKGROUND_ALIASES.items():
        if target in backgrounds:
            backgrounds[alias] = dict(backgrounds[target], aliasOf=target)

    # --- 道具语义条目 + 全量索引 ---
    prop_index = {}
    for pid, path in props_manifest.items():
        category = pid.split("_", 1)[0] if "_" in pid else "unknown"
        defaults = CATEGORY_DEFAULTS.get(category, {"placement": "handheld", "scale": 0.40})
        prop_index[pid] = {
            "category": category,
            "assetPath": path,
            "name_zh": "",
            "tags_zh": [],
            "placement": defaults["placement"],
            "scale": defaults["scale"],
            "tier": "",
            "blacklisted": pid in blacklist,
        }

    props_semantic = {}
    for name_zh, spec in PROPS.items():
        valid_ids = []
        for pid in spec["ids"]:
            real_pid = _resolve_prop_key(pid, props_manifest)
            if real_pid is None:
                warnings.append(f"道具 [{name_zh}] 候选 {pid} 不在 manifest，已剔除")
                continue
            if real_pid in blacklist:
                warnings.append(f"道具 [{name_zh}] 候选 {real_pid} 属黑名单，已剔除")
                continue
            if real_pid not in valid_ids:
                valid_ids.append(real_pid)
        if not valid_ids:
            warnings.append(f"道具 [{name_zh}] 无可用候选，整条跳过")
            continue
        entry = dict(spec, ids=valid_ids)
        props_semantic[name_zh] = entry
        # 把语义回填进全量索引，保证同一来源
        for pid in valid_ids:
            prop_index[pid].update({
                "name_zh": name_zh,
                "tags_zh": entry["tags_zh"],
                "placement": entry["placement"],
                "scale": entry["scale"],
                "tier": entry["tier"],
            })

    # 保留此前自愈注册的条目（autoHealed=true），避免重建抹掉生成资产
    autohealed = _load_autohealed()
    for name_zh, entry in autohealed.items():
        if name_zh in PROPS:
            continue                     # 人工表优先
        valid_ids = [p for p in entry.get("ids", []) if p in props_manifest]
        if not valid_ids:
            warnings.append(f"自愈条目 [{name_zh}] 的资产已不在 manifest，跳过")
            continue
        props_semantic[name_zh] = {
            "name_zh": entry.get("name_zh", name_zh),
            "tags_zh": entry.get("tags_zh", [name_zh]),
            "ids": valid_ids,
            "placement": entry.get("placement", "handheld"),
            "scale": entry.get("scale", 0.40),
            "tier": entry.get("tier", "exact"),
            "category": entry.get("category", "generated"),
            "autoHealed": True,
        }
        for pid in valid_ids:
            prop_index[pid].update({
                "name_zh": name_zh,
                "tags_zh": entry.get("tags_zh", [name_zh]),
                "placement": entry.get("placement", "handheld"),
                "scale": entry.get("scale", 0.40),
                "tier": entry.get("tier", "exact"),
            })

    # 黑名单里的道具若在 manifest 存在，索引里标黑
    for pid in blacklist:
        if pid in prop_index:
            prop_index[pid]["blacklisted"] = True

    # --- 角色姿态簇 ---
    clusters = {}
    unresolved = []
    for char_id, groups in CHARACTER_POSE_CLUSTERS.items():
        pose_map = chars_manifest.get(char_id, {})
        if not pose_map:
            warnings.append(f"角色 [{char_id}] 在 manifest 中不存在，姿态簇跳过")
            continue
        resolved_groups = {}
        for group, specs in groups.items():
            poses = []
            for spec in specs:
                keys = _resolve_pose_keys(char_id, spec, pose_map)
                if not keys:
                    unresolved.append(f"{char_id}.{group}: {spec}")
                    continue
                for key in keys:
                    if key not in poses:
                        poses.append(key)
            # 过滤黑名单（角色侧键名形如 `PGN12` 的按 `角色ID/姿态` 判定）
            poses = [p for p in poses if f"{char_id}/{p}" not in blacklist]
            if poses:
                resolved_groups[group] = poses
        if resolved_groups:
            clusters[char_id] = resolved_groups

    # --- 派生检索索引（编排器直接用，避免每次自己遍历）---
    exact_index, metaphor_index = {}, {}
    for name_zh, entry in props_semantic.items():
        bucket = exact_index if entry["tier"] == "exact" else metaphor_index
        for tag in entry["tags_zh"]:
            bucket.setdefault(tag, [])
            if name_zh not in bucket[tag]:
                bucket[tag].append(name_zh)
    # 长词优先，避免「单车」先于「自行车」命中造成歧义
    def _sorted_index(idx):
        return {k: idx[k] for k in sorted(idx, key=lambda t: (-len(t), t))}

    catalog = {
        "version": CATALOG_VERSION,
        "generated_by": "scripts/tools/build_asset_catalog.py",
        "source_manifest": "assets/bikini-bottom/assets_manifest.json",
        "counts": {
            "backgrounds": len([k for k in backgrounds if "aliasOf" not in backgrounds[k]]),
            "props_semantic": len(props_semantic),
            "props_index": len(prop_index),
            "blacklist": len(BLACKLIST),
            "characters_with_clusters": len(clusters),
        },
        "backgrounds": backgrounds,
        "background_aliases": BACKGROUND_ALIASES,
        "blacklist": BLACKLIST,
        "props": props_semantic,
        "prop_index": prop_index,
        "concrete_index": _sorted_index(exact_index),
        "metaphor_index": _sorted_index(metaphor_index),
        "character_pose_clusters": clusters,
    }
    return catalog, warnings, unresolved


def _atomic_dump(path, obj):
    """原子写：先写 .tmp 再 replace，避免中途失败留下半截 JSON。"""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def validate(catalog):
    """结构自检：返回问题清单（空 = 通过）。"""
    problems = []
    props_m = catalog["prop_index"]
    bl = set(catalog["blacklist"])

    for key, bg in catalog["backgrounds"].items():
        for pid in [bg["primary"]] + bg["pool"]:
            if not pid:
                problems.append(f"backgrounds.{key} 存在空编号")

    for name, entry in catalog["props"].items():
        if not entry["ids"]:
            problems.append(f"props.{name} 无候选 id")
        if entry["placement"] not in ("ground", "float", "handheld"):
            problems.append(f"props.{name} placement 非法: {entry['placement']}")
        if not (0 < float(entry["scale"]) <= 1.0):
            problems.append(f"props.{name} scale 越界: {entry['scale']}")
        if entry["tier"] not in ("exact", "metaphor"):
            problems.append(f"props.{name} tier 非法: {entry['tier']}")
        for pid in entry["ids"]:
            if pid in bl:
                problems.append(f"props.{name} 引用黑名单资产 {pid}")
            if pid not in props_m:
                problems.append(f"props.{name} 引用不存在的资产 {pid}")

    for char_id, groups in catalog["character_pose_clusters"].items():
        if not groups:
            problems.append(f"character_pose_clusters.{char_id} 为空")
        for group, poses in groups.items():
            if not poses:
                problems.append(f"character_pose_clusters.{char_id}.{group} 为空")

    known = {"underwater_trading_floor"}
    if not known.issubset(catalog["backgrounds"]):
        problems.append("backgrounds 缺少 underwater_trading_floor")
    return problems


def query_catalog(
    catalog,
    keywords,
    *,
    character=None,
    include_backgrounds=False,
    summary=False,
    limit=12,
):
    """按关键词/角色按需检索精简资产条目，避免 Agent 全量读取 217KB 目录。"""
    props = catalog.get("props") or {}
    prop_index = catalog.get("prop_index") or {}
    backgrounds = catalog.get("backgrounds") or {}
    concrete_index = catalog.get("concrete_index") or {}
    metaphor_index = catalog.get("metaphor_index") or {}
    clusters = catalog.get("character_pose_clusters") or {}
    blacklist = set(catalog.get("blacklist") or [])

    if summary:
        return {
            "counts": catalog.get("counts", {}),
            "backgrounds": {k: v.get("desc", "") for k, v in backgrounds.items()},
            "characters": {k: sorted(v.keys()) for k, v in clusters.items()},
            "semantic_props": sorted(props.keys()),
        }

    terms = [t.strip().lower() for t in keywords if t and t.strip()]
    matched_prop_names = []
    seen_names = set()

    def _add_prop_name(name):
        if name in props and name not in seen_names:
            seen_names.add(name)
            matched_prop_names.append(name)

    for term in terms:
        for tag, names in concrete_index.items():
            if term in tag.lower():
                for name in names:
                    _add_prop_name(name)
        for tag, names in metaphor_index.items():
            if term in tag.lower():
                for name in names:
                    _add_prop_name(name)
        for name, entry in props.items():
            hay = " ".join([name, entry.get("desc", ""), *entry.get("tags_zh", [])]).lower()
            if term in hay:
                _add_prop_name(name)

    prop_hits = []
    for name in matched_prop_names[:limit]:
        entry = props[name]
        resolved = []
        for pid in entry.get("ids", []):
            if pid in blacklist:
                continue
            meta = prop_index.get(pid) or {}
            resolved.append({
                "id": pid,
                "path": meta.get("path") or meta.get("assetPath", ""),
            })
        prop_hits.append({
            "name": name,
            "tier": entry.get("tier"),
            "placement": entry.get("placement"),
            "scale": entry.get("scale"),
            "desc": entry.get("desc", ""),
            "candidates": resolved,
        })

    # 若语义群组未满，补充 prop_index 中的孤立/自愈道具命中
    extra_index_hits = []
    if len(prop_hits) < limit and terms:
        covered_ids = {c["id"] for p in prop_hits for c in p["candidates"]}
        for pid, meta in prop_index.items():
            if pid in blacklist or pid in covered_ids:
                continue
            hay = " ".join([
                pid,
                str(meta.get("category", "")),
                str(meta.get("name_zh", "")),
                str(meta.get("path") or meta.get("assetPath", "")),
                *meta.get("tags_zh", []),
            ]).lower()
            if any(term in hay for term in terms):
                extra_index_hits.append({
                    "id": pid,
                    "path": meta.get("path") or meta.get("assetPath", ""),
                    "tags_zh": meta.get("tags_zh", []),
                })
                if len(prop_hits) + len(extra_index_hits) >= limit:
                    break

    bg_hits = {}
    for k, bg in backgrounds.items():
        hay = f"{k} {bg.get('desc', '')}".lower()
        if include_backgrounds or any(term in hay for term in terms):
            bg_hits[k] = {
                "primary": bg.get("primary"),
                "pool": bg.get("pool", []),
                "assetPath": bg.get("assetPath", ""),
                "desc": bg.get("desc", ""),
            }

    char_aliases = {
        "junior_dev": ("spongebob", "海绵宝宝", "junior"),
        "product_boss": ("mr_krabs", "mr._krabs", "krabs", "蟹老板", "boss"),
        "qa_reviewer": ("squidward", "章鱼哥", "qa"),
        "rival_engineer": ("plankton", "痞老板", "rival"),
        "sidekick_dev": ("patrick", "patrick_star", "派大星", "sidekick"),
        "architect": ("sandy", "sandy_cheeks", "珊迪", "architect"),
        "npc_citizens": ("npc", "npc_citizens", "citizen", "citizens", "fish", "crowd", "小鱼", "路人", "居民", "群演", "群众", "顾客", "买家", "卖家", "围观"),
    }

    def _matches_char(cid: str, grp: dict, needle: str) -> bool:
        hay = " ".join([
            cid.lower(),
            *char_aliases.get(cid, ()),
            *(p.lower() for poses in grp.values() for p in poses),
        ])
        return needle in hay

    char_hits = {}
    if character:
        c_low = character.strip().lower()
        for cid, grp in clusters.items():
            if _matches_char(cid, grp, c_low):
                char_hits[cid] = grp
    elif terms:
        for cid, grp in clusters.items():
            if any(_matches_char(cid, grp, term) for term in terms):
                char_hits[cid] = grp
            else:
                sub = {g: poses for g, poses in grp.items() if any(term in g.lower() for term in terms)}
                if sub:
                    char_hits[cid] = sub

    out = {"query": terms, "props": prop_hits}
    if extra_index_hits:
        out["index_hits"] = extra_index_hits
    if bg_hits:
        out["backgrounds"] = bg_hits
    if char_hits:
        out["characters"] = char_hits
    return out


def main():
    ap = argparse.ArgumentParser(description="生成/校验/按需检索视觉语义资产目录")
    ap.add_argument("--check", action="store_true", help="只校验不写盘")
    ap.add_argument("--query", default=None, help="按逗号或空格分隔关键词检索道具/背景（输出精简 JSON）")
    ap.add_argument("--character", default=None, help="配合 --query 检索指定角色姿态簇（如 krabs/sandy）")
    ap.add_argument("--backgrounds", action="store_true", help="配合 --query 一并输出全部 12 项背景摘要")
    ap.add_argument("--summary", action="store_true", help="只输出目录结构总览（背景/角色情绪/语义道具名）")
    ap.add_argument("--limit", type=int, default=12, help="检索返回最大道具条数（默认 12）")
    ap.add_argument("--out", default=CATALOG_PATH, help="输出路径")
    args = ap.parse_args()

    if args.query is not None or args.summary or args.character is not None or args.backgrounds:
        if os.path.exists(args.out):
            with open(args.out, "r", encoding="utf-8") as f:
                catalog = json.load(f)
        elif os.path.exists(MANIFEST_PATH):
            catalog, _w, _u = build_catalog()
        else:
            print(f"❌ 资产目录与清单均不存在: {args.out}")
            return 2
        raw_q = args.query or ""
        keywords = [x for x in raw_q.replace("，", ",").replace(" ", ",").split(",") if x.strip()]
        res = query_catalog(
            catalog,
            keywords,
            character=args.character,
            include_backgrounds=args.backgrounds,
            summary=args.summary,
            limit=max(1, args.limit),
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if not os.path.exists(MANIFEST_PATH):
        print(f"❌ 资产清单不存在: {MANIFEST_PATH}")
        return 2

    catalog, warnings, unresolved = build_catalog()
    problems = validate(catalog)

    for w in warnings:
        print(f"⚠️  {w}")
    for u in unresolved:
        print(f"⚠️  姿态簇未能解析: {u}")
    for p in problems:
        print(f"❌ {p}")

    counts = catalog["counts"]
    print(
        f"📦 目录统计: 背景 {counts['backgrounds']} | 语义道具 {counts['props_semantic']} | "
        f"全量索引 {counts['props_index']} | 黑名单 {counts['blacklist']} | "
        f"角色姿态簇 {counts['characters_with_clusters']}"
    )

    if problems:
        print(f"❌ 校验未通过（{len(problems)} 项问题）")
        return 1

    if args.check:
        if not os.path.exists(args.out):
            print(f"❌ 目录文件不存在: {args.out}")
            return 1
        with open(args.out, "r", encoding="utf-8") as f:
            on_disk = json.load(f)
        # 忽略构建时间戳类字段后逐项比对
        if on_disk.get("version") != catalog["version"]:
            print(f"❌ 版本不一致: 磁盘 {on_disk.get('version')} vs 生成 {catalog['version']}")
            return 1
        if on_disk.get("props") != catalog["props"] or on_disk.get("blacklist") != catalog["blacklist"]:
            print("❌ 磁盘目录与生成结果不一致，请重跑 build_asset_catalog.py")
            return 1
        print("✅ 语义资产目录校验通过（--check 未写入）")
        return 0

    _atomic_dump(args.out, catalog)
    print(f"✅ 语义资产目录已生成: {os.path.relpath(args.out, ROOT_DIR)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

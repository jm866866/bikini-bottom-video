# 知识短视频工作区 — Agent 根契约

Python 主解释器：`python`（要求 3.10+，推荐 3.12+，依赖见 `scripts/requirements.txt`）

## 能力边界

本仓开箱自带：口播稿门禁、真音频对轴、贴纸分镜编译、HyperFrames 底盘构建、双比例封面压字、全量只读门禁（均在 `scripts/`）。
可选外部接入（未安装则对应环节降级或跳过）：写稿技能、克隆音色配音、封面生图、HyperFrames 渲染、多平台发布文案。详见 `README.md` 的「能力边界与可选外部依赖」。

## 生产流水线（按序执行，不得跳步）

1. 选题 → 写稿技能出稿（可选）→ `scripts/lint/gatekeeper.py`（Gate 1）。
2. `scripts/tools/episode_preflight.py` 单集预检（`--raw-dir` / `--output-dir`）。
3. 配音：`raw/<YYYY-MM-DD-选题>/文案.txt` → 外部克隆音色技能或自录音频（`raw/` 已有音频优先）→ `scripts/tools/auto_align_and_slice.py --timeline-out` 真音频对轴。
4. `storyboard.json` → `scripts/tools/recall_candidates.py` / `sticker_ingest.py` 补素材 → `scripts/tools/build_hf_chassis.py` → `scripts/tools/compile_sticker_scenes.py`。
5. 渲染：调用 HyperFrames CLI（`hyperframes render`）输出 `output/<选题>/video.mp4`（独显支持 `--gpu`，失败回退软编）。
6. 封面：封面生图技能（可选）+ `scripts/tools/composite_cover.py` 出 9:16 与 16:9 双封面。
7. 发布文案：外部发布文案技能（可选）出各平台 `发布文案包.md`。
8. 验收归档：`scripts/tools/finalize_mp4.py` + `scripts/lint/gatekeeper.py --stage render` 通过后回写归档；未实测通过不得宣称交付。

## 视觉与导演规则（唯一风格 `bikini-bottom`）

- **时长双档**：标准短快档 50–65 秒（单点反转）；深度机制档 1.2–2 分钟（完整链路/多方博弈）。
- **节奏**：开头 3 秒抛冲突或反常识代价，每 5–8 秒一个信息钩子；逗号断句，一段只讲一件事。
- **单集闭环**：每条独立完成「钩子 → 冲突/案例 → 底层机制 → 结论/防坑」，严禁为凑时长强拆上下集。
- **画面**：亮色海底全景 + 大情景贴纸（占屏 50%–70%），角色服装连续，full-bleed 通铺；交互/对质镜头用 `dual_interact`（含 `centerProp`）或 `stage_group` 同框，禁暗黑卡片/代码 PPT/静态摆拍。
- **配音锁死**：只用「自定义克隆音色」（外部技能克隆或人工自录）；克隆失败立即停下通知补录，严禁静默降级为机械 TTS。

## 必读与验证

- 封面视觉标准：`content/模板/比奇堡爆款封面视觉设计标准与资产手册.md`
- 口播稿手艺：`content/_hub/_Style-Guide.md`
- 实测踩坑：`content/_hub/_实测踩坑.md`
- 门禁：`scripts/tools/ci_check.py`（全绿）、`pytest scripts/tests -q`、`scripts/tools/doctor.py`、`scripts/lint/gatekeeper.py`、`scripts/tools/episode_preflight.py`

## 操作边界

- **`raw/` 只读**：绝不修改或删除。生产只读 `raw/<YYYY-MM-DD-选题>/`，交付完成后把成品四件套回写该目录。
- **抓取按需**：外部抓取由使用者自行接入；本仓不内置任何远端抓取服务。
- **外部脚本先审后跑**：未经审计的第三方脚本，先通读源码评估风险再执行。
- **素材自给**：复用本仓 `assets/` 内自备素材，不足时按本仓画风生成入库；不跨仓库借用。

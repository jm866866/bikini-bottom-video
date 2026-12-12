---
name: bikini-bottom-video
description: 用「比奇堡」视觉风格（bikini-bottom）全自动生产 Web3/知识类竖屏短视频的完整流水线：选题 → 口播稿门禁 → 真音频对轴 → 贴纸分镜 → HyperFrames 渲染 → 双比例封面 → 多平台发布文案 → 四件套验收归档。当用户说「做一期知识视频」「出比奇堡视频」「批量生成知识科普短视频」「复刻这套短视频流水线」时使用。
---

# bikini-bottom-video

比奇堡视觉风格的知识短视频全自动生产与交付流水线。唯一视觉风格 `bikini-bottom`，默认 Web3 科普，同时支持 AI、商业、金融、泛知识主题。

## 何时用

- 要按这套固定风格产出一条或多条竖屏知识短视频，并从选题一路做到可发布的成片 + 封面 + 发布文案。
- 要复用本仓的原子脚本（对轴、贴纸、封面、门禁、验收），而不是从零手搓。

## 生产流水线（按序执行，不得跳步）

1. **选题 → 出稿**：手动撰写或接入外部写作技能产出 `raw/<YYYY-MM-DD-选题>/文案.txt`，再过 `scripts/lint/gatekeeper.py`（Gate 1，反 AI 味与合规）。
2. **单集预检**：`scripts/tools/episode_preflight.py`（`--raw-dir` / `--output-dir`）。
3. **配音与对轴**：真音频优先（自录音频或外部克隆音色，见 `AGENTS.md` 的配音锁死规则）→ `scripts/tools/auto_align_and_slice.py --timeline-out` 生成真音频时间轴。
4. **分镜贴纸**：`scripts/tools/recall_candidates.py` / `scripts/tools/sticker_ingest.py` 补素材 → `scripts/tools/build_hf_chassis.py` 搭 HyperFrames 底盘 → `scripts/tools/compile_sticker_scenes.py` 编译场景。
5. **渲染**：用 HyperFrames 渲染出 `output/<选题>/video.mp4`（本机默认 `--gpu`，失败回退软编）。
6. **封面**：封面视觉标准见 `content/模板/比奇堡爆款封面视觉设计标准与资产手册.md`，用全局封面技能或 `scripts/tools/composite_cover.py` 出 9:16 与 16:9 双封面。
7. **发布文案**：用发布文案技能产出国/内外多平台文案包。
8. **验收归档**：`scripts/tools/finalize_mp4.py` / 验收脚本通过后归档；未实测通过不得宣称交付。

## 关键脚本

| 脚本 | 作用 |
| :--- | :--- |
| `scripts/tools/ci_check.py` | 全量只读门禁（全绿才算通过） |
| `scripts/tools/doctor.py` | 环境体检（Python 依赖、ffmpeg、字体、代理） |
| `scripts/lint/gatekeeper.py` | 口播文案门禁 |
| `scripts/tools/episode_preflight.py` | 单集预检 |
| `scripts/tools/auto_align_and_slice.py` | 真音频对轴与切片 |
| `scripts/tools/build_hf_chassis.py` | HyperFrames 底盘构建 |
| `scripts/tools/compile_sticker_scenes.py` | 贴纸场景编译 |
| `scripts/tools/composite_cover.py` | 双比例封面压字与安全区裁切 |

## 硬规则

- **配音锁死**：只用约定音色（见 `AGENTS.md`），失败要停下补录，不静默降级成机械 TTS。
- **风格唯一**：`bikini-bottom`，亮色海底全景 + 情景贴纸，角色/道具连续，full-bleed 通铺；交易/对质用 `dual_interact`（含 `centerProp`）或 `stage_group` 多贴纸同框，禁止暗黑卡片与代码 PPT。
- **单集闭环**：每条独立完成「钩子 → 冲突/案例 → 底层机制 → 结论/防坑」，不为凑时长强拆上下集。
- **`raw/` 只读**：绝不修改或删除；成品四件套交付后回写选题目录。

## 参考资料（按需读）

- 口播稿手艺：[content/_hub/_Style-Guide.md](content/_hub/_Style-Guide.md)
- 实测踩坑：[content/_hub/_实测踩坑.md](content/_hub/_实测踩坑.md)
- 封面视觉标准：[content/模板/比奇堡爆款封面视觉设计标准与资产手册.md](content/模板/比奇堡爆款封面视觉设计标准与资产手册.md)
- Agent 根契约与边界：[AGENTS.md](AGENTS.md)
- 依赖清单：[scripts/requirements.txt](scripts/requirements.txt)
- 资产说明：[assets/README.md](assets/README.md)

## 能力边界与可选外部依赖

- **开箱自带**（克隆即用）：口播稿门禁、反 AI 味、真音频对轴、贴纸分镜编译、HyperFrames 底盘构建、双比例封面压字、全量只读门禁（均在 `scripts/`）。
- **可选外部接入**（未装则对应环节降级/跳过）：写稿技能、克隆音色配音、封面生图、HyperFrames 渲染、多平台发布文案。路径见 `.env.example`。
- 外部规则库不可用时，`gatekeeper` / `auto_heal_linter` 自动加载本地默认规则 `scripts/config/lint_rules.example.json`。

## 目录

`raw/` 只读事实源与投递箱 · `assets/` 本地视觉与字体资产库（不入 Git）· `content/` 上下文枢纽 · `output/` 工程与交付包 · `scripts/` 原子脚本。

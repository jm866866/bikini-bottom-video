# bikini-bottom-video

比奇堡（Bikini Bottom）视觉风格的知识短视频**全自动生产与交付流水线**，以 Agent Skill 形式开源。
默认 Web3 科普，同时支持 AI、商业、金融、泛知识主题。

一条内容从「选题」到「可发布的成片 + 双比例封面 + 多平台发布文案」全链路脚本化、可门禁、可回归测试。

## 它能干什么

- 选题 → 口播稿 → 反 AI 味/合规门禁（`scripts/lint/gatekeeper.py`）
- 真音频对轴与切片（`scripts/tools/auto_align_and_slice.py`）
- 贴纸召回 / 入库 / 分镜编译（`scripts/tools/recall_candidates.py`、`sticker_ingest.py`、`compile_sticker_scenes.py`）
- HyperFrames 底盘构建与渲染
- 9:16 / 16:9 双比例封面压字与安全区裁切（`scripts/tools/composite_cover.py`）
- 全量只读门禁与环境体检（`scripts/tools/ci_check.py`、`doctor.py`）

## 快速开始

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate   |   macOS/Linux: source .venv/bin/activate
pip install -r scripts/requirements.txt

# 可选：如需 Whisper 逐句精对齐或视频转录，再按需安装重型依赖
# pip install -r scripts/requirements-optional.txt

# 环境体检（检查 Python 依赖 / ffmpeg / 字体 / 代理）
python scripts/tools/doctor.py

# 全量只读门禁
python scripts/tools/ci_check.py
```

> 需要本机安装 `ffmpeg` / `ffprobe`、Node.js（工程 HTML 默认加载 CDN 版 GSAP，渲染时需可访问外网），以及 HyperFrames CLI（可通过 `npx hyperframes` 或全局 `hyperframes` 调用）才能完成最终渲染环节。

## 最小单集命令示例

按如下顺序即可手动跑通单集核心脚本（每个脚本均支持 `--help` 查看完整参数）：

```bash
# 1. 口播稿合规与反 AI 味门禁
python scripts/lint/gatekeeper.py --stage script --file raw/2026-01-01-示例选题/文案.txt

# 2. 真音频逐句切片并生成时间轴（未装 faster-whisper 时自动降级按字数切分，也可通过 --srt 传入精确字幕）
python scripts/tools/auto_align_and_slice.py \
  --audio raw/2026-01-01-示例选题/配音.wav \
  --text raw/2026-01-01-示例选题/文案.txt \
  --out-dir output/示例选题/project/assets/audio \
  --timeline-out output/示例选题/timeline.json

# 3. 一键生成 HyperFrames 机械底盘（index.html + captions.html + 音轨清单）
python scripts/tools/build_hf_chassis.py \
  --timeline output/示例选题/timeline.json \
  --project-dir output/示例选题/project \
  --orientation portrait

# 4. 压制 9:16 双安全区封面（内置居中 3:4 安全区，可加 --qa-safezone 输出安全区检视图）
python scripts/tools/composite_cover.py \
  --bg output/示例选题/cover_bg.png \
  --out output/示例选题/cover_9x16.png \
  --ratio 9:16 --top "免费领盲盒" --bottom "签完家底全没了"
```

封面文案也可以通过 `--cover-json cover_lines.json` 传入，并通过 `--validate-cover-json` 静态校验：

```json
{
  "style": "dark_question",
  "line1": "免费领盲盒",
  "line2": "签完家底全没了",
  "seriesTag": "经济学：比奇堡的故事"
}
```

## 目录结构

| 目录 | 用途 |
| :--- | :--- |
| `raw/` | 只读事实源与一级投递箱（本地使用，不入 Git） |
| `assets/` | 本地视觉与字体资产库（不入 Git，见 [assets/README.md](assets/README.md)） |
| `content/` | 上下文枢纽：风格指南、封面标准、踩坑记录 |
| `output/` | HyperFrames 工程与交付包（本地生成，不入 Git） |
| `scripts/` | 对轴、贴纸、封面、门禁等原子脚本 |

Agent 行为边界与流水线契约见 [AGENTS.md](AGENTS.md)（与 `CLAUDE.md` 内容一致，供不同客户端读取）。
Skill 入口说明见 [SKILL.md](SKILL.md)。

> 可选审计扩展 `.agents/skills/asset-audit/`：本仓不强制安装。存在时 `ci_check.py` 会附带
> Markdown 语法/链接/索引一致性扫描；缺失时这 3 步自动标记 `SKIP`，不影响其余门禁。

## 能力边界与可选外部依赖

本仓**开箱自带**（克隆即用，无需外部技能）：

- 口播稿门禁 `scripts/lint/gatekeeper.py`、反 AI 味 `scripts/lint/auto_heal_linter.py`
- 真音频对轴 `scripts/tools/auto_align_and_slice.py`、单集预检 `scripts/tools/episode_preflight.py`
- 贴纸召回/入库/分镜编译 `recall_candidates.py`、`sticker_ingest.py`、`compile_sticker_scenes.py`
- HyperFrames 底盘构建 `scripts/tools/build_hf_chassis.py`
- 双比例封面压字 `scripts/tools/composite_cover.py`
- 全量只读门禁 `scripts/tools/ci_check.py`、环境体检 `scripts/tools/doctor.py`

其余实用辅助脚本：

| 脚本 | 用途 |
| :--- | :--- |
| `scripts/lint/acoustic_linter.py` | 音频 EBU R128 响度 / 削波检测与切片完整性校验 |
| `scripts/lint/repo_policy_lint.py` | 仓库策略静态门禁（Clean Root / 风格锁死 / 跨仓隔离 / 链接校验） |
| `scripts/tools/build_beat_audit_sheet.py` | 节拍拼版审图生成 |
| `scripts/tools/finalize_mp4.py` | 成片音画封装与交付校验 |
| `scripts/tools/sync_state_card.py` | 扫描 `raw/` 选题目录同步机器状态卡 |
| `scripts/tools/analysis/transcribe_video.py` | 参考视频语音转录（需安装 `requirements-optional.txt`） |

**可选外部接入**（按需自行安装，未装时对应环节降级或跳过，不影响开箱门禁）：

| 环节 | 可选依赖 |
| :--- | :--- |
| 写稿 | 外部写作技能（`BIQIAOBAO_SCRIPT_WRITER_DIR`） |
| 配音 | 克隆音色技能（`VOICE_CLONE_TTS_SKILL_DIR`）或剪映手录 |
| 封面生图 | 封面技能（`BIQIAOBAO_COVER_GENERATOR_DIR`）或自有生图网关 |
| 渲染 | HyperFrames CLI（`~/.agents/skills/hyperframes`） |
| 多平台发布文案 | 发布文案技能（`SOCIAL_PUBLISH_PACK_SKILL_DIR`） |

未安装外部规则库时，`gatekeeper`/`auto_heal_linter` 会自动加载本地默认规则
`scripts/config/lint_rules.example.json`，不会空规则静默通过。

## 资产

仓库**不包含** `assets/bikini-bottom/`（角色/道具贴纸、BGM/SFX）与 `assets/fonts/`（大字体）——它们是约数百 MB 的媒体原料，按需自备。目录约定与生成规范见 [assets/README.md](assets/README.md)。

## 配置

复制 `.env.example` 为 `.env` 并按需填写（生图网关等）。`.env` 已被 `.gitignore` 忽略，切勿提交真实密钥。

## 贡献

见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 免责声明 / Disclaimer

本仓库仅开源**短视频生产工作流、脚本与提示词规范**，不包含任何受版权保护的角色图像、音频或商业字体。
本项目与 Nickelodeon / Paramount Global 或《海绵宝宝》官方无任何关联。示例风格说明仅用于演示动画知识短视频流水线结构，**公开分发或商用前请按 [assets/README.md](assets/README.md) 替换为原创或已获商用授权的视觉、字体与音源素材**。

## 许可

[MIT](LICENSE)。

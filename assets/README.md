# assets —— 本地资产库（不入 Git）

本仓库不发布媒体原料。运行流水线前请在本目录下自备以下资产，目录名与用法必须与脚本约定一致。

## 需要自备的目录

| 目录 | 内容 | 用途 |
| :--- | :--- | :--- |
| `bikini-bottom/` | 角色贴纸、道具贴纸、情景大贴纸（PNG，透明底） | 分镜贴纸、`sticker_ingest.py` 入库 |
| `bikini-bottom/audio/bgm/` | 背景音乐 PCM WAV（已做响度标准化） | 工程背景音乐 |
| `bikini-bottom/audio/sfx/` | 音效 WAV | 动作对齐音效 |
| `fonts/` | 中文大字体（特粗黑体/综艺大黑/方正大黑等） | 封面压字 |

## 目录约定（脚本会读取）

- 生成的道具贴纸入库到 `bikini-bottom/props/generated/`
- 情景大贴纸入库到 `bikini-bottom/props/scene_stickers/`
- 资产清单与语义目录由 `scripts/tools/build_asset_catalog.py` 生成
- **字体命名**：工程默认字体固定为 `assets/fonts/font_0.woff2`（`build_hf_chassis.py` 会把它复制进工程 `assets/fonts/`）。
  自备字体时请保留该文件名，或同步修改 `scripts/config/cover_presets.json` 与相关脚本的字体路径。
- **语义索引**：`scripts/config/assets_semantic_catalog.json` 仅是**示例索引结构**；替换为自备素材后，
  请重跑 `python scripts/tools/build_asset_catalog.py` 重新生成，勿沿用它人的路径。

## 说明

- 贴纸生图风格、封面视觉标准见 [content/模板/比奇堡爆款封面视觉设计标准与资产手册.md](../content/模板/比奇堡爆款封面视觉设计标准与资产手册.md)。
- 缺少资产时，`scripts/tools/doctor.py` 会给出检测结果；`sticker_ingest.py` 可从单张 PNG 或贴纸板网格图切分入库。
- 请自行确认所用角色/字体素材的授权，仓库本身不附带这些媒体文件。

## 用开源 / 自制素材替换默认素材

默认的比奇堡角色是版权形象，**公开分发前请替换为原创或可商用授权的素材**（仓库本身不带任何角色/字体文件）。替换原则：

### 角色与贴纸

- 用原创或 CC0 / 可商用授权角色，保持平涂卡通风、粗黑描边、高饱和配色即可沿用现有流水线。
- 生图仍走槽位模板：`scripts/tools/sticker_ingest.py --scene-prompts "..."` 或按 `content/模板/比奇堡爆款封面视觉设计标准与资产手册.md` 的 prompt 模板产出。
- 入库位置不变：普通道具 → `bikini-bottom/props/generated/`，情景大贴纸 → `bikini-bottom/props/scene_stickers/`；`sticker_ingest.py` 会自动切分、抠透、去边缘脏点。

### 字体（封面压字）

改用开源可商用字体，放 `assets/fonts/`，并同步更新 `scripts/config/cover_presets.json` 与封面手册里的字体名。常用 SIL OFL / 免费商用字体：

- 思源黑体 Source Han Sans（SIL OFL）
- 得意黑 Smiley Sans（SIL OFL）
- 阿里巴巴普惠体、OPPO Sans（官方免费商用授权）

> 各家授权条款以官方为准，商用前自行核对。

### BGM / SFX

用 CC0 / 免版权音源（如 Freesound 的 CC0 素材、Pixabay Music），保持 **WAV 格式 + 响度标准化**（BGM 约 −19 ~ −23 LUFS、限峰 −3 dBTP），文件名与 `audio/bgm/`、`audio/sfx/` 约定一致。

### 替换后的校验

- `python scripts/tools/doctor.py` 会检查字体是否存在、资产数量是否达标。
- `scripts/tools/doctor.py` 里的 `EXPECTED_CHAR_POSES` / `EXPECTED_PROPS_MIN` 是默认数量阈值，替换成自己的素材库后按实际数量调整，或忽略对应告警。
- 大文件一律不入 Git（见根目录 `.gitignore`），保持仓库轻量。

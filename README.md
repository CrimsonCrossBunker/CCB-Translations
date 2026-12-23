# CCB-Translations

《大灾变：净化协议》（*Cataclysm: Cleanwater Bomb*）的**模块化多语言模板与 Crowdin 译文同步仓**。
Modular localization templates and Crowdin translations for *Cataclysm: Cleanwater Bomb*.

- **Crowdin 在线翻译平台 / Online Translation Platform**: https://crowdin.com/project/cataclysm-cleanwater-bomb
- **主游戏仓库 / Main Repository**: https://github.com/CrimsonCrossBunker/Cataclysm-Cleanwater-Bomb
- **翻译进度总览 / Progress**: [PROGRESS.md](./PROGRESS.md)

## 目录结构 / Layout

- `sources/core/`：本体核心拆分模板（6 个文件，行号已剥离以减少无意义 diff）
  1. `01_engine_ui.pot` — C++ 引擎界面、`data/json/ui/`、`data/core/`（**最高优先级**）
  2. `02_items.pot` — 物品、书籍、装备与工具
  3. `03_world_and_creatures.pot` — 地形、家具、怪物、地图与载具
  4. `04_character_and_gameplay.pot` — 职业、变异、技能、配方与通用玩法
  5. `05_npcs_and_dialogue.pot` — NPC 与对话
  6. `06_snippets_and_lore.pot` — 文本片段、报纸、笔记与世界观
- `sources/mods/`：大型 / 特色内置 Mod 独立模板（14 个独立文件 + `other_mods.pot` 兜底）
- `sources/manifest.json`：词条拆分统计元数据
- `translations/<locale>/{core,mods}/*.po`：25 个引擎支持语种的精简译文（跳过未翻译占位条目）

## 全自动同步流程 / Automated Sync Flow

1. **主仓 → 本仓 → Crowdin（零跨仓密钥拉取）**：本仓的 `sync-sources-to-crowdin.yml`（每日 2 次定时 / 手动触发 / `sources/` 变更）直接检出公开主仓 `Cataclysm-Cleanwater-Bomb`，运行 `lang/update_pot.sh` → `validate_pot.py` → `split_pot.py split`，仅在内容变化时提交 `sources/` 并通过官方 Crowdin CLI `--cache` 增量上传。
2. **Crowdin → 本仓**：`sync-translations-from-crowdin.yml`（每 6 小时及手动触发）从 Crowdin 拉取 25 语种译文，经 `scripts/validate_translations.py` 逐文件 `msgfmt -c` 校验后更新 `translations/` 与 `PROGRESS.md`。
3. **本仓 → 主仓构建**：`Cataclysm-Cleanwater-Bomb` 的 `build-translations.yml` **无需任何 Secret**，直接浅克隆本仓，合并校验后编译 `.mo` 并生成 `src/lang_stats.inc`。

（因此主仓无需存放任何翻译密钥或 Deploy Key；所有 Crowdin 凭据仅保存在本仓。）

请勿直接手改 `sources/` 或 `translations/`；所有翻译请在 [Crowdin](https://crowdin.com/project/cataclysm-cleanwater-bomb) 上提交。
Do not hand-edit `sources/` or `translations/`; contribute translations on [Crowdin](https://crowdin.com/project/cataclysm-cleanwater-bomb).

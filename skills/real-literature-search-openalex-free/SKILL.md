---
name: real-literature-search-openalex-free
description: "完全免费的 OpenAlex 循证检索技能：默认无 API key 模式，靠每日免费额度运行，零第三方依赖。OQL 与 filter/search 双语法检索、cursor 分页、study_designs 证据分级、两步 ID 解析、PRISMA 计数链、额度台账、RIS/BibTeX/CSV 与三种参考文献表、十节 md 与 html 报告。绝不凭记忆生成题录，不提供影响因子与分区。"
version: 1.0.6
author: W2Q
platforms: [linux, macos, windows]
agent_created: true
display_name: "免费OpenAlex循证检索•W2Q"
display_name_en: "Free OpenAlex Evidence-Based Literature Search"
description_zh: "完全免费的 OpenAlex 循证检索技能。默认无 API key 模式，靠每日免费额度运行，零第三方依赖，装上 Python 就能跑。交付的不是一份读完就完的列表，而是一条可复现、可核查的证据链：OQL 与 filter 双语法检索式全留存，cursor 游标分页取满每页，按 study_designs 做证据强度分层，作者与机构一律走两步 ID 解析且多义候选交人工裁决，撤稿默认提示而不强制剔除，PRISMA 计数链与额度台账逐项透明，最后导出 RIS、BibTeX、CSV 与 APA、Vancouver、GB7714 参考文献表，并生成十节 md 与 html 报告。适用于系统评价、Meta 分析、开题调研，以及持续盯住某个研究方向。绝不凭记忆生成任何题录，不提供影响因子与分区，不做计量聚合。"
description_en: "A completely free OpenAlex evidence-based literature search skill. It runs by default with no API key on the daily free quota and needs no third-party package. It delivers not a reading list but a reproducible, verifiable evidence chain: OQL and classic filter syntax are both retained, cursor pagination fills every page, results are graded by evidence strength using study_designs, authors and institutions are always resolved through two-step IDs with ambiguous candidates handed to you, retractions are flagged but not silently dropped, PRISMA counts and the quota ledger are transparent, and results export to RIS, BibTeX, CSV plus APA, Vancouver and GB7714 reference lists with a ten-section markdown and HTML report. Built for systematic reviews, meta-analyses, thesis proposals and watching a research area. Never invents a record, never guesses an impact factor, never runs bibliometric aggregation."
tags: [免费, 免费版, 免费工具, free, openalex, 文献检索, literature-search, 循证检索, evidence-based, 系统评价, systematic-review, meta分析, meta-analysis, 证据分级, evidence-grading, 研究设计, study-designs, 随机对照试验, rct, 检索策略, search-strategy, prisma, 额度台账, quota, 两步ID解析, author-disambiguation, 撤稿, retraction, 增量追踪, incremental-watch, ris, bibtex, csv, 参考文献表, citation-style, gb7714, apa, vancouver, 学术检索, 科研工具, research-tool, 无key, no-api-key, 零依赖, stdlib-only]
---

# 免费 OpenAlex 循证检索

> **已按分层瘦身（2026-12-25 · 零信息丢失）**：完整原文（共 283 行 / 21.7 KB）已原封不动归档至 `references/full_spec.md`。开工前先读本索引定位章节，再用 `StartLine`/`EndLine` 按需读取对应段落。

## 核心定位

- **技能名**：`real-literature-search-openalex-free`
- **适用说明**：完全免费的 OpenAlex 循证检索技能：默认无 API key 模式，靠每日免费额度运行，零第三方依赖。OQL 与 filter/search 双语法检索、cursor 分页、study_designs 证据分级、两步 ID 解析、PRISMA 计数链、额度台账、RIS/BibTeX/CSV 与三种参考文献表、十节 md 与 html 报告。绝不凭记忆生成题录，不提供影响因子与分区。

## 章节导航（`references/full_spec.md`）

- **L19–L26**：关于 API key（先读这一段）
- **L27–L47**：这个技能解决什么问题
- **L48–L53**：环境要求
- **L54–L119**：标准执行流程（按编号执行，禁止跳步）
- **L120–L130**：成功判据（每步都要对得上）
- **L131–L152**：必须遵守的纪律（负向规则表）
- **L153–L163**：能力边界（超出时必须明确拒绝 + 给替代路径，不得硬做、不得静默忽略）
- **L164–L212**：命令速查
- **L213–L221**：退出码
- **L222–L236**：产物清单（`--out-dir` 下）
- **L237–L251**：数据字段说明
- **L252–L273**：常见问题
- **L274–L283**：OpenAlex 条款与致谢

## 配套资源

- `references/`：`full_spec.md`、`openalex-api.md`、`search-strategy.md`、`study-designs.md`
- `scripts/`：`oalit.py`

## 执行纪律

1. 执行任何制作、核验、改稿动作前，必须按需读取 `references/full_spec.md` 对应行号区间与配套脚本，严禁凭记忆套模板。
2. 本文件仅作轻量化导航索引；新增或修订细则请同步维护 `references/full_spec.md`。

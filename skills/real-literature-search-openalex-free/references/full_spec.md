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

**适合场景**：检索某主题的文献并交代检索策略、按证据强度给结果分层、查某作者或机构的文献（走两步 ID）、导出 RIS / BibTeX 导入文献管理器、出一份能放进方法附录的报告、持续追踪检索式有没有新文献。

## 关于 API key（先读这一段）

本技能**默认无 key 模式**，靠 OpenAlex 每日免费额度运行（实测额度约每日 $0.10 / 1000 次请求，脚本会实时读取 `X-RateLimit-*` 响应头剩余额度并提前告警）。

如觉得额度不够，**OpenAlex 官方可免费申请 API key 提额**：<https://openalex.org/settings/api>

**本免费版不实现 key 的实际接入流程**——`--api-key` 仅为预留参数，值不会写入任何产物、日志或缓存。

## 这个技能解决什么问题

常见的「关键词检索出报告」工具给你一份列表就结束了：检索策略不留存所以没法复现，命中几千条只下 100 条却不说，RCT 和病例报告混在一起排，按作者名字过滤拿到的其实是别人的作品。

本技能交付的是一条**可复现、可核查、可直接使用**的证据链：

| 维度 | 泛读型工具 | 本技能 |
|---|---|---|
| 检索策略 | 不留存 | OQL 原文 + 经典 `filter` 串 + 上游规范 OQL + 排序 + 语料口径全落 `strategy.json` |
| 数量透明 | 无 | 命中数与下载数分列，命中 > 下载即标「截断：是」 |
| 证据强度 | 按引用数排 | 按 `study_designs` 分七档，系统评价/Meta 与 RCT 置顶 |
| 实体检索 | 按名字过滤（会被上游拒绝） | 强制两步 ID 解析，多义候选进 `needs_review.json` 交你裁决 |
| 额度 | 无概念 | 逐次记账，读真实响应头，额度耗尽**提前中止** |
| 撤稿 | 静默混在结果里 | 默认**提示但不强制剔除**，剔除与否由你决定 |
| 交付物 | 一份报告 | RIS + BibTeX + CSV + 三种参考文献表 + 十节 md/html 报告 |

> **关于影响因子与分区**：本技能**不提供影响因子、分区、任何质量评分**。没有免费权威来源，
> 由记忆给出的数值一定是编的。研究设计层级是**排序信号**，不是质量评分。
> 计量聚合（FWCI / 归一化百分位 / OA 画像 / 引文雪球 / 趋势与高被引榜）为**收费版能力**，
> 免费版只在记录里保留字段读取位，不做任何聚合。

## 环境要求

- Python 3.9+（仅用标准库，**零第三方依赖**）
- **无需 API key**
- 需要能访问 `api.openalex.org`

## 标准执行流程（按编号执行，禁止跳步）

**第 1 步 · 澄清需求**：把研究问题拆成 2–4 个概念块，块内同义词用 OR、块间用 AND，
产出一行 OQL。**OR / NOT / 括号 / 引号短语都会被原样保留**（不需要为了兼容去改写），
写法与限制见 `references/search-strategy.md`。

**第 2 步 · 检索**（真实联网，消耗真实额度）：

```bash
python <SKILL_DIR>/scripts/oalit.py search --oql '<OQL 串>' --max 50 --sort cited_by_count:desc --out-dir ./openalex-out
```

经典语法等价形式（与 `--oql` **互斥**，二选一）：

```bash
python <SKILL_DIR>/scripts/oalit.py search --search "semaglutide" --filter "study_designs.id:randomized-controlled-trial" --year 2020-2025 --out-dir ./openalex-out
```

先只看计划、不花钱、不落产物（**只打印 URL 与估算消耗**）：

```bash
python <SKILL_DIR>/scripts/oalit.py search --oql '<OQL 串>' --max 50 --dry-run --out-dir ./openalex-out
```

**第 3 步 · 看 stderr 告警**：截断、缓存命中、额度、证据误标四类告警都在 stderr。
**命中数大于下载数时必须明确告知用户结果被截断，不得假装检索完成。**

**第 4 步 · 实体解析**（要按作者/机构/期刊检索时**必做**，不许跳过）：

```bash
python <SKILL_DIR>/scripts/oalit.py resolve --type author --name "Jane Doe" --out-dir ./openalex-out
```

拿到 ID 后再检索（**禁止用名字直接过滤**）：

```bash
python <SKILL_DIR>/scripts/oalit.py search --filter "authorships.author.id:A0000000000" --max 50 --out-dir ./openalex-out
```

**第 5 步 · 证据分级**：

```bash
python <SKILL_DIR>/scripts/oalit.py grade --out-dir ./openalex-out
```

stderr 会打分层计数表；要剔除撤稿加 `--exclude-retracted`（默认只提示不剔除）。

**第 6 步 · 导出与出报告**：

```bash
python <SKILL_DIR>/scripts/oalit.py export --style apa vancouver gb7714 --out-dir ./openalex-out
python <SKILL_DIR>/scripts/oalit.py report --title "某方向证据分级调研" --out-dir ./openalex-out
```

**第 7 步 · 长期追踪**（首次建基线，之后只报变化）：

```bash
python <SKILL_DIR>/scripts/oalit.py watch --name <订阅名> --oql '<OQL 串>' --out-dir ./openalex-out
```

**第 8 步 · 额度自查**（随时可跑，只花一次最小请求）：

```bash
python <SKILL_DIR>/scripts/oalit.py quota --out-dir ./openalex-out
```

## 成功判据（每步都要对得上）

| 步骤 | 判据 |
|---|---|
| 第 2 步 | 退出码 0；目录下出现 `records.json` / `strategy.json` / `quota.json`；`records.json` 条数 == `--max`（或小于 `--max` 且已到底）；每条含全部必含字段 |
| 第 2 步（dry-run） | 退出码 0；**没有** `records.json` / `strategy.json` / `quota.json`；`quota.requests` 无从谈起（未发请求） |
| 第 4 步 | 至少 1 个候选且带真实 ID（`A...` / `I...` / `S...` / `T...` / `F...`）与 `works_count`；0 候选时退出码 3 |
| 第 5 步 | `graded.json` 每条有 `evidence_level`；stderr 分层计数表非空 |
| 第 6 步 | 6 个文件齐（`refs.ris` `refs.bib` `refs.csv` `refs_apa.txt` `refs_vancouver.txt` `refs_gb7714.txt`）；`report.md` 十节齐全；**报告第 2 节的 OQL 必须与本轮检索式一致**（不一致说明混进了上一轮结果，脚本会拦截并告警） |
| 第 7 步 | 第二次运行 `new` 应为 0（除非真有新文献） |

## 必须遵守的纪律（负向规则表）

| ❌ 禁止 | 为什么 / 改怎么做 |
|---|---|
| 凭记忆生成题录、DOI、ID | 一切必须来自 API 实际返回；检索不到就直说 |
| 用作者/机构/期刊**名字**直接过滤 | 官方明令禁止，会报错或返回错误结果；先 `resolve` 拿 ID |
| 把「未标记 study_designs」当「非 RCT」 | 实测漏标约 3/10，未标记就是未标记 |
| 命中数 > 下载数却说「检索完成」 | 必须显式告知截断，报告标「截断：是」 |
| 静默剔除撤稿条目 | 默认提示并标记，剔除开关交给用户 |
| 静默切换 `corpus=all` | 默认 core，改口径必须显式声明并写进报告 |
| 提供影响因子 / 分区 / Jadad / RoB 等质量评分 | 无免费权威来源，**明确拒绝并给替代路径**，绝不伪造 |
| 做计量聚合（FWCI 聚合、高被引榜、OA 画像、引文雪球） | 收费版能力；免费版只留字段读取位 |
| 把任务能力当 MCP 封装、或代用户申请 key | 本版不做，只告知申请地址 |
| 下载或镜像全文 PDF | 不在范围内，只保留链接 |
| 缓存命中却说「刚抓的」 | `fetch_origin=cache` 与 `fetched_on` 会如实记录，stderr 也会告警 |
| 忽略 stderr 里的额度告警继续猛跑 | 额度是**会耗尽**的；耗尽后脚本退出码 3 并中止 |
| 在同一个 `--out-dir` 里连续跑不同检索式却不管遗留 | 旧 `records.json` 会变成「新策略 + 旧结果」的拼装件；脚本按 `source_oql` 做同源校验，不同源一律清空并告警，**不要绕过** |
| 把 `identified` 当「库检出全部记录」 | 本技能的 `identified` 是**本次实际下载条数**；库中命中数单独记 `library_hits`，两者不可混算 |
| 手工把别处的记录丢进 `records.json` 再出报告 | `grade` / `export` / `report` 三个入口都会先做「消费前置校验」；记录与 `strategy.json` 不同源时**拒绝出报告**（退出码 1），不许绕过 |
| 把上次检索中止后留下的数据当「这次跑完了」 | 中途中止的产物里 `strategy.json` 标记了 `aborted=true` / `abort_kind`，报告开头会写明「不完整结果集」；它不是该检索式的完整检出 |
| 把 `library_hits` 当精确记录数 | 文本检索的 `count` 是上游的**近似命中量**（同一时刻不同写法可能有百分之十几浮动）；精确值只认本次实际下载条数 |

## 能力边界（超出时必须明确拒绝 + 给替代路径，不得硬做、不得静默忽略）

| 能做 | **不能做** |
|---|---|
| OQL 与经典 `filter` 双语法检索、年份/类型/设计筛选、服务端排序 | 计量聚合（FWCI / 百分位 / OA 画像 / 引文雪球 / 趋势 / 高被引榜） |
| 作者/机构/期刊/主题/资助方两步 ID 解析与多义候选裁决 | 影响因子、期刊分区、任何质量评分 |
| `study_designs` 七档证据分级、强证据组对照 | API key 的实际接入与申请引导（仅告知地址） |
| 撤稿标记与可选剔除、PRISMA 计数、额度台账 | MCP 通道封装 |
| RIS / BibTeX / CSV / 三种参考文献表 + 十节 md/html 报告 | 全文 PDF 抓取与转存 |
| `watch` 增量追踪（只报 new / updated） | 按名字直接过滤实体 |

## 命令速查

```bash
# 检索（--oql 与 --search/--filter 互斥，二选一）
python <SKILL_DIR>/scripts/oalit.py search --oql '<OQL>' [--max 100] [--per-page 100]
  [--sort cited_by_count:desc] [--year 2020-2025] [--type article] [--exclude-retracted]
  [--dry-run] [--corpus core|all] [--out-dir DIR] [--json]

# 实体解析
python <SKILL_DIR>/scripts/oalit.py resolve --type author|institution|source|topic|funder
  --name "<名称>" [--limit 5] [--out-dir DIR] [--json]

# 证据分级
python <SKILL_DIR>/scripts/oalit.py grade [--in FILE] [--exclude-retracted] [--out-dir DIR] [--json]

# 导出（默认三种风格全出，共 6 个文件）
python <SKILL_DIR>/scripts/oalit.py export [--style apa vancouver gb7714] [--in FILE]
  [--out-dir DIR] [--json]

# 报告（十节，md + 自包含 html）
python <SKILL_DIR>/scripts/oalit.py report --title "..." [--with-abstract] [--no-html]
  [--in FILE] [--out-dir DIR] [--json]

# 增量追踪
python <SKILL_DIR>/scripts/oalit.py watch --name <订阅名> [--oql '<OQL>'] [--search ...] [--filter ...]
  [--max 100] [--out-dir DIR] [--json]

# 额度自查
python <SKILL_DIR>/scripts/oalit.py quota [--out-dir DIR] [--json]

# 离线自检（编译黄金用例与守护；不联网、不花额度，可反复跑）
python <SKILL_DIR>/scripts/oalit.py self-test [--json]
```

### 通用开关

| 开关 | 作用 |
|---|---|
| `--out-dir DIR` | 产物目录（默认 `./openalex-out`） |
| `--json` | stdout 只输出一行 JSON；所有人类可读信息转 stderr |
| `--no-cache` | 不读也不写本地缓存，强制实时请求 |
| `--cache-ttl SEC` | 缓存有效期（默认 86400 = 24 小时） |
| `--mailto EMAIL` | polite pool 邮箱（也可设环境变量 `OPENALEX_MAILTO`） |
| `--min-interval SEC` | 请求最小间隔（默认 0.15 秒，额度感知节流，**不是**固定 3 秒） |
| `--corpus core|all` | 语料口径（默认 core，改口径必须显式写） |
| `--force` | 额度耗尽时仍继续（自担超额风险） |
| `--verbose` | 打印每个请求 URL 与状态码（敏感参数已脱敏） |
| `--api-key` | 预留参数，**本版不使用**，值不落盘 |

## 退出码

| 码 | 语义 | 怎么办 |
|---|---|---|
| 0 | 成功（含「有截断告警」这类非致命情形，告警走 stderr） | 若 stderr 有告警，读它 |
| 1 | 用法 / 输入错误（缺检索式、`--max` 非正、字段前缀不在白名单、`--in` 文件不存在） | 按 stderr 提示修正参数后重跑 |
| 2 | 上游不可用（网络失败、非 200、429 重试耗尽、响应结构非预期） | 已自动退避 1→2→4→8 秒共 5 次；检查网络与额度 |
| 3 | 业务失败（0 命中、ID 解析无候选、额度不足以发起本次请求） | **不是程序故障**：放宽检索式 / 换更完整的实体名 / 等额度重置或加 `--force` |

## 产物清单（`--out-dir` 下）

| 文件 | 说明 |
|---|---|
| `records.json` | 检索到的记录（每条含全部必含字段 + 检索溯源） |
| `strategy.json` | 检索策略留存：OQL、上游规范 OQL、`search`、`filter`、排序、语料、命中数、下载数、截断 |
| `quota.json` | 额度台账：真实请求数、估算消耗、单价、上游剩余额度与重置倒计时 |
| `graded.json` | 分级后的记录（每条带 `evidence_level` / `evidence_label`） |
| `refs.ris` / `refs.bib` / `refs.csv` | 导出三件套（CSV 带 UTF-8 BOM，Excel 直接打开不乱码） |
| `refs_apa.txt` / `refs_vancouver.txt` / `refs_gb7714.txt` | 三种风格参考文献表 |
| `report.md` / `report.html` | 十节报告（html 自包含，可双击打开） |
| `resolve_<type>__<名称>.json` / `needs_review.json` | 实体候选表（**按查询名分文件，不互相覆盖**）/ 多义候选簇（待人工裁决） |
| `delta_<name>.json` + `state/<name>.json` | 增量结果（只含 new / updated）与状态文件 |
| `.cache/` | 响应缓存（不打包、不发布） |

## 数据字段说明

| 字段 | 含义 |
|---|---|
| `id` / `doi` / `title` / `publication_year` / `publication_date` / `type` | 基本题录 |
| `cited_by_count` / `fwci` / `citation_normalized_percentile` | 被引与归一化影响力（**仅读取位，本版不聚合**） |
| `study_designs` / `evidence_level` / `evidence_label` / `design_ids` | 研究设计与本技能给出的证据档位 |
| `authorships` / `authors` / `primary_location` / `venue` | 作者与来源 |
| `open_access` | 开放获取状态（**仅读取位**） |
| `is_retracted` | 是否撤稿 |
| `abstract` | 由 `abstract_inverted_index` 解码还原的摘要；缺失为空串 |
| `referenced_works` / `related_works` | 引用图字段（**仅读取位，本版不做雪球扩展**） |
| `fetch_origin` / `retrieved_at` | 字节来源（`network` / `cache`）与抓取时刻 |
| `total_results` / `downloaded_count` / `corpus` | 溯源：库中命中数、本次下载数、语料口径 |

## 常见问题

| 问题 | 回答 |
|---|---|
| 为什么「命中 25766 条」却只给了 50 条？ | `--max` 是下载上限，命中数另记。stderr 会告警截断，报告标「截断：是」。要更多就提高 `--max` 或细化检索式。 |
| 为什么结果里几乎全是「未分级」？ | OpenAlex 只对有把握的作品打设计标签（实测约漏标 3/10）。**未标记不等于非 RCT**，只能当「未标记」对待。 |
| 为什么我按作者名字检索报错 / 结果不对？ | 官方禁止按名字过滤。请 `resolve --type author` 拿 ID，再用 `authorships.author.id:<ID>` 检索。 |
| 为什么 `design:randomized-controlled-trial` 写成完整 URL 就 0 命中？ | 上游只认短 id；全 URL 写法是**静默 0 命中**（HTTP 200 不报错）。见 `references/study-designs.md`。 |
| OQL 里的 OR / NOT / 括号会被保留吗？ | **会，原样透传给上游 `search`**（上游原生解析布尔结构，实测 HTTP 200 且 `meta.x_query.oql` 回显嵌套结构）。只有 `field:value` 会被抽到 `filter`。 |
| 为什么 `a OR year:2020` 直接报错退出码 1？ | 字段条件与文本项混在同一个 OR 组里没有等价的 `filter` 表达。这是**刻意报错**，绝不静默改你的检索式；改成顶层 AND 或用 `--filter` 单独传即可。 |
| 第二次跑同样的检索为什么没打网络？ | 命中了本地缓存，记录里 `fetch_origin=cache`、`quota.json` 请求数为 0。要实时结果加 `--no-cache`。 |
| 额度用完了怎么办？ | 脚本会读响应头提前中止（退出码 3）。**余额低于单次请求单价时也会提前中止**，不会硬发被拒。可等重置（倒计时见 `quota` 命令），或到 <https://openalex.org/settings/api> 免费申请官方 key 提额。 |
| 中途中止了，已经取到的记录还在吗？ | **在，而且不限于额度中止**——网络异常、上游 5xx、超时、响应结构异常，任何一种中途失败都会把已取到的页连同 `strategy.json`（标记 `aborted=true` / `abort_kind`）与 `quota.json` 一起落盘；一条都没取到时**不会**用空结果覆盖上一次成功的 `records.json`。 |
| 上一次检索失败后直接出报告会怎样？ | 不会静默复用。`strategy.json` 记录了这次失败，`report` 会在报告开头写明「不完整结果集」；若目录里的记录又是更早那条检索式的，则直接**拒绝出报告**（退出码 1）并告诉你两个检索式各是什么。 |
| 我把记录从别的目录拷过来出报告，为什么被拒？ | `grade` / `export` / `report` 三个入口共用同一道「消费前置校验」：每条记录的 `source_oql` 必须与 `strategy.json` 登记的检索式同源。这是对「可核查证据链」的保护，不是刁难——请分别在各自目录出报告后人工合并。 |
| 报告里的 `library_hits` 能不能当精确记录数？ | **不能**。文本检索的 `count` 是上游的近似命中量（同一时刻不同写法之间可能有百分之十几的浮动）。它是看量级的；精确值只有本次实际下载条数。 |
| 上次检索失败/0 命中，这次出报告会不会混进旧结果？ | **不会**。脚本用每条记录的 `source_oql` 与本次检索式做同源校验；不同源的遗留会被判定为上一轮结果并清空（派生件 `graded.json` 一并删除），stderr 明确告警。 |
| 0 条记录时 `report` 为什么是退出码 1 而不是 3？ | 文件名存在但内容为空属于「输入不成套」，归用法/输入错误。**话术会区分成因**：确实 0 命中 / 上次中止未取到 / 目录里没有 strategy.json 无法判断，三句各不相同。 |
| 怎么确认 OQL 编译没被悄悄改写？ | 两条路：① 跑 `python <SKILL_DIR>/scripts/oalit.py self-test`（离线、不花额度，41 条用例含 13 条编译黄金用例，结果表走 stdout）；② 看 `strategy.json` 的 `oql_canonical`——那是上游回赠的规范 OQL，与你的 `oql` 对一遍即可。 |
| 能给我影响因子吗？ | 不能，也没有免费权威来源。研究设计层级是排序信号，不是质量评分。 |
| 能做引文雪球或高被引榜吗？ | 不能，属收费版能力。免费版只在记录里保留 `referenced_works` / `related_works` / `fwci` 的读取位。 |

## OpenAlex 条款与致谢

本技能通过 OpenAlex 官方 API 获取**元数据**（CC0，可自由使用与再分发），并遵守其使用条款：

1. **不暗示 OpenAlex 官方背书** —— 名称与文案均为描述性使用。
2. **不规避速率与额度限制** —— 额度感知节流，额度耗尽即中止，不并发绕过。
3. **不存储、不镜像全文 PDF** —— 只保留链接。
4. 产物中携带致谢与引用句：

> Priem, Piwowar & Orr (2022). OpenAlex: A fully-open index of scholarly works, authors, venues, institutions, and concepts. arXiv:2205.01833. <https://doi.org/10.48550/arXiv.2205.01833>

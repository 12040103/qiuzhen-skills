# study_designs 实测全集与证据分级映射

> **本表是实测得到的，不是凭记忆编的。**
> 复测命令（真实请求，无 key，list 价 $0.0001）：
>
> ```
> https://api.openalex.org/works?group_by=study_designs.id&per_page=200
> ```
>
> 实测返回 **7 个 id**（`meta.count` = 328,917,389；`groups_count` = 7）。

## 1. 实测全集

| # | 短 id | 上游 display_name | 实测作品数 | 本技能档位 | 档位中文名 |
|---|---|---|---|---|---|
| 1 | `systematic-review` | Systematic Review | 1,163,838 | `systematic_review_meta` | 系统评价/Meta分析 |
| 2 | `meta-analysis` | Meta-Analysis | 381,939 | `systematic_review_meta` | 系统评价/Meta分析 |
| 3 | `randomized-controlled-trial` | Randomized Controlled Trial | 624,966 | `randomized_controlled_trial` | 随机对照试验 |
| 4 | `clinical-trial` | Clinical Trial | 1,950,384 | `clinical_trial` | 临床试验 |
| 5 | `observational-study` | Observational Study | 14,821,273 | `observational_study` | 观察性研究 |
| 6 | `case-report` | Case Report | 3,191,280 | `case_report` | 病例报告 |
| 7 | `study-protocol` | Study Protocol | 101,460 | `study_protocol` | 研究方案 |

**为什么是 7 档而不是规划的 5 档**：规划的五级梯度是
「系统评价/Meta → RCT → 临床试验 → 观察性 → 病例报告」，
实测全集里多出一个 `study-protocol`（研究方案）。它是**已知 id**，不能归入「未分级」，
故单列为第 6 档、排在最后（方案本身不含结果，证据强度最低）。
`systematic-review` 与 `meta-analysis` 按规划并为一档。

## 2. 档位权重与强证据组

| 权重 | 档位 key | 说明 |
|---|---|---|
| 1 | `systematic_review_meta` | ★ 强证据组 |
| 2 | `randomized_controlled_trial` | ★ 强证据组 |
| 3 | `clinical_trial` | |
| 4 | `observational_study` | |
| 5 | `case_report` | |
| 6 | `study_protocol` | 实测多出的第 7 个 id |
| 99 | `ungraded` | 未分级（**永远垫底，且永不猜测**） |

**强证据组 = 权重 1 + 2**（系统评价/Meta分析 + 随机对照试验），报告第 5 节用它做对照。

## 3. 多标签取最高档

实测同一作品可同时带多个 design（例如
`randomized-controlled-trial` + `clinical-trial`）。取法：**取权重最小（最强）的那个**，
不做平均、不做投票。

## 4. 未知 id 的处置纪律

- 作品里出现本表未收录的 id → 该条 `evidence_level = "ungraded"`、
  原始 id 原样保留在 `unknown_design_ids`，**并在 stderr 打告警**。
- **绝不崩溃、绝不猜测、绝不静默丢弃。**
- 新 id 出现时，应把它补进本文表格与 `scripts/oalit.py` 的 `STUDY_DESIGN_LEVELS`，
  而不是让代码「猜一个大概的档位」。

## 5. 过滤时的坑（实测）

| 写法 | 实测 count |
|---|---|
| `filter=study_designs.id:randomized-controlled-trial`（短 id） | **624,966** ✅ |
| `filter=study_designs.id:https://openalex.org/study_designs/randomized-controlled-trial`（全 URL） | **0** ❌ |

全 URL 写法是**静默 0 命中**（HTTP 200，不报错），最容易被误读成「这个主题没有 RCT」。
本技能的所有 design 过滤一律用短 id。

## 6. 漏标告警（必须随产物一起出现）

OpenAlex 只对「有把握」的作品打设计标签，实测约**漏标 3/10 的 RCT**；
且 `!rct` 这类过滤会把漏标项也一起圈进去。因此：

- **未标记 ≠ 非 RCT**；
- 未打标签的条目只能按「未标记」对待，不能当「不是随机对照试验」；
- 设计层级是**排序信号**，不是质量评分——本技能不提供也不伪造任何质量评分。

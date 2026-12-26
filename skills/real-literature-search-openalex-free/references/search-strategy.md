# OQL 编译规则与双语法对照

## 1. 编译原则：**原样透传**（v1.0.1 起）

OpenAlex 的 `/works` 端点**不接受 `oql` 参数**（实测 HTTP 400），
所以本技能的 `--oql`（科研用户习惯的布尔检索式）由脚本本地编译成
`search` + `filter` 再发出去；两条语法**同时落盘**、可互相复核。

编译只有一条主线：**文本子树整段原样送进 `search`**，
AND / OR / NOT / 括号 / 引号短语全部保留，不拆解、不重组。

这条原则是被实测打出来的，不是设计偏好：

| 实测（真实请求） | 结果 |
|---|---|
| `search=semaglutide AND (obesity OR "weight loss")` | HTTP **200**，`meta.x_query.oql` 原样回显嵌套结构：<br>`get works where full text has (semaglutide AND (stemmed "weight loss" OR obesity))` |
| `search=semaglutide AND obesity OR weight loss` | HTTP 200，回显 `weight loss OR (obesity AND semaglutide)` —— **AND 优先级高于 OR**，括号/优先级由上游解析 |
| `search=semaglutide NOT mice` | HTTP 200，命中数 26,735 < 基线 `semaglutide` 的 36,042 —— NOT 确实生效 |
| `search="weight loss" AND obesity` | HTTP 200，回显里出现 `stemmed "weight loss"` —— 引号短语被识别为短语 |
| `search=semaglutide AND (obesity OR (weight loss AND tirzepatide))` | HTTP 200，回显 `(semaglutide AND (obesity OR (tirzepatide AND weight loss)))` —— **多层嵌套按 AND>OR 解析**，`library_hits=8485`（v1.0.2 真机复核） |

> ⚠️ v1.0.0 曾采用「拆解重组」：把 OR 的文本项抽出来编译成
> `filter=title.search:a|b|c`。实测把
> `semaglutide AND ("weight loss" OR obesity)` 编译成了**纯 OR**，
> 命中集从 25,610 放大到 397,460（15.5×），遗漏 64.8%，top50 只重合 16 条。
> 那个版本的前提「上游 `search` 只支持 AND」是错的，已被上述实测证伪。

## 2. 支持的写法

| 写法 | 例子 | 编译结果 |
|---|---|---|
| 裸词 | `semaglutide` | `search=semaglutide` |
| 引号短语 | `"weight loss"` | `search="weight loss"` —— **引号保留**，作一个短语 |
| 隐式 AND | `semaglutide obesity` | `search=semaglutide obesity`（还原为空格，不改写用户形态） |
| 显式 AND | `semaglutide AND obesity` | `search=semaglutide AND obesity` |
| OR | `("weight loss" OR obesity)` | `search=("weight loss" OR obesity)` —— **原样透传，不再降级到标题层** |
| 括号 | `a AND (b OR c)` | `search=a AND (b OR c)` |
| NOT | `semaglutide NOT mice` | `search=semaglutide NOT mice` —— **原生支持，参与检索** |
| NOT + 括号 | `NOT (mice OR rats)` | `search=NOT (mice OR rats)` |
| 多层嵌套 | `a AND (b OR (c AND d))` | `search=a AND (b OR c AND d)` —— AND 优先级高于 OR，**内层冗余括号省掉**（真机复核回显一致，见 §1） |
| 字段条件（顶层 AND） | `semaglutide AND year:2023` | `search=semaglutide` + `filter=publication_year:2023` |
| 同字段多值 OR | `year:2020 OR year:2023` | `filter=publication_year:2020\|2023` |

运算符大小写均可（`and` / `AND` 同义），脚本统一规范化为大写。

## 3. 字段条件（`field:value`）能放哪儿

`search` 与 `filter` 之间是 **AND** 关系，所以只有两类字段条件能等价下推：

| 位置 | 处理 |
|---|---|
| 顶层 AND 链上（含被括号包住的 AND 链） | 并入 `filter` ✅ |
| 同一字段的多值 OR（`year:2020 OR year:2023`） | 合并为 `filter=<key>:2020\|2023` ✅ |
| 被 NOT 修饰（`NOT year:2020`） | **报用法错误退出码 1** ❌（filter 层不支持取反，没有等价表达） |
| 与文本项混在同一个 OR 组里（`a OR year:2020`） | **报用法错误退出码 1** ❌ |

后两类绝不静默丢弃、绝不降级——它们无法等价表达，悄悄改掉等于篡改检索式。
报错信息会直接告诉你怎么改（改成顶层 AND，或用 `--filter` 单独传）。

带空格的字段值请用引号包裹（`title:"weight loss"`），引号**原样**透传给
`filter`；上游若不接受会以 HTTP 错误**显式**返回（退出码 2），不会静默改检索式。

## 4. 字段白名单（`field:value`）

不在表内的前缀一律**报用法错误（退出码 1）**，绝不把垃圾参数发给上游换一个 400。

| 可写前缀 | 编译为 |
|---|---|
| `year` / `publication_year` | `publication_year` |
| `date` / `publication_date` | `publication_date` |
| `type` | `type` |
| `design` / `study_designs.id` | `study_designs.id`（**短 id**） |
| `title` / `title.search` | `title.search` |
| `doi` | `doi` |
| `author.id` / `authors.id` | `authorships.author.id` |
| `institution.id` / `institutions.id` | `authorships.institutions.id` |
| `source.id` | `primary_location.source.id` |
| `topic.id` | `topics.id` |
| `funder.id` | `funders.id` |
| `country` | `authorships.countries` |
| `is_retracted` | `is_retracted` |
| `is_oa` | `open_access.is_oa` |
| `cited_by_count` | `cited_by_count` |

命令行另有三个专用开关，等价于往 `filter` 追加条件：
`--year`（`publication_year`）、`--type`（`type`）、`--exclude-retracted`（`is_retracted:false`）。

## 5. 双语法对照（同一次检索，两条都落盘）

| 形态 | 例子 |
|---|---|
| OQL（人类可读，可粘进方法附录） | `semaglutide AND ("weight loss" OR obesity)` |
| 经典语法 `search` | `semaglutide AND ("weight loss" OR obesity)`（原样） |
| 经典语法 `filter` | `study_designs.id:randomized-controlled-trial,publication_year:2020-2025` |
| 上游规范 OQL（`meta.x_query.oql` 回赠） | `get works where full text has (semaglutide AND (stemmed "weight loss" OR obesity))` |

`strategy.json` 四者全留：`oql` / `oql_canonical` / `search` / `filter`，
外加 `sort`、`per_page`、`corpus`、`total_results`、`downloaded`、`truncated`。

**复核技巧**：`oql_canonical` 是上游回赠的规范 OQL，拿它跟你的 `oql` 对一遍，
就能确认布尔结构有没有被改写——这是免费的自检（就在同一份响应里，不多花额度）。

## 6. 概念块写法（系统评价推荐）

按 PICO 拆 2–4 个概念块，块内同义词用 OR、块间用 AND，括号分组：

```
(("weight loss" OR obesity OR overweight) AND (semaglutide OR tirzepatide OR liraglutide)) AND design:randomized-controlled-trial
```

v1.0.1 起这个写法**能被完整保留**：文本部分走 `search` 全文通道，
`design:...` 单独进 `filter`，两者 AND 组合。不再需要为了保住布尔结构
去绕 `--filter` 手动拼。

## 7. 负向规则（写检索式时不要做）

| ❌ 不要 | 原因 |
|---|---|
| 用作者/机构/期刊**名字**直接过滤 | 官方明令禁止，会报错或返回错误结果；必须 `resolve` 拿 ID（两步法） |
| 用完整 URL 写 design 过滤 | 实测静默 0 命中（见 `study-designs.md` §5） |
| 把「未标记 design」当「非 RCT」 | 漏标约 3/10，未标记就是未标记 |
| 以为 OQL 会被服务端解析 | 服务端不认 `oql` 参数，本技能是本地编译 |
| 用 `--max` 冒充「命中数」 | `--max` 只是下载上限，命中数另记（`library_hits`），两者不可混算 |
| 把 `identified` 当「库检出全部记录」 | 本技能的 `identified` 是**本次实际下载条数**；库检出数记在 `library_hits` |
| 在同一 OR 组里混写文本项和字段条件 | 无法等价编译，脚本会报用法错误——这是刻意的，不是 bug |

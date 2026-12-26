# OpenAlex API 实测记录

> 本文所有结论均来自**真实请求**（2026-10-11，无 API key），不是文档摘抄。
> 复测命令一律写 `python`，不绑定具体解释器版本与本机路径。

## 1. 端点

| 用途 | 端点 | 实测结论 |
|---|---|---|
| 作品检索 / 列表 | `https://api.openalex.org/works` | 唯一数据入口；支持 `filter` / `search` / `sort` / `select` / `cursor` / `per_page` / `corpus` |
| 实体解析 | `https://api.openalex.org/{authors,institutions,sources,topics,funders}` | `?search=<名>` 取候选 ID；`select=id,display_name,works_count,cited_by_count` 五类端点**均实测通过** |
| 额度自查 | 同上 `works`（最小请求） | 只为读 `X-RateLimit-*` 响应头 |

**关于 OQL（重要，别踩）**：OpenAlex 的 `oql` **不是** `/works` 的合法查询参数——
实测 `works?oql=semaglutide AND obesity` 返回 **HTTP 400**，错误原文：

```
oql is not a valid parameter. Valid parameters are: apc_sum, api-key, api_key,
cited_by_count_sum, corpus, cursor, data-version, data_version, filter, format,
group-by, group-bys, group_by, group_bys, include-xpac, include_xpac, mailto,
page, per-page, per_page, q, rerank, sample, search, seed, select, sort, warm.
```

`https://api.openalex.org/?oql=...` 是**根端点**的 OQL，语法是
`get works where title has (semaglutide)` 这种整句式，与布尔检索式不同。
因此本技能的 `--oql` 是**本地编译**：把布尔检索式编译成 `search` + `filter` 再发请求，
编译规则见 `search-strategy.md`。

**上游会回赠规范 OQL**：每次响应的 `meta.x_query.oql` 会给出上游对该请求的规范 OQL 串，
本技能把它落进 `strategy.json` 的 `oql_canonical`，用于人工复核（可原样粘进方法附录）。

## 2. 计费（免费版第一约束）

实测响应头（真实请求，无 key）：

| 头 | 实测值 | 含义 |
|---|---|---|
| `X-RateLimit-Limit-USD` | `0.1` | 每日免费额度上限（美元） |
| `X-RateLimit-Remaining-USD` | 逐次递减 | 当日剩余额度 |
| `X-RateLimit-Limit` | `1000` | 每日请求数上限 |
| `X-RateLimit-Remaining` | 逐次递减 | 当日剩余请求数 |
| `X-RateLimit-Reset` | 秒数 | 距额度重置的秒数 |
| `X-RateLimit-Cost-USD` | `0.0001` / `0.001` | 本次请求实际消耗 |
| `X-RateLimit-Credits-Used` | `1` / `10` | 本次消耗的点数 |

单价实测：

| 请求类型 | 单价 | 判定方法 |
|---|---|---|
| list（纯 `filter`） | **$0.0001** | `filter` 里不含 `.search` |
| search（带 `search` 参数，或 `filter` 含 `.search`） | **$0.001** | 贵 10 倍 |
| rerank | $0.002（本版不用） | — |
| autocomplete / 单实体详情 | $0 | 本版未依赖 |

**结论**：`per_page` 必须取满（默认 100，上限 200），否则同样条数要多付好几倍请求。

## 3. 分页

- 用 **`cursor=*`** 起手，后续用响应 `meta.next_cursor` 续页；`meta.next_cursor` 为空即到底。
- **不要**用 `start` / `max_results`（那是 arXiv 的形态，OpenAlex 服务端不接受，会被当无效参数）。
- `per_page` 上限 **200**；`select` 用来裁字段，省体积也省解析。
- 用 cursor 时不要同时传 `page`（两者是两套分页）。

## 4. 字段结构（实测）

```jsonc
// works 单条（已用 select 裁剪）
{
  "id": "https://openalex.org/W0000000000",
  "doi": "https://doi.org/10.0000/placeholder.0000000",
  "title": "...",
  "publication_year": 2017,
  "publication_date": "2017-01-01",
  "type": "article",
  "cited_by_count": 1234,
  "study_designs": [
    {"id": "https://openalex.org/study-designs/randomized-controlled-trial",
     "display_name": "Randomized Controlled Trial"},
    {"id": "https://openalex.org/study-designs/clinical-trial",
     "display_name": "Clinical Trial"}
  ],
  "authorships": [{"author_position": "first",
                   "author": {"id": "https://openalex.org/A...", "display_name": "..."},
                   "institutions": [], "countries": []}],
  "primary_location": {"source": {"display_name": "Kidney & Blood Pressure Research", ...},
                       "landing_page_url": "...", "pdf_url": null},
  "open_access": {"is_oa": true, "oa_status": "gold", "oa_url": "..."},
  "is_retracted": false,
  "abstract_inverted_index": {"To": [0], "the": [1, 42], ...},
  "referenced_works": ["https://openalex.org/W..."],   // 实测约几十条
  "related_works":    ["https://openalex.org/W..."],   // 实测 10 条
  "fwci": 1.9013,
  "citation_normalized_percentile": {"value": 0.877, "is_in_top_1_percent": false,
                                     "is_in_top_10_percent": false}
}
```

要点：

1. **摘要是倒排索引** `abstract_inverted_index`（词 → 位置数组），必须解码还原文本；
   缺该字段一律当空串，**不得抛异常**。
2. `study_designs` 可能是**多个**（同一作品既 RCT 又 Clinical Trial），取**最高档**。
3. id 的两种写法（**极易混**）：
   - 作品字段里：`https://openalex.org/**study-designs**/randomized-controlled-trial`（连字符）
   - `group_by` 返回的 key：`https://openalex.org/**study_designs**/...`（下划线）
   - 作 filter 时只认**短 id**：`study_designs.id:randomized-controlled-trial`（实测 624966 条）；
     写完整 URL 实测返回 **count=0**（静默 0 命中，不是报错，最容易被当成「这个主题没有 RCT」）。

## 5. 过滤与排序实测

| 写法 | 实测结果 |
|---|---|
| `filter=publication_year:2020-2025` | 正常（count 6947 万级） |
| `filter=is_retracted:false` | 正常 |
| `filter=type:article` | 正常 |
| `filter=title.search:semaglutide obesity` | 标题内 AND（count 1624） |
| `filter=title.search:semaglutide\|obesity` | 标题内 **OR**（count 360674，上游回赠 OQL 显示 `title has (obesity OR semaglutide)`） |
| `search=semaglutide obesity` | 全文 AND（count 25766） |
| `sort=cited_by_count:desc` | 正常（服务端排序，实测首条 5090 被引） |
| `corpus=all` | 正常（上游回赠 OQL 显示 `all corpora`） |

**`search` 参数只支持 AND**——这是 OQL 编译时遇到 OR 必须换 `title.search` 通道的根本原因。

## 6. 限额与退避

- 429 / 5xx 走指数退避重试（1s → 2s → 4s → 8s，共 5 次尝试），仍失败退出码 2。
- 额度耗尽（响应头 remaining ≤ 0）**提前中止**并报退出码 3，`--force` 才继续。
- 节流是**额度感知的最小间隔**（默认 0.15 秒），不是 arXiv 那种 3 秒串行硬约束。

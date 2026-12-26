#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""oalit.py — OpenAlex 免费版循证检索管线主入口（零第三方依赖）。

子命令：search / resolve / grade / export / report / watch / quota

设计要点（全部经真实请求实测确认，见 references/openalex-api.md）：
  * OpenAlex HTTP API：https://api.openalex.org（可用 --api-base 覆盖）
  * **无 API key 模式**：每日免费额度（实测响应头 X-RateLimit-Limit-USD=0.1、
    X-RateLimit-Limit=1000）。本版不实现 key 接入，仅预留 --api-key 参数且值不落盘。
  * 计费：list（纯 filter）$0.0001 / 次，search（含 search 参数或 .search 过滤）$0.001 / 次。
    因此 per_page 取满（默认 100）以省额度。
  * 分页：cursor=* 游标分页（meta.next_cursor），不用 start/max_results。
  * 节流：额度感知的最小间隔（默认 0.15 秒），不是 arXiv 那种 3 秒串行硬约束。
  * 摘要为 abstract_inverted_index 倒排结构，须解码还原。

退出码：0 成功 / 1 用法与输入错误 / 2 上游不可用 / 3 业务失败。
"""
import argparse
import csv
import hashlib
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

# 被开发的 skill 目录里只应留 skill 自身文件；禁用字节码缓存，
# 让 __pycache__/ 残留**结构上不可能发生**（打包器是全量收包的）。
sys.dont_write_bytecode = True

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

# ---------------------------------------------------------------- 常量

OPENALEX_BASE = "https://api.openalex.org"
WORKS_PATH = "/works"

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_UPSTREAM = 2
EXIT_BUSINESS = 3

#: 额度感知节流：OpenAlex 是「每秒 10 请求 / 每日额度」模型，
#: 不是 arXiv 的「3 秒串行硬约束」。默认 0.15 秒既远离限流也不浪费时间。
DEFAULT_MIN_INTERVAL = 0.15
#: 429/5xx 指数退避（2^attempt），最多 5 次尝试。
RETRY_BACKOFFS = (1, 2, 4, 8)
#: HTTP 重试状态码
RETRY_STATUS = (408, 429, 500, 502, 503, 504)

#: 单价（USD / 次）。实测响应头 X-RateLimit-Cost-USD 核对。
PRICE_LIST = 0.0001      # 纯 filter 列表请求
PRICE_SEARCH = 0.001     # 含 search 参数或 .search 过滤的检索请求
PRICE_RERANK = 0.002     # rerank（本版不使用，仅台账列出）
PRICE_FREE = 0.0         # autocomplete / 单实体详情

#: 缓存有效期（秒）。0 = 不读缓存；负数 = 永不过期。
CACHE_TTL_DEFAULT = 24 * 3600

USER_AGENT = "oalit/1.0.0 (+OpenAlex evidence-based literature pipeline; stdlib only)"
DEFAULT_OUT_DIR = "./openalex-out"

#: 每次请求固定裁剪的字段（F5）。摘要取倒排结构，本地解码。
API_SELECT = ",".join([
    "id", "doi", "title", "publication_year", "publication_date", "type",
    "cited_by_count", "study_designs", "authorships", "primary_location",
    "open_access", "is_retracted", "abstract_inverted_index",
    "referenced_works", "related_works", "fwci", "citation_normalized_percentile",
])

#: 记录必含字段集（规格书 §6 承诺 12）。
RECORD_FIELDS = [
    "id", "doi", "title", "publication_year", "publication_date", "type",
    "cited_by_count", "study_designs", "authorships", "primary_location",
    "open_access", "is_retracted", "abstract", "referenced_works", "related_works",
    "fwci", "citation_normalized_percentile", "fetch_origin", "retrieved_at",
]

DEFAULT_PER_PAGE = 100
MAX_PER_PAGE = 200

REF_STYLES = ("apa", "vancouver", "gb7714")
DEFAULT_STYLES = ["apa", "vancouver", "gb7714"]

# ---- study_designs 分级映射（实测全集，见 references/study-designs.md）
#
# 实测来源（真实请求）：https://api.openalex.org/works?group_by=study_designs.id&per_page=200
# 返回 7 个 id（下表 count 为实测作品数）。**不得凭记忆编造 id**。
STUDY_DESIGN_LEVELS = [
    # (短 id, 证据档位 key, 档位中文名, 排序权重)
    ("systematic-review", "systematic_review_meta", "系统评价/Meta分析", 1),
    ("meta-analysis", "systematic_review_meta", "系统评价/Meta分析", 1),
    ("randomized-controlled-trial", "randomized_controlled_trial", "随机对照试验", 2),
    ("clinical-trial", "clinical_trial", "临床试验", 3),
    ("observational-study", "observational_study", "观察性研究", 4),
    ("case-report", "case_report", "病例报告", 5),
    ("study-protocol", "study_protocol", "研究方案", 6),
]

#: 短 id -> (档位 key, 中文名, 权重)。已知全集之外的 id 一律「未分级」+ stderr 告警。
DESIGN_MAP = {sid: (key, label, rank)
              for sid, key, label, rank in STUDY_DESIGN_LEVELS}

#: 档位 key -> 展示名（按权重排序，未分级垫底）
LEVEL_LABELS = {}
for _sid, _key, _label, _rank in STUDY_DESIGN_LEVELS:
    LEVEL_LABELS.setdefault(_key, (_label, _rank))
LEVEL_LABELS["ungraded"] = ("未分级", 99)
LEVEL_ORDER = [k for k, _ in sorted(LEVEL_LABELS.items(), key=lambda kv: kv[1][1])]

#: 强证据组（报告第 5 节的对照口径）：系统评价/Meta + RCT
STRONG_LEVELS = ("systematic_review_meta", "randomized_controlled_trial")

#: OpenAlex 官方引用句（O9：替换 arXiv 致谢语）
OPENALEX_CITATION = ("Priem, Piwowar & Orr (2022). OpenAlex: A fully-open index of "
                    "scholarly works, authors, venues, institutions, and concepts. "
                    "arXiv:2205.01833. https://doi.org/10.48550/arXiv.2205.01833")
OPENALEX_ATTRIBUTION = "数据来源：OpenAlex（CC0 许可），遵循其使用条款。"
CORPUS_NOTE = ("默认语料为 curated core（约 3.24 亿作品）；"
               "需扩展集请显式 --corpus all，本技能不静默切语料。")

#: P2-3：文本检索场景上游 `count` 的口径说明（真机 4 次探针测得）
#: 同一时间点上，超集查询的计数偶尔低于子集（实测差异约 ±12%），所以它是
#: **近似命中量**而不是精确集合基数；纯 filter 计数（如 publication_year:2023）
#: 未见此现象。措辞刻意保持平实：这是正常使用现象，不是故障。
COUNT_CAVEAT = ("这是上游给出的**近似命中量**（文本检索口径），用来看量级很合适；"
                "由于它的统计方式，同一时刻不同写法之间可能有百分之十几的浮动，"
                "请不要当作去重后的精确记录数。"
                "本次实际下载条数是精确值，以它为准。")

#: 报告十节（规格书 §6 承诺 15，节名逐字一致）
REPORT_SECTIONS = [
    "1. 运行概览", "2. 检索策略", "3. PRISMA 计数链", "4. 证据分级分布",
    "5. 强证据组与全体对照", "6. 证据误标与口径声明", "7. 结果清单",
    "8. 计量分析", "9. 额度台账", "10. 数据来源与致谢",
]

#: 报告第 6 节固定告警句（规格书 §6 承诺 23 / 24，逐字保留）
MISLABEL_NOTICE = (
    "OpenAlex 只对「有把握」的作品打研究设计标签，实测约漏标 3/10 的 RCT；"
    "且 `!rct` 这类过滤会把漏标项也算进去。因此「未标记不等于非 RCT」——"
    "未打标签的条目绝不能当作「不是随机对照试验」处理，只能按「未标记」对待。"
)
DESIGN_NOT_QUALITY = (
    "设计层级 ≠ 方法学质量。本技能只输出客观的研究设计层级信号，"
    "**不提供也不伪造任何质量评分**（Jadad / RoB / 影响因子 / 分区均不在范围内）。"
)


# ---------------------------------------------------------------- 异常


class UsageError(Exception):
    """用法 / 输入错误 -> 退出码 1。"""


class UpstreamError(Exception):
    """上游不可用 -> 退出码 2。"""


class BusinessError(Exception):
    """业务失败（0 命中 / 无候选 / 额度不足）-> 退出码 3。"""


class SearchAbort(Exception):
    """所有「翻页过程中中途中止」的**统一出口**（P1-2 / P1-3 的根因级修复）。

    v1.0.1 只把「额度中止」单独拎出来挂了 partial，网络异常、上游 5xx、超时、
    响应结构异常仍会从 `fetch_works` 里直接穿出去，把已经花掉额度取回来的页
    整批丢弃（实测：第 1 页成功 25 条，第 2 页 500，产物目录空空如也）。

    现在要求：**任何**中途中止都先变成 `SearchAbort` 并携带 `partial`，由唯一
    的一个出口统一落盘后再按 `exit_code` 放行 —— 不再逐个 except 去兜。

    exit_code 语义沿用规格书 §5：
      1 = 用法/输入，2 = 上游不可用，3 = 业务失败（额度不足）。
    """

    def __init__(self, message, partial, exit_code=EXIT_UPSTREAM,
                 kind="unexpected", cause=None):
        super().__init__(message)
        self.partial = partial
        self.exit_code = exit_code
        self.kind = kind
        self.cause = cause

    def as_error(self):
        """还原成本来该抛的那个异常，交给 `main()` 统一映射退出码。

        原始异常本身就是 UsageError / BusinessError / UpstreamError 时原样放行，
        以保住它的类型语义（例如 main() 靠是否含 429 决定打印「上游限流」还是
        「上游不可用」）。
        """
        if isinstance(self.cause, (UsageError, BusinessError, UpstreamError)):
            return self.cause
        if self.exit_code == EXIT_BUSINESS:
            return BusinessError(str(self))
        if self.exit_code == EXIT_USAGE:
            return UsageError(str(self))
        return UpstreamError(str(self))


class QuotaAbort(SearchAbort):
    """额度中止 -> 退出码 3。"""

    def __init__(self, message, partial):
        super().__init__(message, partial, exit_code=EXIT_BUSINESS, kind="quota")


# ---------------------------------------------------------------- 通用工具


def now_stamp():
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def utc_now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def norm_space(text):
    return " ".join((text or "").split())


def read_json(path):
    if os.path.isdir(path):
        # P2-7：路径确实存在、只是类型不对。说「文件不存在」会把人往错误方向带。
        raise UsageError(
            f"输入路径是**目录**而不是文件：{path}；"
            f"--in 需要指向一个 JSON 记录文件（如 records.json / graded.json）")
    if not os.path.isfile(path):
        raise UsageError(f"输入文件不存在：{path}")
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except json.JSONDecodeError as exc:
        raise UsageError(f"输入文件不是合法 JSON：{path} —— {exc}")
    except OSError as exc:
        raise UsageError(f"输入文件不可读：{path} —— {exc}")


def write_json(path, obj):
    d = os.path.dirname(os.path.abspath(path))
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")
    return path


def load_records(path):
    data = read_json(path)
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get("records"), list):
        return data["records"]
    raise UsageError(f"输入文件结构无法识别（需要记录数组）：{path}")


def decode_abstract(inv):
    """把 abstract_inverted_index 倒排结构还原为摘要文本（O8）。

    缺失 / 类型不对 / 为空一律返回空串，**绝不抛异常**（规格书 §6 承诺 6）。
    """
    if not isinstance(inv, dict) or not inv:
        return ""
    slots = {}
    for word, positions in inv.items():
        if not isinstance(positions, list):
            continue
        for p in positions:
            if isinstance(p, int) and p >= 0:
                slots[p] = word
    if not slots:
        return ""
    return norm_space(" ".join(slots[i] for i in sorted(slots)))


def short_design_id(full_id):
    """`https://openalex.org/study-designs/rct...` -> 短 id。"""
    s = str(full_id or "")
    return s.rstrip("/").rsplit("/", 1)[-1].lower()


def median(values):
    vs = sorted(v for v in values if isinstance(v, (int, float)))
    if not vs:
        return None
    n = len(vs)
    return vs[n // 2] if n % 2 else (vs[n // 2 - 1] + vs[n // 2]) / 2


def _authorship_names(authorships):
    out = []
    for a in (authorships or []):
        if not isinstance(a, dict):
            continue
        au = a.get("author") or {}
        name = au.get("display_name") if isinstance(au, dict) else None
        if name:
            out.append(norm_space(str(name)))
    return out


def _venue_name(primary_location):
    if not isinstance(primary_location, dict):
        return ""
    src = primary_location.get("source")
    if isinstance(src, dict):
        return norm_space(str(src.get("display_name") or ""))
    return ""


def norm_doi(doi):
    if not doi:
        return ""
    return re.sub(r"^(?:https?://)?(?:dx\.)?doi\.org/", "", str(doi).strip(),
                  flags=re.I).strip().rstrip(".")


def redact_url(url):
    """把 URL 里的敏感参数（api_key / mailto）替换掉，供日志与留存使用。"""
    try:
        parts = urllib.parse.urlparse(url)
        q = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        safe = [(k, "REDACTED" if k.lower() in ("api_key", "api-key", "mailto") else v)
                for k, v in q]
        return urllib.parse.urlunparse(parts._replace(
            query=urllib.parse.urlencode(safe)))
    except Exception:
        return url


# ---------------------------------------------------------------- UI


class UI:
    """--json 时人类可读信息一律转 stderr，stdout 只留一行 JSON。"""

    def __init__(self, as_json):
        self.as_json = bool(as_json)
        self.messages = []

    def info(self, msg):
        if self.as_json:
            self.messages.append(msg)
            print(msg, file=sys.stderr)
        else:
            print(msg)

    def progress(self, msg):
        self.messages.append(msg)
        print(msg, file=sys.stderr)

    def note(self, msg):
        """结构化表格：恒 stderr，不加「警告|」前缀。"""
        print(msg, file=sys.stderr)

    def warn(self, msg):
        self.messages.append("警告|" + msg)
        print("警告|" + msg, file=sys.stderr)

    def emit(self, obj):
        print(json.dumps(obj, ensure_ascii=False))


# ---------------------------------------------------------------- 节流 / 额度台账 / HTTP

_THROTTLE = {"interval": DEFAULT_MIN_INTERVAL, "last": 0.0}


def set_min_interval(seconds):
    _THROTTLE["interval"] = max(0.0, float(seconds))


def throttle_sleep():
    wait = _THROTTLE["interval"] - (time.time() - _THROTTLE["last"])
    if wait > 0:
        time.sleep(wait)


class QuotaLedger:
    """额度台账（O2）：按次记请求数与估算消耗，并留存真实响应头。"""

    def __init__(self):
        self.requests = 0            # 本轮真实 HTTP 请求数（缓存命中不计）
        self.cost_usd = 0.0          # 估算消耗
        self.rate_limit = {}         # 最近一次真实响应头的额度信息
        self.rate_limit_source = None
        self.events = []

    def add_request(self, price, url):
        self.requests += 1
        self.cost_usd += float(price or 0.0)
        self.events.append({"url": redact_url(url), "price_usd": price})

    def update_headers(self, headers, from_cache=False):
        rl = {}
        for key, cast in (("X-RateLimit-Limit", int), ("X-RateLimit-Remaining", int),
                          ("X-RateLimit-Limit-USD", float),
                          ("X-RateLimit-Remaining-USD", float),
                          ("X-RateLimit-Reset", int)):
            v = headers.get(key)
            if v is None:
                continue
            try:
                rl[key.replace("X-RateLimit-", "").lower()] = cast(v)
            except (TypeError, ValueError):
                continue
        if not rl:
            return
        self.rate_limit = rl
        self.rate_limit_source = "cache" if from_cache else "network"
        reset = rl.get("reset")
        if isinstance(reset, int):
            h, rem = divmod(max(0, reset), 3600)
            m, s = divmod(rem, 60)
            rl["reset_in"] = f"{h}小时{m}分{s}秒"
            rl["reset_at_local"] = (datetime.now() + timedelta(seconds=reset)
                                    ).strftime("%Y-%m-%d %H:%M:%S")

    def exhausted(self):
        ru = self.rate_limit.get("remaining-usd")
        rr = self.rate_limit.get("remaining")
        if ru is not None and ru <= 0:
            return True
        if rr is not None and rr <= 0:
            return True
        return False

    def affordable(self, price):
        """余额够不够发**下一次**请求（P2-4）。

        v1.0.0 只在余额 <= 0 时拦；实测出现过余额 $0.0005（5 credits）仍继续发
        search 请求（单次 10 credits / $0.001），被上游连拒几十次的情况。
        这里同时比 USD 与 credits：credits 维度以 `price / PRICE_LIST` 折算
        （list=1 credit、search=10 credits，与实测响应头一致）。
        """
        ru = self.rate_limit.get("remaining-usd")
        rr = self.rate_limit.get("remaining")
        price = float(price or 0.0)
        need_credits = max(1, int(round(price / PRICE_LIST))) if price else 1
        if ru is not None and ru < price - 1e-12:
            return False, (f"剩余额度 {ru} USD < 本次单价 {price} USD")
        if rr is not None and rr < need_credits:
            return False, (f"剩余请求数 {rr} < 本次所需 {need_credits} "
                           f"（单次 {price} USD）")
        return True, ""

    def to_dict(self):
        return {
            "generated_on": utc_now_iso(),
            "requests": self.requests,
            "estimated_cost_usd": round(self.cost_usd, 6),
            "unit_prices_usd": {"list": PRICE_LIST, "search": PRICE_SEARCH,
                                "rerank": PRICE_RERANK, "autocomplete/single": PRICE_FREE},
            "rate_limit": self.rate_limit or None,
            "rate_limit_source": self.rate_limit_source,
            "note": ("requests 只统计真实 HTTP 请求；命中本地缓存的请求不计入。"
                     "rate_limit 取自上游 X-RateLimit-* 响应头。"),
        }


def classify_price(params):
    """按参数判定单价：含 search 或 .search 过滤按 search 价，否则按 list 价。"""
    for k, v in params:
        if k == "search" and v:
            return PRICE_SEARCH
        if k == "filter" and ".search" in str(v):
            return PRICE_SEARCH
    return PRICE_LIST


def quota_gate(ledger, need_more, force, ui, where="", price=None):
    """额度门禁（规格书 §6 承诺 13）：额度耗尽时提前告警并中止（退出码 3）。

    `price` 给出后额外做「余额 < 单次单价」的前置拦截（P2-4）：
    余额不足一次请求时不发，避免连续被上游 429 拒绝还白白算进请求数。
    """
    if price is not None and ledger.rate_limit and not ledger.exhausted():
        ok, why = ledger.affordable(price)
        if not ok:
            rl = ledger.rate_limit
            msg = (f"额度不足（余额低于单次请求单价）：{why}；上游响应头 "
                   f"remaining_usd={rl.get('remaining-usd')} / "
                   f"remaining={rl.get('remaining')}；重置倒计时 "
                   f"{rl.get('reset_in', '未知')}。已中止后续请求"
                   f"{('（' + where + '）') if where else ''}。"
                   f"确需继续请加 --force（自担超额风险）。")
            if force:
                ui.warn("余额已低于单次请求单价，但已指定 --force，按要求继续（自担风险）。")
            elif need_more:
                raise BusinessError(msg)
            else:
                ui.warn(msg + "（本次所需条数已取完，不再发起新请求。）")
                return
    if not ledger.exhausted():
        return
    rl = ledger.rate_limit
    msg = (f"额度不足：上游响应头剩余额度 remaining_usd={rl.get('remaining-usd')} / "
           f"remaining={rl.get('remaining')}（limit_usd={rl.get('limit-usd')}）；"
           f"重置倒计时 {rl.get('reset_in', '未知')}。"
           f"已中止后续请求{('（' + where + '）') if where else ''}。"
           f"确需继续请加 --force（自担超额风险）。")
    if force:
        ui.warn("额度已耗尽，但已指定 --force，按要求继续发起请求（自担风险）。")
        return
    if need_more:
        raise BusinessError(msg)
    ui.warn(msg + "（本次所需条数已取完，不再发起新请求。）")


def http_json(url, ledger, ui, timeout=60, verbose=False, force=False):
    """真实 HTTP GET + JSON 解析，带指数退避与尝试汇总。

    返回 `(payload, headers)`。失败（含非预期结构）抛 UpstreamError —— 绝不静默降级。
    """
    attempts = []
    for attempt, backoff in enumerate((0,) + RETRY_BACKOFFS):
        if attempt:
            time.sleep(backoff)
        throttle_sleep()
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        req = urllib.request.Request(url, headers=headers)
        try:
            _THROTTLE["last"] = time.time()
            with urllib.request.urlopen(
                    req, timeout=timeout,
                    context=ssl.create_default_context()) as resp:
                raw = resp.read()
                hdrs = {}
                for k, v in resp.headers.items():
                    hdrs[k] = v
                if verbose:
                    ui.progress(f"HTTP {resp.status} {redact_url(url)}")
                if resp.status != 200:
                    if resp.status in RETRY_STATUS:
                        attempts.append(f"第{attempt + 1}次：HTTP {resp.status}")
                        continue
                    raise UpstreamError(
                        f"上游返回 HTTP {resp.status}：{redact_url(url)} —— "
                        f"{(raw or b'')[:200]!r}")
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    attempts.append(f"第{attempt + 1}次：响应不是合法 JSON（{exc}）")
                    continue
                return payload, hdrs
        except urllib.error.HTTPError as exc:
            if exc.code in RETRY_STATUS:
                attempts.append(f"第{attempt + 1}次：HTTP {exc.code}")
                continue
            body = ""
            try:
                body = exc.read().decode("utf-8", "replace")[:300]
            except Exception:
                pass
            raise UpstreamError(f"上游返回 HTTP {exc.code}：{redact_url(url)} —— {body}")
        except ssl.SSLError as exc:
            raise UpstreamError(f"TLS 证书校验失败：{exc}；本技能不绕过证书校验。")
        except urllib.error.URLError as exc:
            attempts.append(f"第{attempt + 1}次：{exc.reason}")
        except OSError as exc:
            attempts.append(f"第{attempt + 1}次：{exc}")
        except Exception as exc:                                  # noqa: BLE001
            attempts.append(f"第{attempt + 1}次：{type(exc).__name__}: {exc}")

    detail = "；".join(attempts) if attempts else "无可用尝试记录"
    raise UpstreamError(
        f"上游不可用（共 {len(attempts)} 次尝试，退避 {list(RETRY_BACKOFFS)}）："
        f"{redact_url(url)} —— {detail}")


# ---------------------------------------------------------------- 缓存


def cache_get(url, cache_dir, ttl):
    if not cache_dir:
        return None
    path = os.path.join(cache_dir, hashlib.sha1(url.encode("utf-8")).hexdigest() + ".json")
    if not os.path.isfile(path):
        return None, None
    age = time.time() - os.path.getmtime(path)
    if ttl >= 0 and age > ttl:
        return None, None
    try:
        with open(path, "r", encoding="utf-8") as f:
            env = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None, None
    if not isinstance(env, dict) or "payload" not in env:
        return None, None
    return env.get("payload"), env.get("headers") or {}, {
        "origin": "cache", "cache_path": path,
        "written_at": datetime.fromtimestamp(
            os.path.getmtime(path), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "age_seconds": round(max(0.0, age), 1)}


def cache_put(url, cache_dir, payload, headers):
    if not cache_dir:
        return
    path = os.path.join(cache_dir, hashlib.sha1(url.encode("utf-8")).hexdigest() + ".json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    write_json(path, {"url": redact_url(url), "written_at": utc_now_iso(),
                      "payload": payload, "headers": headers})


class Fetcher:
    """统一取数入口：缓存 / 真实网络。真实请求计数只在这里 ++。"""

    def __init__(self, ctx):
        self.ctx = ctx

    def get(self, path, params, price=None, revalidate=False):
        ctx = self.ctx
        url = ctx.api_base.rstrip("/") + path + "?" + urllib.parse.urlencode(params)
        safe = redact_url(url)
        price = classify_price(params) if price is None else price
        ttl = CACHE_TTL_DEFAULT if ctx.cache_ttl is None else float(ctx.cache_ttl)
        if ctx.use_cache and not revalidate:
            hit = cache_get(url, ctx.cache_dir, ttl)
            if hit is not None and hit[0] is not None:
                payload, headers, origin = hit
                origin["url"] = safe
                if ctx.verbose:
                    ctx.ui.progress(f"缓存命中 {safe}")
                return payload, headers, origin
        ctx.ledger.add_request(price, url)
        payload, headers = http_json(url, ctx.ledger, ctx.ui,
                                     verbose=ctx.verbose, force=ctx.force)
        if ctx.use_cache:
            cache_put(url, ctx.cache_dir, payload, headers)
        return payload, headers, {"origin": "network", "cache_path": None,
                                  "written_at": utc_now_iso(), "age_seconds": 0.0,
                                  "url": safe}


# ---------------------------------------------------------------- OQL 编译层（O4）

#: 允许的字段前缀 -> OpenAlex filter 键。不在表内的前缀一律报用法错误（不把垃圾发给上游）。
OQL_FIELDS = {
    "publication_year": "publication_year", "year": "publication_year",
    "publication_date": "publication_date", "date": "publication_date",
    "type": "type",
    "study_designs.id": "study_designs.id", "design": "study_designs.id",
    "title": "title.search", "title.search": "title.search",
    "doi": "doi",
    "author.id": "authorships.author.id", "authors.id": "authorships.author.id",
    "institution.id": "authorships.institutions.id",
    "institutions.id": "authorships.institutions.id",
    "source.id": "primary_location.source.id",
    "topic.id": "topics.id", "funder.id": "funders.id",
    "country": "authorships.countries",
    "is_retracted": "is_retracted", "is_oa": "open_access.is_oa",
    "cited_by_count": "cited_by_count",
}

_TOKEN_RE = re.compile(
    r'(?P<lparen>\()|(?P<rparen>\))|(?P<op>\b(?:AND|OR|NOT)\b)|'
    r'(?P<phrase>"[^"]*")|(?P<field>[A-Za-z_][A-Za-z0-9_.]*:)|(?P<word>[^\s()]+)',
    re.IGNORECASE)


def tokenize_oql(text):
    tokens = []
    for m in _TOKEN_RE.finditer(text or ""):
        kind = m.lastgroup
        val = m.group()
        if kind == "op":
            tokens.append(("op", val.upper()))
        elif kind == "field":
            tokens.append(("field", val[:-1]))
        elif kind == "phrase":
            # 引号**必须保留**：上游原生支持短语检索，剥掉引号会把
            # `"weight loss"` 悄悄降级成 `weight loss`（实测命中数放大 1.73 倍）。
            tokens.append(("term", val))
        elif kind == "word":
            tokens.append(("term", val))
        elif kind == "lparen":
            tokens.append(("(", "("))
        elif kind == "rparen":
            tokens.append((")", ")"))
    # field 与其后的词合并为一个 field 项
    merged = []
    i = 0
    while i < len(tokens):
        k, v = tokens[i]
        if k == "field" and i + 1 < len(tokens) and tokens[i + 1][0] in ("term",):
            merged.append(("pair", (v, tokens[i + 1][1])))
            i += 2
            continue
        merged.append((k, v))
        i += 1
    return merged


class _Node:
    def __init__(self, kind, children=None, value=None, field=None, implicit=False):
        self.kind = kind          # and / or / not / term / pair
        self.children = children or []
        self.value = value
        self.field = field
        # implicit=True 表示「相邻词之间的隐式 AND」；渲染时还原为一个空格，
        # 而不是显式 AND —— 原样透传要求尽量还原用户写下的形态。
        self.implicit = implicit


def _parse_oql(tokens):
    pos = [0]

    def peek():
        return tokens[pos[0]] if pos[0] < len(tokens) else (None, None)

    def take():
        t = peek()
        pos[0] += 1
        return t

    def parse_or():
        node = parse_and()
        while peek()[0] == "op" and peek()[1] == "OR":
            take()
            node = _Node("or", [node, parse_and()])
        return node

    def parse_and():
        node = parse_unary()
        while True:
            k, v = peek()
            if k == "op" and v == "AND":
                take()
                node = _Node("and", [node, parse_unary()])
            elif k == "op" and v == "NOT":
                # 上游原生支持 `A NOT B`（实测 200，命中数小于 A 的基线），
                # 因此 NOT 是**参与检索**的，不是被丢弃的分支。
                node = _Node("and", [node, parse_unary()])
            elif k == "(" or k == "term" or k == "pair":
                # 隐式 AND（相邻词）——标记出来，渲染时还原成空格
                node = _Node("and", [node, parse_unary()], implicit=True)
            else:
                break
        return node

    def parse_unary():
        k, v = peek()
        if k == "op" and v == "NOT":
            take()
            return _Node("not", [parse_unary()])
        if k == "op" and v == "AND":
            take()
            return parse_unary()
        if k == "(":
            take()
            node = parse_or()
            if peek()[0] == ")":
                take()
            return node
        if k == "pair":
            take()
            return _Node("pair", value=v[1], field=v[0])
        if k == "term":
            take()
            return _Node("term", value=v)
        return _Node("term", value="")

    node = parse_or()
    return node, pos[0]


#: NOT 修饰字段条件的统一报错文案（filter 层没有等价表达，绝不静默丢弃）
_NOT_FILTER_HELP = (
    "OQL 中的 `NOT {cond}` 无法编译：OpenAlex 的 filter 层不支持对字段条件取反。"
    "请改成同义的正向条件（如年份区间改用 --year），或把该条件放到文本层；"
    "本技能绝不静默丢弃它，以免改变你的检索式。")


def _pairs_in(node):
    """子树内所有 field:value 节点（用于判定「不可下推」的场景）。"""
    out = []
    if node.kind == "pair":
        out.append(node)
    for c in node.children:
        out.extend(_pairs_in(c))
    return out


def _or_group_pairs(node):
    """若 node 是「同一字段多值的纯 OR 组」返回 (field, [values])；否则 None。

    `publication_year:2020 OR publication_year:2023` 可以等价编译成
    `filter=publication_year:2020|2023`；一旦 OR 组里混了文本项就不能这么干。
    """
    if node.kind == "pair":
        return (node.field, [node.value])
    if node.kind == "or":
        groups = [_or_group_pairs(c) for c in node.children]
        if any(g is None for g in groups):
            return None
        fields = {g[0].lower() for g in groups}
        if len(fields) != 1:
            return None
        return (groups[0][0], [v for g in groups for v in g[1]])
    return None


def _pair_to_filter(pair):
    key = OQL_FIELDS.get(pair.field.lower())
    if key is None:
        raise UsageError(
            f"OQL 字段前缀 `{pair.field}` 不在本版白名单内；可用："
            f"{', '.join(sorted(OQL_FIELDS))}")
    return f"{key}:{pair.value}"


def _extract_filters(node, filters, under_not=False):
    """把可等价下推到 `filter` 的 field:value 抽走，返回**残余文本节点**（或 None）。

    只抽两类：
      1. 位于顶层 AND 链上的字段条件（filter 与 search 之间本就是 AND，等价）
      2. 同一字段多值的纯 OR 组（等价于 filter 的 `|`）

    其余（NOT 修饰的字段条件、与文本项混在同一 OR 组里的字段条件）一律报
    用法错误退出码 1 —— 它们无法等价表达，静默丢弃等于篡改检索式。
    """
    if node.kind == "pair":
        if under_not:
            raise UsageError(_NOT_FILTER_HELP.format(cond=f"{node.field}:{node.value}"))
        filters.append(_pair_to_filter(node))
        return None
    if node.kind == "term":
        return node
    if node.kind == "not":
        bad = _pairs_in(node)
        if bad:
            raise UsageError(_NOT_FILTER_HELP.format(
                cond=f"{bad[0].field}:{bad[0].value}"))
        return node
    if node.kind == "or":
        grp = _or_group_pairs(node)
        if grp is not None and not under_not:
            key = OQL_FIELDS.get(grp[0].lower())
            if key is None:
                raise UsageError(
                    f"OQL 字段前缀 `{grp[0]}` 不在本版白名单内；可用："
                    f"{', '.join(sorted(OQL_FIELDS))}")
            filters.append(key + ":" + "|".join(grp[1]))
            return None
        bad = _pairs_in(node)
        if bad:
            raise UsageError(
                f"OQL 中的字段条件 `{bad[0].field}:{bad[0].value}` 位于 OR 分支内，"
                f"且该 OR 分支不是「同一字段的多值」，`filter` 无法等价表达"
                f"（filter 与 search 之间是 AND 关系）。请改写为顶层 AND 条件，"
                f"或改用 --filter 单独传入；本技能绝不静默改检索式。")
        return node
    # and
    kept = []
    for c in node.children:
        sub = _extract_filters(c, filters, under_not)
        if sub is not None:
            kept.append(sub)
    if not kept:
        return None
    if len(kept) == 1:
        return kept[0]
    return _Node("and", kept, implicit=node.implicit)


#: 运算符优先级（NOT > AND > OR），仅用于渲染时决定补不补括号
_OQL_PREC = {"or": 1, "and": 2, "not": 3}


def render_oql(node, parent_prec=0):
    """把文本子树**原样**渲染回 OQL 串。

    AND / OR / NOT / 括号 / 引号短语全部保留 —— 这是 P0-1 / P1-1 / P1-4 的
    根因修复点：v1.0.0 会把布尔结构「拆解重组」成 search + title.search 过滤器，
    实测把 `semaglutide AND ("weight loss" OR obesity)` 编译成了纯 OR，
    命中集放大 15.5 倍、遗漏 64.8%。
    """
    if node is None:
        return ""
    if node.kind == "term":
        return node.value
    if node.kind == "pair":
        return f"{node.field}:{node.value}"
    if node.kind == "not":
        return "NOT " + render_oql(node.children[0], _OQL_PREC["not"])
    prec = _OQL_PREC[node.kind]
    if node.kind == "and":
        # `A NOT B` 还原成用户写下的形态（而不是 `A AND NOT B`）—— 上游实测可工作的
        # 是 `semaglutide NOT mice`（HTTP 200），`AND NOT` 的解析结果未经验证，
        # 不拿未验证的形式去冒险。
        parts = [render_oql(node.children[0], prec)]
        for c in node.children[1:]:
            if c.kind == "not":
                parts.append(" NOT " + render_oql(c.children[0], _OQL_PREC["not"]))
            else:
                parts.append((" " if node.implicit else " AND ")
                             + render_oql(c, prec))
        inner = "".join(parts)
    else:
        inner = " OR ".join(render_oql(c, prec) for c in node.children)
    return "(" + inner + ")" if parent_prec > prec else inner


def compile_oql(oql):
    """OQL 布尔表达式 -> OpenAlex 经典语法（search + filter）。

    编译原则（v1.0.1 起由「拆解重组」改为**原样透传**，实测依据见
    `references/search-strategy.md` 第 1 节）：

      * 文本子树（AND / OR / NOT / 括号 / 引号短语）**整段原样**送进 `search`。
        上游原生解析这些布尔结构：实测 `search=semaglutide AND (obesity OR
        "weight loss")` 返回 HTTP 200，`meta.x_query.oql` 原样回显嵌套结构
        `get works where full text has (semaglutide AND (stemmed "weight loss" OR obesity))`。
      * 顶层 AND 位置的 `field:value` -> 并入 `filter`（白名单外报用法错误）。
      * 同一字段的多值 OR -> 合并为 `filter=<key>:v1|v2`（OpenAlex 的 `|` 即 OR）。
      * 其余位置的 `field:value`（被 NOT 修饰、或与文本项混在同一 OR 组）
        -> **报用法错误退出码 1**，绝不静默丢弃、绝不降级。
    """
    tokens = tokenize_oql(oql)
    if not tokens:
        raise UsageError("OQL 为空：请给出检索词或 field:value 条件")
    # 括号不配对会让 `(a AND b` 被静默解析成 `a AND b` —— 用户的检索式被偷偷改小。
    # 先按 token 数一遍，不平衡直接报用法错误（退出码 1），不做乐观修补。
    n_open = sum(1 for k, v in tokens if k == "(")
    n_close = sum(1 for k, v in tokens if k == ")")
    if n_open != n_close:
        raise UsageError(f"OQL 括号不配对：左括号 {n_open} 个、右括号 {n_close} 个；"
                         f"请检查后重跑（本技能不做乐观修补，以免静默改变检索式）")
    ast, consumed = _parse_oql(tokens)
    if consumed < len(tokens):
        # 解析剩余片段 = 用户的检索式被偷偷改小。宁可报错也不静默丢弃。
        leftover = " ".join(f"{k}:{v}" if k == "pair" else str(v)
                            for k, v in tokens[consumed:])
        raise UsageError(f"OQL 解析失败：无法处理的片段 `{leftover}`；"
                         f"请检查括号是否配对、布尔运算符是否用在大写的 AND / OR / NOT 上")
    filters = []
    text_node = _extract_filters(ast, filters)
    search_str = render_oql(text_node)
    if not search_str and not filters:
        raise UsageError("OQL 编译后既没有文本检索词也没有过滤条件：请检查输入")
    return {"search": search_str, "filter": ",".join(filters),
            "warnings": [], "oql": oql}


def compile_query(oql=None, search=None, filter_str=None):
    """统一编译入口：--oql 与（--search/--filter）二选一，互斥。"""
    if oql and (search or filter_str):
        raise UsageError("--oql 与 --search/--filter 互斥，请二选一")
    if not oql and not search and not filter_str:
        raise UsageError("缺少检索式：请给出 --oql，或 --search / --filter 至少一个")
    if oql:
        return compile_oql(oql)
    return {"search": norm_space(search or ""), "filter": norm_space(filter_str or ""),
            "warnings": [], "oql": ""}


def oql_from_classic(search_str, filter_str):
    """经典语法 -> 等价 OQL 串（A5 双语法互转，纯本地转换，不联网）。"""
    parts = []
    if search_str:
        parts.append(" AND ".join(f'"{t}"' if " " in t else t
                                  for t in str(search_str).split()))
    for clause in [c for c in str(filter_str or "").split(",") if c]:
        if ":" in clause:
            k, v = clause.split(":", 1)
            v = v.replace("|", " OR ")
            parts.append(f"{k}:({v})" if " OR " in v else f"{k}:{v}")
    return " AND ".join(parts)


# ---------------------------------------------------------------- 检索参数与记录映射


def validate_sort(sort):
    if not sort:
        return ""
    if not re.match(r"^[a-z0-9_.]+:(asc|desc)$", sort):
        raise UsageError(f"--sort 形如 `cited_by_count:desc`，收到 `{sort}`")
    return sort


def validate_year(year):
    if not year:
        return ""
    if not re.match(r"^\d{4}(-\d{4})?$", str(year)):
        raise UsageError(f"--year 形如 2020 或 2020-2025，收到 `{year}`")
    return str(year)


def build_filter(compiled, args):
    clauses = [c for c in str(compiled.get("filter") or "").split(",") if c]
    year = validate_year(getattr(args, "year", None))
    if year:
        clauses.append(f"publication_year:{year}")
    if getattr(args, "type", None):
        clauses.append(f"type:{args.type}")
    if getattr(args, "exclude_retracted", False):
        clauses.append("is_retracted:false")
    return ",".join(clauses)


def work_to_record(w, url, origin, corpus, compiled, sort, downloaded_hint=0):
    """上游 work -> 本技能记录（字段集见 RECORD_FIELDS）。"""
    rec = {
        "id": w.get("id") or "",
        "doi": (w.get("doi") or ""),
        "title": norm_space(str(w.get("title") or "")),
        "publication_year": w.get("publication_year"),
        "publication_date": w.get("publication_date") or "",
        "type": w.get("type") or "",
        "cited_by_count": w.get("cited_by_count") or 0,
        "study_designs": w.get("study_designs") or [],
        "authorships": w.get("authorships") or [],
        "primary_location": w.get("primary_location") or {},
        "open_access": w.get("open_access") or {},
        "is_retracted": bool(w.get("is_retracted")),
        "abstract": decode_abstract(w.get("abstract_inverted_index")),
        "referenced_works": w.get("referenced_works") or [],
        "related_works": w.get("related_works") or [],
        "fwci": w.get("fwci"),
        "citation_normalized_percentile": w.get("citation_normalized_percentile"),
        "fetch_origin": origin.get("origin", "network"),
        "retrieved_at": origin.get("written_at") or utc_now_iso(),
    }
    rec["authors"] = _authorship_names(rec["authorships"])
    rec["venue"] = _venue_name(rec["primary_location"])
    rec["lands_url"] = (rec["primary_location"] or {}).get("landing_page_url") or ""
    rec["source_url"] = redact_url(url)
    rec["source_search"] = compiled.get("search", "")
    rec["source_filter"] = compiled.get("filter", "")
    rec["source_oql"] = compiled.get("oql", "") or oql_from_classic(
        compiled.get("search", ""), compiled.get("filter", ""))
    rec["source_sort"] = sort
    rec["corpus"] = corpus
    rec["downloaded_count"] = downloaded_hint
    rec["total_results"] = None
    rec["status"] = ""
    rec["exclude_reason"] = ""
    return rec


def parse_works_payload(payload, url):
    """校验并抽取 (total, results, next_cursor, canonical_oql)。结构异常一律 UpstreamError。"""
    if not isinstance(payload, dict):
        raise UpstreamError(f"上游响应不是 JSON 对象：{redact_url(url)}")
    meta = payload.get("meta")
    if not isinstance(meta, dict):
        raise UpstreamError(f"上游响应缺少 meta 对象（非预期结构）：{redact_url(url)}")
    results = payload.get("results")
    if not isinstance(results, list):
        raise UpstreamError(
            f"上游响应 results 不是数组（非预期结构，类型为 "
            f"{type(results).__name__}）：{redact_url(url)}")
    try:
        total = int(meta.get("count"))
    except (TypeError, ValueError):
        total = len(results)
    xq = meta.get("x_query")
    canonical = xq.get("oql") if isinstance(xq, dict) else None
    if isinstance(canonical, str):
        # 上游的规范 OQL 可能含换行；进 markdown 表格前必须压平，否则表格被截断
        canonical = norm_space(canonical)
    return total, results, meta.get("next_cursor"), canonical


# ---------------------------------------------------------------- search


def source_consistency_report(records, current_oql):
    """P0-2：用**既有字段** `source_oql` 做同源校验（不新增任何数据结构）。

    返回 dict：`total` / `verifiable` / `mismatch` / `missing_source_oql` /
    `mismatch_samples` / `consistent`。

    用途：0 命中或中途中止时，上一轮留在 out-dir 里的 `records.json` 若与本次
    检索式不同源，就是**拼装件**——混进报告会给出完全错误的结果集。
    """
    total = len(records or [])
    mismatch = 0
    missing = 0
    samples = []
    for r in records or []:
        if not isinstance(r, dict):
            continue
        src = r.get("source_oql")
        if not src:
            missing += 1
            continue
        if src != current_oql:
            mismatch += 1
            if len(samples) < 3:
                samples.append(src)
    return {"total": total, "verifiable": total - missing,
            "mismatch": mismatch, "missing_source_oql": missing,
            "mismatch_samples": samples, "consistent": mismatch == 0}


def persist_search_outputs(out_dir, records, strategy, ledger, aborted=None,
                          abort_kind=None, write_records=True):
    """落盘 `records.json` / `strategy.json` / `quota.json`（P1-3 / P1-2 的落点）。

    **任何**中途中止都必须经过这里：已经花掉额度取回来的页不能白丢。

    `write_records=False` 用于「一条都没取到」的中止 —— 失败的运行不该用空数组
    冲掉上一次成功的结果，此时只写 strategy / quota 留下失败痕迹。
    """
    os.makedirs(out_dir, exist_ok=True)
    st = dict(strategy)
    if aborted:
        st["aborted"] = True
        st["abort_reason"] = aborted
        if abort_kind:
            st["abort_kind"] = abort_kind
    paths = [write_json(os.path.join(out_dir, "strategy.json"), st)]
    if write_records:
        paths.append(write_json(os.path.join(out_dir, "records.json"), records))
    paths.append(write_json(os.path.join(out_dir, "quota.json"), ledger.to_dict()))
    return paths


def abort_strategy(compiled, args, ctx, partial_state):
    """为中途中止凑一份**完整**的 strategy（字段与正常路径保持一致）。"""
    filt = build_filter(compiled, args)
    current_oql = compiled.get("oql") or oql_from_classic(
        compiled.get("search", ""), filt)
    per_page = max(1, min(MAX_PER_PAGE, int(getattr(args, "per_page",
                                                    DEFAULT_PER_PAGE)
                                            or DEFAULT_PER_PAGE)))
    origins = partial_state.get("origins") or []
    records = partial_state.get("records") or []
    total = partial_state.get("total")
    from_cache = [o for o in origins if o.get("origin") == "cache"]
    return {
        "command": "search", "generated_on": utc_now_iso(),
        "oql": current_oql,
        "oql_canonical": partial_state.get("canonical"),
        "search": compiled.get("search", ""), "filter": filt,
        "sort": validate_sort(getattr(args, "sort", "")),
        "per_page": per_page, "max": getattr(args, "max", 0),
        "corpus": getattr(args, "corpus", "core"), "corpus_note": CORPUS_NOTE,
        "year": validate_year(getattr(args, "year", "")) or None,
        "type": getattr(args, "type", None),
        "exclude_retracted": bool(getattr(args, "exclude_retracted", False)),
        "endpoint": ctx.api_base.rstrip("/") + WORKS_PATH,
        "warnings": compiled.get("warnings", []),
        "fetch_origin": (origins[0].get("origin") if origins else None),
        "pages": len(origins), "cached_pages": len(from_cache),
        "total_results": total if total is not None else 0,
        "downloaded": len(records),
        "truncated": bool(total and len(records) < total),
        # P2-3：让 downstream（报告 / 人工复核）也能拿到这条口径说明
        "count_caveat": (COUNT_CAVEAT if (compiled.get("search")
                                          or ".search" in filt) else ""),
    }


#: 中止类型 -> 人类可读标签
_ABORT_LABELS = {"quota": "额度中止", "network": "网络 / 上游异常",
                 "unexpected": "中途中止"}


def fetch_works_guarded(compiled, args, ctx, revalidate=False, collect=None):
    """翻页取数的**唯一外层入口**（P1-2 的根因级修复）。

    任何中途中止 —— 额度耗尽、网络异常、上游 5xx、超时、响应结构异常 —— 都在这
    一个地方落盘，然后按原有退出码语义放行。`search` / `watch` 两个入口共用它，
    不需要各自 except 去兜「第 N 页失败」这件事。
    """
    ui = ctx.ui
    out_dir = args.out_dir
    try:
        return fetch_works(compiled, args, ctx, revalidate=revalidate,
                           collect=collect)
    except SearchAbort as exc:
        p = exc.partial or _EMPTY_PARTIAL
        records = p.get("records") or []
        strategy = abort_strategy(compiled, args, ctx, p)
        # 先看一眼「被覆盖前」有没有上一轮遗留，晚一步就读不到了吗——必须抢在落盘前读
        stale = stale_records_note(out_dir, strategy["oql"])
        # 取到 N 条 -> 覆盖写本项目当次的结果；一条都没取到 -> **不**用空数组去冲掉
        # 上一次成功的结果（失败的运行不该销毁旧数据），只留 strategy / quota 的失败痕迹。
        files = persist_search_outputs(out_dir, records, strategy, ctx.ledger,
                                       aborted=str(exc), abort_kind=exc.kind,
                                       write_records=bool(records))
        kept = "" if records else (
            f"；本轮**一条都没取到**，已**保留**原有的 records.json（不覆盖），"
            f"strategy.json / quota.json 记录了这次失败")
        ui.warn(f"{_ABORT_LABELS.get(exc.kind, _ABORT_LABELS['unexpected'])}："
                f"第 {len(p.get('origins') or []) + 1} 页请求失败。"
                f"本轮**已经取到的 {len(records)} 条**已落盘（"
                + "、".join(os.path.basename(f) for f in files)
                + f"），strategy.json 标记 `aborted=true` / "
                  f"`abort_kind={exc.kind}`，后续 `report` 会写明这是一次中止后的"
                  f"**不完整结果集**；不会白花这次额度" + kept + "。")
        if stale:
            ui.warn(stale)
        ui.warn(f"中止原因：{str(exc)}")
        if records:
            gp = os.path.join(out_dir, "graded.json")
            if os.path.isfile(gp):
                os.remove(gp)
                ui.warn("已删除上一轮遗留的 graded.json：它由旧 records.json 派生，"
                        "留着会把旧结果当成本轮结果写进报告。")
        raise exc.as_error()


def read_out_json(out_dir, name):
    """读 out-dir 里的既有产物（读不到就 None，不抛 —— 缺文件不是错误，只是不适用）。"""
    p = os.path.join(out_dir, name)
    if not os.path.isfile(p):
        return None
    try:
        return read_json(p)
    except UsageError:
        return None


def _batch_metric(records, key):
    vals = [r.get(key) for r in (records or []) if isinstance(r, dict)
            and isinstance(r.get(key), int)]
    return max(vals) if vals else None


def assert_consumable(records, strategy, ui, in_path="", base_records=None,
                      command="report"):
    """**消费前置校验** —— `grade` / `export` / `report` 三个入口统一先过这道闸。

    这是「数据同源」故障类的**根因级**收口：第 1 轮 P0-2 发生在 `search` 写入侧、
    第 2 轮 P1-1 发生在读取侧、第 2 轮 P2-1 发生在失败回退侧 —— 三处一度各有
    各的补丁。现在三个消费入口共用这一处判定，不再按入口分别加 if。

    三个维度：
      ① 来源一致性：记录的 `source_oql` vs `strategy.json` 登记的 `oql`
      ② 新鲜度 / 配套性：这批记录是不是**这份 strategy** 描述的那次运行取回来的
         （看 `downloaded` / `total_results` 是否对得上、`aborted` 是否成立）
      ③ 空集合法性：0 条时说清是「真的 0 命中」还是「压根没取到 / 上次中止了」

    致命问题 -> UsageError（退出码 1），**绝不** rc=0 静默产出十节报告；
    非致命 -> stderr 告警，并把问题描述写进报告正文（不静默降级）。

    返回 `notes`（list[str]），供报告正文引用。
    """
    notes = []
    st = strategy or {}
    st_oql = st.get("oql") or ""

    # ---- ③ 空集合法性：0 条时必须说清「0 命中」还是「没取到」
    if not records:
        if not strategy:
            reason = ("目录里没有 strategy.json，无法判断这 0 条是「本次检索真的 0 命中」"
                      "还是「从未成功取到过数据」")
        elif st.get("aborted"):
            reason = (f"最近一次检索**中途中止**（abort_kind="
                      f"{st.get('abort_kind') or '未知'}），一条记录都没取到")
        elif int(st.get("total_results") or 0) == 0:
            reason = "本次检索在 OpenAlex 上确实 **0 命中**（本技能不伪造题录）"
        else:
            reason = (f"strategy.json 记录库中命中 {st.get('total_results')} 条，"
                      f"但本次实际下载 0 条 —— 这是**没取到**，不是 0 命中")
        raise UsageError(f"输入没有记录：{in_path} —— {reason}。"
                         f"请核对检索式与 --out-dir 后重跑 search。")

    # ---- ① 来源一致性（记录与策略是不是同一条检索式的产物）
    if not strategy:
        notes.append(
            "来源校验：目录中**没有 strategy.json**，无法核对这批记录对应哪条检索式；"
            "报告第 2 节的检索式直接取自记录自身的 `source_oql`。"
            "（由 `search` 正常产出的目录一定会有 strategy.json。）")
    for label, batch in ((os.path.basename(in_path) if in_path else "输入记录",
                          records),
                         ("records.json", base_records or [])):
        if not batch or not st_oql:
            continue
        rep = source_consistency_report(batch, st_oql)
        if rep["mismatch"]:
            raise UsageError(
                f"数据来源与检索策略**不同源**（疑似拼装件）：{label} 中 "
                f"{rep['mismatch']}/{rep['total']} 条记录自称来自检索式"
                f"「{rep['mismatch_samples'][0]}」，而 strategy.json 登记的是"
                f"「{st_oql}」。\n  本技能不允许把「甲检索式的结果」配上「乙检索式的"
                f"策略」产出证据链 —— 那样报告第 2 节声明的策略与第 1 节的记录会互相矛盾 "
                f"（{command} 已中止，退出码 1）。\n  "
                f"修正：改由本次 search 同一个 --out-dir 下的 records.json 出报告；"
                f"确需合并多个检索式的结果请**分别**出报告后人工合并。")
        if rep["verifiable"] == 0:
            notes.append(
                f"来源校验：{label} 的 {rep['total']} 条记录均缺 `source_oql`"
                f" 字段，无法核对是否与本报告声明的检索式同源"
                f"（手工整理的输入属正常情况）；已按原样产出，请自行确认。")

    # ---- ② 新鲜度 / 配套性
    if st.get("aborted"):
        notes.append(
            f"数据完整性：这批记录来自一次**中途中止**的检索"
            f"（abort_kind=`{st.get('abort_kind') or '未知'}`，"
            f"abort_reason={st.get('abort_reason') or '未记录'}）："
            f"本次已取到 {len(records)} 条，库中命中约 "
            f"{st.get('total_results') or '（未知）'} 条。"
            f"这是**不完整结果集**，不能当作该检索式的完整检出，"
            f"也不要据此算「检出/剔除」比例。")
    dl_rec = _batch_metric(records, "downloaded_count")
    dl_st = st.get("downloaded")
    if isinstance(dl_rec, int) and isinstance(dl_st, int) and dl_rec != dl_st:
        notes.append(
            f"配套性提示：strategy.json 记录本次下载 {dl_st} 条，"
            f"而当前记录自称来自一次下载 {dl_rec} 条的运行 —— "
            f"两者不是同一次 search 的产物（例如上次结果未被覆盖）。"
            f"请确认你要出报告的是哪一批结果。")
    tr_rec = _batch_metric(records, "total_results")
    tr_st = st.get("total_results")
    if isinstance(tr_rec, int) and isinstance(tr_st, int) and tr_rec != tr_st:
        notes.append(
            f"配套性提示：当前记录的 `total_results` 为 {tr_rec}，"
            f"strategy.json 记录的是 {tr_st} —— 两者不一致，"
            f"记录很可能不是这次检索取回来的。")

    for msg in notes:
        ui.warn(msg)
    return notes


def stale_records_note(out_dir, current_oql):
    """读上一轮遗留的 records.json，给出人类可读的「不同源」说明（无遗留返回空串）。"""
    prev_path = os.path.join(out_dir, "records.json")
    if not os.path.isfile(prev_path):
        return ""
    try:
        prev = read_json(prev_path)
    except UsageError:
        return ""
    if not isinstance(prev, list) or not prev:
        return ""
    rep = source_consistency_report(prev, current_oql)
    if rep["mismatch"]:
        return (f"上一轮遗留：{prev_path} 中 {rep['mismatch']}/{rep['total']} 条记录的 "
                f"source_oql 与本次检索式不一致（例如「{rep['mismatch_samples'][0]}」）；"
                f"判定为上一轮遗留结果，本轮产物**不包含**它们。")
    if rep["verifiable"] == 0:
        return (f"上一轮遗留：{prev_path} 中 {rep['total']} 条记录均缺 source_oql 字段，"
                f"无法校验是否与本次检索式同源；请人工确认后再出报告。")
    return ""


_EMPTY_PARTIAL = {"records": [], "total": None, "urls": [], "origins": [],
                  "canonical": None}


def fetch_works(compiled, args, ctx, revalidate=False, collect=None):
    """按 cursor 分页取记录。返回 (records, total, cursor_url_list, origins, canonical_oql)。

    **P1-2 根因级修复点**：这是所有翻页取数的唯一入口。任何中途中止（网络异常 /
    超时 / 5xx / 响应结构异常 / 额度不足）都会变成 `SearchAbort` 并**带上已取到
    的部分结果**，再也不允许「第 2 页失败 -> 第 1 页的 25 条整体蒸发」。
    """
    holder = {"partial": lambda: dict(_EMPTY_PARTIAL)}
    try:
        return _paginate_works(compiled, args, ctx, revalidate, collect, holder)
    except SearchAbort:
        raise
    except (UsageError, KeyboardInterrupt):
        # 用法错误是**输入**问题、Ctrl-C 是用户主动中断，都与「已取到的页」无关
        raise
    except BaseException as exc:                                   # noqa: BLE001
        p = holder["partial"]()
        raise SearchAbort(
            f"{str(exc) or type(exc).__name__}（第 {len(p['origins']) + 1} 页请求失败）",
            p, exit_code=EXIT_UPSTREAM, kind="network", cause=exc) from exc


def _paginate_works(compiled, args, ctx, revalidate, collect, holder):
    """真正的分页循环。由 `fetch_works` 包一层中止保全，不要直接调用它。"""
    filt = build_filter(compiled, args)
    per_page = max(1, min(MAX_PER_PAGE, int(getattr(args, "per_page", DEFAULT_PER_PAGE)
                                            or DEFAULT_PER_PAGE)))
    sort = validate_sort(getattr(args, "sort", ""))
    corpus = getattr(args, "corpus", "core")
    records, origins, urls = [], [], []
    total, cursor, canonical = None, "*", None
    seen = set()

    def partial():
        """额度中途中止时，把已经取到的东西打包带走（P1-3）。

        闭包持有的是**同一个 list 对象**，`fetch_works` 在任何时刻调用它都能
        拿到当时为止的全部收获 —— 这也是「所有中止路径统一落盘」的基础。
        """
        return {"records": records, "total": total, "urls": urls,
                "origins": origins, "canonical": canonical}

    holder["partial"] = partial

    while len(records) < args.max:
        want = min(per_page, args.max - len(records))
        params = [("filter", filt), ("per_page", str(want))]
        if compiled.get("search"):
            params.insert(0, ("search", compiled["search"]))
        if sort:
            params.append(("sort", sort))
        params.append(("cursor", cursor))
        params.append(("corpus", corpus))
        params.append(("select", API_SELECT))
        if ctx.mailto:
            params.append(("mailto", ctx.mailto))

        # 额度门禁：发起本次请求前先看上一轮响应头（第一次请求尚无信息）
        try:
            quota_gate(ctx.ledger, True, ctx.force, ctx.ui,
                       where=f"准备发起第 {len(urls) + 1} 页请求",
                       price=classify_price(params))
        except BusinessError as exc:
            raise QuotaAbort(str(exc), partial())
        payload, headers, origin = ctx.fetcher.get(WORKS_PATH, params,
                                                   revalidate=revalidate)
        ctx.ledger.update_headers(headers, from_cache=(origin["origin"] == "cache"))
        urls.append((params, origin))
        origins.append(origin)
        page_total, results, next_cursor, can = parse_works_payload(
            payload, origin.get("url", ""))
        if total is None:
            total = page_total
        if canonical is None and can:
            canonical = can
        for w in results:
            if not isinstance(w, dict):
                continue
            rid = w.get("id") or ""
            if rid and rid in seen:
                continue
            if rid:
                seen.add(rid)
            records.append(work_to_record(w, origin.get("url", ""), origin,
                                          corpus, compiled, sort))
        if collect is not None:
            collect.append({"params": params})
        # 额度门禁：若还要继续翻页但额度已耗尽 -> 退出码 3
        if len(records) < args.max:
            try:
                quota_gate(ctx.ledger, True, ctx.force, ctx.ui, where="继续翻页",
                           price=classify_price(params))
            except BusinessError as exc:
                raise QuotaAbort(str(exc), partial())
        if not next_cursor or not results:
            break
        cursor = next_cursor

    for r in records:
        r["downloaded_count"] = len(records)
        r["total_results"] = total
    return records, total, urls, origins, canonical


def cmd_search(args, ui, ctx):
    compiled = compile_query(oql=args.oql, search=args.search, filter_str=args.filter)
    if args.max <= 0:
        raise UsageError(f"--max 必须为正整数，收到 {args.max}")
    if args.per_page <= 0 or args.per_page > MAX_PER_PAGE:
        raise UsageError(f"--per-page 必须落在 1..{MAX_PER_PAGE}，收到 {args.per_page}")
    if args.corpus not in ("core", "all"):
        raise UsageError(f"--corpus 只能为 core 或 all，收到 `{args.corpus}`")

    filt = build_filter(compiled, args)
    per_page = max(1, min(MAX_PER_PAGE, args.per_page))
    pages = -(-args.max // per_page)
    price = PRICE_SEARCH if (compiled.get("search") or ".search" in filt) else PRICE_LIST

    # ---- dry-run：只打印计划，**不发起任何 HTTP 请求，不落任何产物文件**
    if args.dry_run:
        urls = []
        sizes = []
        cursor = "*"
        left = args.max
        for _ in range(pages):
            want = min(per_page, left)
            sizes.append(want)
            params = [("filter", filt), ("per_page", str(want))]
            if compiled.get("search"):
                params.insert(0, ("search", compiled["search"]))
            if args.sort:
                params.append(("sort", validate_sort(args.sort)))
            params += [("cursor", cursor), ("corpus", args.corpus),
                       ("select", API_SELECT)]
            urls.append(ctx.api_base.rstrip("/") + WORKS_PATH + "?"
                        + urllib.parse.urlencode(params))
            cursor = "<下一页 cursor>"
            left -= want
        plan = {"command": "search", "dry_run": True,
                "oql": compiled.get("oql") or oql_from_classic(
                    compiled.get("search", ""), filt),
                "search": compiled.get("search", ""), "filter": filt,
                "sort": validate_sort(args.sort), "corpus": args.corpus,
                "per_page": per_page, "max": args.max,
                # P2-2：per_page 是**上限**，实际每页按 min(per_page, 剩余) 发；
                # 这里把逐页条数一并给出，避免「估算文本说 100、URL 里写 50」的自相矛盾。
                "per_page_per_request": sizes,
                "estimated_requests": pages,
                "estimated_cost_usd": round(pages * price, 6),
                "unit_price_usd": price, "urls": urls,
                "warnings": compiled.get("warnings", []),
                "total_results": None, "http_requests_sent": 0,
                "note": "dry-run 未发起任何 HTTP 请求，也未落 records.json / strategy.json / quota.json"}
        if args.json:
            ui.emit(plan)
        else:
            ui.info("DRY-RUN|未发起任何 HTTP 请求")
            ui.info(f"检索式（OQL）：{plan['oql']}")
            ui.info(f"经典语法：search=`{compiled.get('search', '')}` filter=`{filt}`")
            ui.info(f"估算请求数（上限）：{pages} 页；逐页请求条数：{sizes}"
                    f"（--per-page 是每页**上限** {per_page}，最后一页按剩余条数裁剪）")
            ui.info(f"估算消耗（上限）：${plan['estimated_cost_usd']}（单价 ${price}/次）；"
                    f"实际请求数可能因上游提前返回空页而少于该估算")
            for i, u in enumerate(urls, 1):
                ui.info(f"  [{i}] {u}")
        for w in compiled.get("warnings", []):
            ui.warn(w)
        return EXIT_OK

    os.makedirs(args.out_dir, exist_ok=True)
    for w in compiled.get("warnings", []):
        ui.warn(w)

    current_oql = compiled.get("oql") or oql_from_classic(
        compiled.get("search", ""), filt)
    # P0-2：先记下「上一轮遗留是否不同源」，无论本轮成功 / 0 命中 / 中途中止，
    # 都绝不让旧结果以本轮结果的身份出现在产物里。
    stale = stale_records_note(args.out_dir, current_oql)

    # P1-2：所有中途中止（额度 / 网络 / 5xx / 超时 / 结构异常）都在
    # fetch_works_guarded 内部统一落盘后再放行，这里不再逐个 except。
    records, total, urls, origins, canonical = fetch_works_guarded(
        compiled, args, ctx)
    from_cache = [o for o in origins if o["origin"] == "cache"]

    strategy = {
        "command": "search", "generated_on": utc_now_iso(),
        "oql": current_oql,
        "oql_canonical": canonical, "search": compiled.get("search", ""),
        "filter": filt, "sort": validate_sort(args.sort),
        "per_page": per_page, "max": args.max, "corpus": args.corpus,
        "corpus_note": CORPUS_NOTE,
        "year": validate_year(args.year) or None, "type": args.type,
        "exclude_retracted": bool(args.exclude_retracted),
        "endpoint": ctx.api_base.rstrip("/") + WORKS_PATH,
        "warnings": compiled.get("warnings", []),
        # P2-3：文本检索的 count 是近似命中量，把口径随策略一起存档
        "count_caveat": (COUNT_CAVEAT if (compiled.get("search")
                                          or ".search" in filt) else ""),
        "fetch_origin": (origins[0]["origin"] if origins else None),
        "pages": len(origins), "cached_pages": len(from_cache),
    }

    if stale:
        ui.warn(stale + ("本轮 0 命中，已写入空结果集覆盖。"
                         if not records else "已用本轮结果整体覆盖。"))

    if not records:
        # 0 命中是**业务失败**（退出码 3），但检索策略与额度台账照实落盘
        strategy.update({"total_results": total if total is not None else 0,
                         "downloaded": 0, "truncated": bool(total)})
        persist_search_outputs(args.out_dir, [], strategy, ctx.ledger)
        # 派生件 graded.json 由上一轮 records.json 生成，留着会被 report 优先读取
        gp = os.path.join(args.out_dir, "graded.json")
        if os.path.isfile(gp):
            os.remove(gp)
            ui.warn("已删除上一轮遗留的 graded.json：它由旧 records.json 派生，"
                    "留着会被 report 优先读取，产出「新策略 + 旧结果」的拼装报告。")
        msg = (f"0 命中：检索式「{current_oql}」在 OpenAlex 上未命中任何记录"
               f"（filter=`{filt}`）。本技能绝不伪造题录；请放宽条件或改写检索式后重跑。")
        ui.warn(msg)
        raise BusinessError(msg)

    if from_cache:
        ui.warn(f"本次有 {len(from_cache)}/{len(origins)} 页命中**本地缓存**"
                f"（最早写入于 {from_cache[0]['written_at']}，距今 "
                f"{from_cache[0]['age_seconds']}s），**不是实时结果**；"
                f"对应记录 fetch_origin=cache。要实时结果请加 --no-cache 或调小 --cache-ttl")
    truncated = bool(total is not None and len(records) < total)
    if truncated:
        ui.warn(f"结果被截断（truncated）：库中命中 {total} 条，本次仅下载 {len(records)} 条"
                f"（--max {args.max}）。如需完整结果请提高 --max 或细化检索式")

    strategy.update({"total_results": total, "downloaded": len(records),
                     "truncated": truncated})
    persist_search_outputs(args.out_dir, records, strategy, ctx.ledger)

    summary = {
        "command": "search",
        "oql": strategy["oql"], "oql_canonical": canonical,
        "search": strategy["search"], "filter": filt,
        "corpus": args.corpus, "sort": strategy["sort"],
        "library_hits": total,
        "total_results": total, "downloaded": len(records), "truncated": truncated,
        "out_dir": os.path.abspath(args.out_dir),
        "files": ["records.json", "strategy.json", "quota.json"],
        "requests": ctx.ledger.requests,
        "estimated_cost_usd": round(ctx.ledger.cost_usd, 6),
        "fetch_origin": strategy["fetch_origin"],
        "cached_pages": len(from_cache), "pages": len(origins),
        "attribution": OPENALEX_ATTRIBUTION,
    }
    if args.json:
        summary["records"] = records
        ui.emit(summary)
    else:
        ui.info(f"检索式（OQL）：{strategy['oql']}")
        ui.info(f"经典语法：search=`{strategy['search']}` filter=`{filt}`")
        ui.info(f"数据源：OpenAlex（{strategy['endpoint']}）　语料：{args.corpus}（{CORPUS_NOTE}）")
        # P2-1：`identified` 在系统评价里通常指「库检出全部记录」，本技能给的是
        # 「本次实际下载条数」，两个含义不能共用一个名字 —— 这里把库中命中数
        # 单独用 library_hits 表示，并在下一行写明口径。
        ui.info(f"PRISMA|library_hits={total}|identified={len(records)}"
                f"|downloaded={len(records)}"
                f"|truncated={'是' if truncated else '否'}")
        ui.info("口径：identified 与 downloaded 均为「本次实际下载条数」；"
                "library_hits 是库中命中数（total_results）。两者不可混算。")
        # P2-3：文本检索时把 library_hits 的近似属性明说，避免被当成精确记录数
        if compiled.get("search") or ".search" in filt:
            ui.info(f"口径（library_hits）：{COUNT_CAVEAT}")
        ui.info(f"已写出：records.json / strategy.json / quota.json （{len(records)} 条，"
                f"真实请求 {ctx.ledger.requests} 次，估算 ${round(ctx.ledger.cost_usd, 6)}）")
        ui.info(OPENALEX_ATTRIBUTION)
    return EXIT_OK


# ---------------------------------------------------------------- resolve（两步 ID 解析，O5）

ENTITY_ENDPOINTS = {
    "author": "authors", "institution": "institutions", "source": "sources",
    "topic": "topics", "funder": "funders",
}


def name_tokens(name):
    return set(re.findall(r"[0-9a-z\u4e00-\u9fff]+", str(name or "").lower()))


def _slug(text, maxlen=28):
    """把查询名压成可用于文件名的安全片段（P2-3：避免同名实体结果互相覆盖）。"""
    s = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "-", norm_space(text)).strip("-").lower()
    return s[:maxlen] or "unknown"


def name_sim(a, b):
    ta, tb = name_tokens(a), name_tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def cmd_resolve(args, ui, ctx):
    etype = args.type
    if etype not in ENTITY_ENDPOINTS:
        raise UsageError(f"--type 只能是 {', '.join(sorted(ENTITY_ENDPOINTS))}，收到 `{etype}`")
    name = norm_space(args.name)
    if not name:
        raise UsageError("--name 不能为空")
    if args.limit <= 0:
        raise UsageError(f"--limit 必须为正整数，收到 {args.limit}")

    endpoint = ENTITY_ENDPOINTS[etype]
    params = [("search", name), ("per_page", str(min(args.limit, 50))),
              ("select", "id,display_name,works_count,cited_by_count")]
    if ctx.mailto:
        params.append(("mailto", ctx.mailto))
    payload, headers, origin = ctx.fetcher.get("/" + endpoint, params)
    ctx.ledger.update_headers(headers, from_cache=(origin["origin"] == "cache"))
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise UpstreamError(f"上游响应结构非预期（{endpoint} 端点未返回 results 数组）")

    cands = []
    for e in payload["results"]:
        if not isinstance(e, dict):
            continue
        cands.append({
            "id": e.get("id") or "",
            "display_name": e.get("display_name") or "",
            "works_count": e.get("works_count"),
            "cited_by_count": e.get("cited_by_count"),
            "entity_type": etype,
        })
    if not cands:
        msg = (f"ID 解析无候选：`{name}` 在 OpenAlex {endpoint} 端点上未匹配到任何实体。"
               f"请换更完整的名称或换 --type 重试；本技能绝不按名字直接过滤作品。")
        ui.warn(msg)
        raise BusinessError(msg)

    # 多义候选簇：名称 token Jaccard ≥ 0.5 且簇内 ≥2 条 -> 交用户裁决，不自动挑一个
    clusters, used = [], [False] * len(cands)
    for i, a in enumerate(cands):
        if used[i]:
            continue
        group = [a]
        used[i] = True
        for j in range(i + 1, len(cands)):
            if used[j]:
                continue
            if name_sim(a["display_name"], cands[j]["display_name"]) >= 0.5:
                group.append(cands[j])
                used[j] = True
        if len(group) >= 2:
            clusters.append(group)

    out_dir = args.out_dir
    os.makedirs(out_dir, exist_ok=True)
    # P2-3：文件名带查询名 slug，多个同名实体的解析结果不再互相覆盖
    resolve_path = os.path.join(out_dir, f"resolve_{etype}__{_slug(name)}.json")
    write_json(resolve_path, {"entity_type": etype, "query": name,
                              "generated_on": utc_now_iso(),
                              "endpoint": f"/{endpoint}", "candidates": cands})

    needs_review = None
    nr_path = os.path.join(out_dir, "needs_review.json")
    if not clusters and os.path.isfile(nr_path):
        # 上一轮的多义裁决件与本轮无关，留着会被误当成「本次待裁决」
        os.remove(nr_path)
        ui.warn("已删除上一轮遗留的 needs_review.json（本次解析无多义候选簇）。")
    if clusters:
        needs_review = {
            "entity_type": etype, "query": name, "generated_on": utc_now_iso(),
            "clusters": clusters, "cluster_count": len(clusters),
            "auto_selected": False, "selected_id": None,
            "reason": ("候选名称高度相似（token Jaccard ≥ 0.5）且簇内 ≥2 条；"
                       "按两步 ID 纪律，判定权归用户，本技能**不自动选定**。"),
            "next_step": ("确认 ID 后用 `search --filter authorships.author.id:<ID>`"
                          "（按实体类型替换过滤键），切勿用名字直接过滤。"),
        }
        write_json(nr_path, needs_review)
        ui.warn(f"多义候选簇 {len(clusters)} 个（相似度 ≥0.5），已写入 needs_review.json；"
                f"**未自动选定**任何 ID，请人工裁决后再检索")

    table = ["| # | ID | 名称 | works_count | cited_by_count |", "|---|---|---|---|---|"]
    for i, c in enumerate(cands, 1):
        table.append(f"| {i} | {c['id']} | {c['display_name']} | {c['works_count']} | "
                     f"{c['cited_by_count']} |")
    ui.note("\n".join(table))

    key_map = {"author": "authorships.author.id",
               "institution": "authorships.institutions.id",
               "source": "primary_location.source.id",
               "topic": "topics.id", "funder": "funders.id"}
    summary = {
        "command": "resolve", "entity_type": etype, "query": name,
        "endpoint": f"/{endpoint}", "n_candidates": len(cands),
        "candidates": cands, "clusters": len(clusters),
        "needs_review": os.path.abspath(nr_path) if clusters else None,
        "selected_id": None, "auto_selected": False,
        "filter_key": key_map[etype],
        "requests": ctx.ledger.requests, "fetch_origin": origin["origin"],
        "files": [os.path.abspath(resolve_path)],
    }
    if args.json:
        ui.emit(summary)
    else:
        ui.info(f"RESOLVE|type={etype}|candidates={len(cands)}|clusters={len(clusters)}")
        ui.info(f"下一步：search --filter {key_map[etype]}:<选定ID>"
                f"（两步法，禁止按名字直接过滤）")
        ui.info(f"已写出：{resolve_path}")
    return EXIT_OK


# ---------------------------------------------------------------- grade（证据分级，O6）


def grade_record(rec, warn_unknown):
    """给单条记录打证据档位。未知 id -> 未分级（绝不崩溃）。"""
    designs = rec.get("study_designs")
    if not isinstance(designs, list):
        designs = []
    ids = []
    for d in designs:
        if isinstance(d, dict):
            sid = short_design_id(d.get("id") or "")
            if sid:
                ids.append(sid)
        elif isinstance(d, str):
            ids.append(short_design_id(d))
    best, best_label, unknown = None, "未分级", []
    for sid in ids:
        info = DESIGN_MAP.get(sid)
        if not info:
            unknown.append(sid)
            continue
        key, label, rank = info
        if best is None or rank < best[2]:
            best = (key, label, rank)
    if best:
        level, label = best[0], best[1]
    else:
        level, label = "ungraded", "未分级"
    for sid in unknown:
        if sid not in warn_unknown:
            warn_unknown.add(sid)
    rec["evidence_level"] = level
    rec["evidence_label"] = label
    rec["design_ids"] = ids
    rec["unknown_design_ids"] = unknown
    if not ids:
        rec["ungraded_reason"] = "上游未给出 study_designs（漏标很常见，不等于非 RCT）"
    elif unknown and best is None:
        rec["ungraded_reason"] = f"未知 study_designs.id：{', '.join(sorted(unknown))}"
    else:
        rec["ungraded_reason"] = ""
    return rec


def cmd_grade(args, ui, ctx):
    out_dir = args.out_dir
    os.makedirs(out_dir, exist_ok=True)
    in_path = args.in_file or os.path.join(out_dir, "records.json")
    records = load_records(in_path)
    # P1-1：读取侧同源校验 —— grade / export / report 共用同一道闸
    assert_consumable(records, read_out_json(out_dir, "strategy.json"), ui,
                      in_path=in_path, command="grade")

    warn_unknown = set()
    total = len(records)
    excluded = []
    if args.exclude_retracted:
        kept = []
        for r in records:
            if r.get("is_retracted"):
                excluded.append(r)
            else:
                kept.append(r)
        records = kept
        if excluded:
            ui.warn(f"--exclude-retracted：已剔除撤稿条目 {len(excluded)} 条"
                    f"（默认口径为「提示但不强制剔除」）")

    for r in records:
        if not isinstance(r, dict):
            continue
        # 摘要兜底（规格书 §6 承诺 6）：缺 abstract_inverted_index 一律空串，绝不抛异常
        abs_text = r.get("abstract")
        if not isinstance(abs_text, str) or not abs_text:
            r["abstract"] = decode_abstract(r.get("abstract_inverted_index")) or ""
        grade_record(r, warn_unknown)

    for sid in sorted(warn_unknown):
        ui.warn(f"未知 study_designs.id：`{sid}` —— 已归入「未分级」并保留原始 id，"
                f"未伪造档位；请把该 id 补进 references/study-designs.md 的分级映射表")

    counts = {}
    for r in records:
        counts[r.get("evidence_level", "ungraded")] = \
            counts.get(r.get("evidence_level", "ungraded"), 0) + 1

    graded_path = os.path.join(out_dir, "graded.json")
    write_json(graded_path, records)

    rows = ["| 档位 | 中文名 | 计数 |", "|---|---|---|"]
    for key in LEVEL_ORDER:
        label = LEVEL_LABELS.get(key, (key, 99))[0]
        rows.append(f"| {key} | {label} | {counts.get(key, 0)} |")
    ui.note("证据分级分布（stderr）：")
    ui.note("\n".join(rows))

    n_retracted = sum(1 for r in records if r.get("is_retracted"))
    if n_retracted and not args.exclude_retracted:
        ui.warn(f"结果集中有撤稿条目 {n_retracted} 条：默认**提示但不强制剔除**，"
                f"已保留并在清单中标记；要剔除请加 --exclude-retracted")
    ui.warn("证据误标告警：OpenAlex 只对有把握的作品打设计标签，约漏标 3/10 的 RCT；"
            "「未标记」不等于「非 RCT」，本技能不把未标记当非 RCT。")
    ui.warn("设计层级 ≠ 方法学质量：本技能不提供也不伪造任何质量评分 / 影响因子 / 分区。")

    summary = {
        "command": "grade", "in_file": os.path.abspath(in_path),
        "n_in": total, "n_graded": len(records),
        "n_excluded_retracted": len(excluded),
        "counts": counts, "unknown_design_ids": sorted(warn_unknown),
        "out_file": os.path.abspath(graded_path),
    }
    if args.json:
        ui.emit(summary)
    else:
        ui.info(f"GRADE|in={total}|graded={len(records)}|"
                f"excluded_retracted={len(excluded)}")
        ui.info(f"已写出：{graded_path}")
    return EXIT_OK


# ---------------------------------------------------------------- 导出（E3）


def fmt_authors(style, authors):
    aus = [a for a in (authors or []) if a]
    if not aus:
        return "（作者信息缺失）"
    if style == "vancouver":
        return ", ".join(aus[:6]) + (", et al." if len(aus) > 6 else "")
    if style == "apa":
        out = []
        for a in aus[:20]:
            parts = str(a).split()
            out.append(f"{parts[-1]}, {' '.join(p[0] + '.' for p in parts[:-1])}"
                       if len(parts) > 1 else a)
        return ", ".join(out) + (", ..." if len(aus) > 20 else "")
    if style == "gb7714":
        return ", ".join(aus[:3]) + (", 等" if len(aus) > 3 else "")
    return ", ".join(aus)


def fmt_reference(rec, style):
    authors = fmt_authors(style, rec.get("authors") or
                          _authorship_names(rec.get("authorships")))
    title = rec.get("title") or "（无标题）"
    year = rec.get("publication_year") or ""
    venue = rec.get("venue") or ""
    doi = norm_doi(rec.get("doi"))
    doi_txt = f" https://doi.org/{doi}" if doi else ""
    if style == "apa":
        return f"{authors} ({year}). {title}. {venue}.{doi_txt}"
    if style == "vancouver":
        return f"{authors}. {title}. {venue}. {year}.{doi_txt}"
    if style == "gb7714":
        return f"{authors}. {title}[J]. {venue}, {year}.{doi_txt}"
    return f"{authors}. {title}. {venue}. {year}."


RIS_TYPE_BY_WORKTYPE = {
    "article": "JOUR", "book-chapter": "CHAP", "book": "BOOK", "preprint": "UNPB",
    "dissertation": "THES", "dataset": "DATA", "review": "JOUR", "editorial": "JOUR",
    "letter": "JOUR", "report": "RPRT", "standard": "STAND", "reference-entry": "GEN",
}


def ris_type_for(rec):
    if rec.get("is_retracted"):
        return "JOUR"
    return RIS_TYPE_BY_WORKTYPE.get((rec.get("type") or "").strip(), "GEN")


def write_ris(path, records):
    rows = []
    for r in records:
        lines = [f"TY  - {ris_type_for(r)}"]
        for a in (r.get("authors") or _authorship_names(r.get("authorships"))):
            lines.append(f"AU  - {a}")
        lines.append(f"TI  - {r.get('title', '')}")
        lines.append(f"PY  - {r.get('publication_year') or ''}")
        lines.append(f"DA  - {r.get('publication_date') or ''}")
        if r.get("venue"):
            lines.append(f"JO  - {r['venue']}")
        if r.get("abstract"):
            lines.append(f"AB  - {r['abstract']}")
        doi = norm_doi(r.get("doi"))
        if doi:
            lines.append(f"DO  - {doi}")
        if r.get("lands_url"):
            lines.append(f"UR  - {r['lands_url']}")
        lines.append(f"AN  - {r.get('id', '')}")
        notes = [f"OpenAlex ID: {r.get('id', '')}",
                 f"证据档位: {r.get('evidence_label') or '未分级'}"
                 f"（{r.get('evidence_level') or 'ungraded'}）"]
        if r.get("is_retracted"):
            notes.append("已撤稿（retracted）")
        if r.get("unknown_design_ids"):
            notes.append("未知 study_designs.id: "
                         + ", ".join(r["unknown_design_ids"]))
        lines.append(f"N1  - {'; '.join(notes)}")
        lines.append("ER  - ")
        rows.append("\n".join(lines))
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"# {OPENALEX_ATTRIBUTION}\n")
        f.write("\n\n".join(rows) + "\n")
    return path


def _bib_key(rec):
    wid = str(rec.get("id") or "").rstrip("/").rsplit("/", 1)[-1]
    return "openalex" + re.sub(r"[^0-9A-Za-z]", "", wid or "x")


def write_bib(path, records):
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"% {OPENALEX_ATTRIBUTION}\n")
        f.write(f"% {OPENALEX_CITATION}\n\n")
        for r in records:
            f.write(f"@article{{{_bib_key(r)},\n")
            f.write(f"  title = {{{r.get('title', '')}}},\n")
            f.write("  author = {" + " and ".join(
                r.get("authors") or _authorship_names(r.get("authorships"))) + "},\n")
            f.write(f"  year = {{{r.get('publication_year') or ''}}},\n")
            if r.get("venue"):
                f.write(f"  journal = {{{r['venue']}}},\n")
            doi = norm_doi(r.get("doi"))
            if doi:
                f.write(f"  doi = {{{doi}}},\n")
            if r.get("lands_url"):
                f.write(f"  url = {{{r['lands_url']}}},\n")
            f.write(f"  note = {{OpenAlex {r.get('id', '')}; "
                    f"证据档位: {r.get('evidence_label') or '未分级'}}}\n")
            f.write("}\n\n")
    return path


#: CSV 面向文献管理器与 Excel：结构化大字段（authorships / primary_location /
#: referenced_works 等）只留人类可读摘要或计数，完整数据仍在 records.json 的读取位里。
#: 否则 8 条记录就能撑出 700KB 的 CSV，Excel 打开即为噪声。
CSV_COLS = ["id", "doi", "title", "publication_year", "publication_date", "type",
            "cited_by_count", "authors", "venue", "evidence_level", "evidence_label",
            "design_ids", "oa_status", "is_retracted", "fwci",
            "citation_normalized_percentile", "referenced_works_count",
            "related_works_count", "lands_url", "abstract", "source_oql", "corpus",
            "fetch_origin", "retrieved_at"]


def _csv_value(rec, col):
    if col == "authors":
        return "; ".join(rec.get("authors") or _authorship_names(rec.get("authorships")))
    if col == "venue":
        return rec.get("venue") or ""
    if col == "oa_status":
        oa = rec.get("open_access") or {}
        return oa.get("oa_status") if isinstance(oa, dict) else ""
    if col == "design_ids":
        return "; ".join(rec.get("design_ids") or
                         [short_design_id((d or {}).get("id"))
                          for d in (rec.get("study_designs") or [])])
    if col in ("referenced_works_count", "related_works_count"):
        v = rec.get(col.replace("_count", ""))
        return len(v) if isinstance(v, list) else 0
    v = rec.get(col, "")
    if isinstance(v, (list, dict)):
        v = json.dumps(v, ensure_ascii=False)
    return "" if v is None else v


def write_csv(path, records):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(CSV_COLS)
        for r in records:
            w.writerow([_csv_value(r, c) for c in CSV_COLS])
    return path


def write_refs_txt(path, records, style):
    lines = [OPENALEX_ATTRIBUTION, f"# 参考文献表（{style} 风格，共 {len(records)} 条）", ""]
    for i, r in enumerate(records, 1):
        mark = "　[已撤稿]" if r.get("is_retracted") else ""
        lines.append(f"[{i}] {fmt_reference(r, style)}{mark}")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return path


def sort_records_deterministic(records):
    """幂等排序：证据档位 -> 被引降序 -> id。同一输入必得同一输出（规格书 §6 承诺 18）。"""
    def key(r):
        lvl = r.get("evidence_level") or "ungraded"
        rank = LEVEL_LABELS.get(lvl, (lvl, 99))[1]
        return (rank, -int(r.get("cited_by_count") or 0), str(r.get("id") or ""))
    return sorted(records, key=key)


def cmd_export(args, ui, ctx):
    out_dir = args.out_dir
    os.makedirs(out_dir, exist_ok=True)
    in_path = args.in_file
    if not in_path:
        g = os.path.join(out_dir, "graded.json")
        in_path = g if os.path.isfile(g) else os.path.join(out_dir, "records.json")
    records = load_records(in_path)
    # P1-1：读取侧同源校验 —— grade / export / report 共用同一道闸
    assert_consumable(records, read_out_json(out_dir, "strategy.json"), ui,
                      in_path=in_path, command="export")
    for st in args.style:
        if st not in REF_STYLES:
            raise UsageError(f"未知参考文献风格：{st}（可选 {', '.join(REF_STYLES)}）")

    records = sort_records_deterministic(records)
    files = [
        write_ris(os.path.join(out_dir, "refs.ris"), records),
        write_bib(os.path.join(out_dir, "refs.bib"), records),
        write_csv(os.path.join(out_dir, "refs.csv"), records),
    ]
    for st in args.style:
        files.append(write_refs_txt(
            os.path.join(out_dir, f"refs_{st}.txt"), records, st))
    for p in files:
        if not os.path.exists(p) or os.path.getsize(p) == 0:
            raise UpstreamError(f"导出文件为空：{p}")
        ui.progress(f"已写出：{p}（{os.path.getsize(p)} 字节）")

    summary = {"command": "export", "in_file": os.path.abspath(in_path),
               "styles": list(args.style), "n_records": len(records),
               "files": [os.path.abspath(p) for p in files],
               "csv_bom": True, "attribution": OPENALEX_ATTRIBUTION}
    if args.json:
        ui.emit(summary)
    else:
        ui.info(f"EXPORT|records={len(records)}|files={len(files)}")
    return EXIT_OK


# ---------------------------------------------------------------- report（E5/E6，十节）


def _esc(s):
    """HTML 转义：只转义 < >，保留 & 原样——致谢里的 `Priem, Piwowar & Orr` 必须原样出现。"""
    return str(s).replace("<", "&lt;").replace(">", "&gt;")


def _group_stats(records):
    years = [int(r["publication_year"]) for r in records
             if isinstance(r.get("publication_year"), int)]
    cites = [int(r.get("cited_by_count") or 0) for r in records]
    venues = {}
    for r in records:
        v = r.get("venue") or "（未知期刊/来源）"
        venues[v] = venues.get(v, 0) + 1
    top = sorted(venues.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
    return {
        "n": len(records),
        "year_min": min(years) if years else None,
        "year_max": max(years) if years else None,
        "year_median": median(years),
        "cited_median": median(cites),
        "cited_max": max(cites) if cites else None,
        "top_venues": top,
    }


def build_report_md(records, base_records, title, strategy, quota, with_abstract,
                    consumption_notes=None):
    n = len(records)
    hit_total = max((r.get("total_results") or 0) for r in records) if records else 0
    downloaded = max((r.get("downloaded_count") or 0) for r in records) if records else 0
    identified = downloaded or n
    truncated = bool(hit_total and n < hit_total)
    corpus = (strategy or {}).get("corpus") or \
        next((r.get("corpus") for r in records if r.get("corpus")), "core")
    fetch_origin = next((r.get("fetch_origin") for r in records
                         if r.get("fetch_origin")), "unknown")

    counts = {}
    for r in records:
        counts[r.get("evidence_level", "ungraded")] = \
            counts.get(r.get("evidence_level", "ungraded"), 0) + 1
    n_ungraded = counts.get("ungraded", 0)
    strong = [r for r in records if r.get("evidence_level") in STRONG_LEVELS]
    _text_caveat = (strategy or {}).get("count_caveat") or ""

    n_base = len(base_records) if base_records else n
    ret_base = sum(1 for r in (base_records or records) if r.get("is_retracted"))
    ret_now = sum(1 for r in records if r.get("is_retracted"))
    excluded_retracted = max(0, ret_base - ret_now)
    duplicates_removed = max(0, n_base - n - excluded_retracted)
    n_user_excluded = sum(1 for r in records if r.get("status") == "excluded")
    included = n - n_user_excluded

    L = []
    L.append(f"# {title}")
    L.append("")
    L.append(f"> {OPENALEX_ATTRIBUTION}　生成时间：{utc_now_iso()}")
    L.append("")
    L.append(f"> {OPENALEX_CITATION}")
    L.append("")

    # P1-1 / P2-1：消费前置校验的结论必须**写进报告正文**，不能只在 stderr 说一句。
    if consumption_notes:
        L.append("> **数据一致性提示（消费前置校验）**")
        L.append(">")
        for i, msg in enumerate(consumption_notes, 1):
            L.append(f"> {i}. {msg}")
        L.append("")

    # ---- 1. 运行概览
    L.append("## 1. 运行概览")
    L.append("")
    L.append("| 项 | 值 |")
    L.append("|---|---|")
    L.append(f"| 记录条数 | {n} |")
    L.append(f"| 库中命中数（total_results） | {hit_total if hit_total else '（未获取）'}"
             f"{'　（近似命中量，口径见第 3 节）' if _text_caveat else ''} |")
    L.append(f"| 取数来源 | {fetch_origin}（network=实时联网 / cache=本地缓存） |")
    L.append(f"| 语料口径 | {corpus} |")
    L.append(f"| 截断 | {'截断：是' if truncated else '截断：否'} |")
    L.append(f"| 本轮真实请求数 | {(quota or {}).get('requests', '（未获取）')} |")
    L.append(f"| 本轮估算消耗（USD） | {(quota or {}).get('estimated_cost_usd', '（未获取）')} |")
    L.append("")

    # ---- 2. 检索策略
    st = strategy or {}
    L.append("## 2. 检索策略")
    L.append("")
    L.append("| 项 | 内容 |")
    L.append("|---|---|")
    L.append(f"| OQL 原文 | `{(st.get('oql') or next((r.get('source_oql') for r in records if r.get('source_oql')), '（未记录）'))}` |")
    L.append(f"| 上游规范 OQL（x_query） | `{st.get('oql_canonical') or '（未获取）'}` |")
    L.append(f"| 经典语法 search | `{st.get('search') or next((r.get('source_search') for r in records if r.get('source_search')), '')}` |")
    L.append(f"| 经典语法 filter | `{st.get('filter') or next((r.get('source_filter') for r in records if r.get('source_filter')), '')}` |")
    L.append(f"| 排序 | {st.get('sort') or '（未指定）'} |")
    L.append(f"| per_page / max | {st.get('per_page', '（未记录）')} / {st.get('max', '（未记录）')} |")
    L.append(f"| 语料口径 | {corpus}（{CORPUS_NOTE}） |")
    L.append(f"| 端点 | {st.get('endpoint') or 'https://api.openalex.org/works'} |")
    L.append(f"| 库中命中数 | {hit_total if hit_total else '（未获取）'} |")
    L.append(f"| 实际下载数 | {n} |")
    L.append(f"| 截断 | {'截断：是' if truncated else '截断：否'} |")
    for w in (st.get("warnings") or []):
        L.append(f"| 编译告警 | {w} |")
    L.append("")

    # ---- 3. PRISMA 计数链
    L.append("## 3. PRISMA 计数链")
    L.append("")
    L.append("| 环节 | 计数 |")
    L.append("|---|---|")
    L.append(f"| library_hits（库中命中数 total_results） | {hit_total if hit_total else '（未获取）'} |")
    L.append(f"| identified（本次实际下载条数） | {identified} |")
    after_dedupe = max(0, n_base - duplicates_removed)
    L.append(f"| duplicates_removed（同 ID/DOI 重复剔除） | {duplicates_removed} |")
    L.append(f"| after_dedupe（去重后） | {after_dedupe} |")
    L.append(f"| excluded_retracted（撤稿剔除） | {excluded_retracted} |")
    L.append(f"| excluded_by_user（用户标注 status=excluded） | {n_user_excluded} |")
    L.append(f"| included（纳入） | {included} |")
    L.append("")
    L.append("> 口径说明：**本技能的 `identified` 指「本次实际下载条数」，"
             "不是系统评价里「库检出全部记录」那个 identified**。")
    L.append(">")
    L.append("> 库中命中数单独记作 `library_hits`（= `total_results`）。"
             "本版不下载全库，因此**给不出**「库检出全部记录」口径的 identified；"
             "`library_hits` 大于 `identified` 时即为截断，两者不可混算。")
    # P2-3：文本检索的 count 是上游的近似值。平实说明，不写成告警。
    if _text_caveat:
        L.append(">")
        L.append(f"> 关于 `library_hits`：{_text_caveat}")
    L.append("")

    # ---- 4. 证据分级分布
    L.append("## 4. 证据分级分布")
    L.append("")
    L.append("| 档位 | 中文名 | 计数 | 占比 |")
    L.append("|---|---|---|---|")
    for key in LEVEL_ORDER:
        label = LEVEL_LABELS.get(key, (key, 99))[0]
        c = counts.get(key, 0)
        pct = f"{c * 100.0 / n:.1f}%" if n else "0.0%"
        L.append(f"| {key} | {label} | {c} | {pct} |")
    L.append("")
    L.append(f"未分级条目 {n_ungraded} 条：上游未给出 study_designs 或给出了本表未收录的 id，"
             f"**不作任何推测性归类**。")
    L.append("")
    L.append(f"> 样本口径（P2-9）：本表的计数与占比，分母是**本次实际下载并纳入本报告的 "
             f"{n} 条**，不是库中命中数（`library_hits` = {hit_total if hit_total else '（未获取）'}）。"
             f"截断时本表占比**不代表**库内真实分布，不能外推。")
    L.append("")

    # ---- 5. 强证据组与全体对照
    L.append("## 5. 强证据组与全体对照")
    L.append("")
    L.append("> 强证据组 = 系统评价/Meta分析 + 随机对照试验；其余为对照组。")
    L.append("")
    gs, ga = _group_stats(strong), _group_stats(records)
    L.append("| 指标 | 强证据组 | 全体 |")
    L.append("|---|---|---|")
    L.append(f"| 条数 | {gs['n']} | {ga['n']} |")
    L.append(f"| 年份范围 | {gs['year_min']}~{gs['year_max']} | "
             f"{ga['year_min']}~{ga['year_max']} |")
    L.append(f"| 中位年份 | {gs['year_median']} | {ga['year_median']} |")
    L.append(f"| 中位被引 | {gs['cited_median']} | {ga['cited_median']} |")
    L.append(f"| 最高被引 | {gs['cited_max']} | {ga['cited_max']} |")
    L.append(f"| 最常见来源 Top3 | {('；'.join(f'{k}({v})' for k, v in gs['top_venues']) or '—')} | "
             f"{('；'.join(f'{k}({v})' for k, v in ga['top_venues']) or '—')} |")
    L.append("")
    if gs["n"] == 0:
        L.append("本结果集中**没有**强证据组条目（系统评价/Meta 或 RCT），"
                 "提示该主题的证据成熟度可能偏低——结合第 6 节的漏标告警一并解读。")
    else:
        L.append("对照读法：强证据组的年份与来源分布若与全体明显不同，"
                 "说明「高证据强度文献」与「该主题主流文献」并非同一批，纳入结论时要分开陈述。")
    L.append("")

    # ---- 6. 证据误标与口径声明
    L.append("## 6. 证据误标与口径声明")
    L.append("")
    L.append(f"- 漏标告警：{MISLABEL_NOTICE}")
    L.append(f"- 设计≠质量：{DESIGN_NOT_QUALITY}")
    L.append(f"- 语料口径：本次为 `{corpus}`。{CORPUS_NOTE}")
    L.append("- 撤稿处置：默认**提示但不强制剔除**；带 `--exclude-retracted` 时才剔除，"
             "剔除数见第 3 节 `excluded_retracted`。")
    L.append("- 截断处置：命中数大于下载数时一律显式标注，不假装检索完成。")
    L.append("- 两步 ID 纪律：按作者 / 机构 / 期刊名字直接过滤会被上游拒绝或返回错误结果，"
             "必须先 `resolve` 拿 ID 再用 ID 过滤。")
    L.append("")

    # ---- 7. 结果清单
    L.append("## 7. 结果清单")
    L.append("")
    ordered = sort_records_deterministic(records)
    for i, r in enumerate(ordered, 1):
        all_aus = r.get("authors") or _authorship_names(r.get("authorships"))
        aus = ", ".join(all_aus[:6]) + (", et al." if len(all_aus) > 6 else "")
        year = r.get("publication_year") or "（无年份）"
        venue = r.get("venue") or "（来源未知）"
        doi = norm_doi(r.get("doi"))
        doi_txt = f" https://doi.org/{doi}" if doi else ""
        flag = "　**[已撤稿]**" if r.get("is_retracted") else ""
        L.append(f"{i}. **{r.get('title') or '（无标题）'}** — {aus}. {venue}, {year}.{doi_txt}{flag}")
        L.append(f"   - 证据档位：{r.get('evidence_label') or '未分级'}"
                 f"（{r.get('evidence_level') or 'ungraded'}）　"
                 f"被引：{r.get('cited_by_count') or 0}　类型：{r.get('type') or '—'}")
        if r.get("unknown_design_ids"):
            L.append("   - ⚠ 未知 study_designs.id："
                     + ", ".join(r["unknown_design_ids"]) + "（已归未分级）")
        if with_abstract and r.get("abstract"):
            L.append(f"   - 摘要：{r['abstract']}")
    if not ordered:
        L.append("（无记录）")
    L.append("")

    # ---- 8. 计量分析（本版留空）
    L.append("## 8. 计量分析")
    L.append("")
    L.append("**本项为收费版能力，本免费版不提供。**")
    L.append("")
    L.append("免费版仅在记录中保留 `fwci` / `citation_normalized_percentile` / "
             "`open_access` / `referenced_works` / `related_works` 等字段的**读取位**，"
             "不做任何聚合、不输出任何计量数值、不给出影响力排名。")
    L.append("")
    L.append("（本节正文不含任何计量数值，避免与收费版能力混淆。）")
    L.append("")

    # ---- 9. 额度台账
    L.append("## 9. 额度台账")
    L.append("")
    if quota:
        rl = quota.get("rate_limit") or {}
        L.append("| 项 | 值 |")
        L.append("|---|---|")
        L.append(f"| 本轮真实请求数 | {quota.get('requests')} |")
        L.append(f"| 本轮估算消耗（USD） | {quota.get('estimated_cost_usd')} |")
        L.append(f"| 单价（USD/次） | list={quota.get('unit_prices_usd', {}).get('list')}；"
                 f"search={quota.get('unit_prices_usd', {}).get('search')}；"
                 f"rerank={quota.get('unit_prices_usd', {}).get('rerank')} |")
        L.append(f"| 上游剩余额度（USD） | {rl.get('remaining-usd', '（未获取）')} |")
        L.append(f"| 上游每日额度（USD） | {rl.get('limit-usd', '（未获取）')} |")
        L.append(f"| 上游剩余请求数 | {rl.get('remaining', '（未获取）')} |")
        L.append(f"| 上游每日请求上限 | {rl.get('limit', '（未获取）')} |")
        L.append(f"| 重置倒计时 | {rl.get('reset_in', '（未获取）')} |")
        L.append(f"| 额度信息来源 | {quota.get('rate_limit_source') or '（未获取）'} |")
        L.append("")
        L.append("> 计数口径：只统计**真实 HTTP 请求**；命中本地缓存的请求不计入。"
                 "额度取自上游 `X-RateLimit-*` 响应头。")
    else:
        L.append("（本次未产生额度台账：未找到 `quota.json`。请至少运行一次 `search` 或 `quota`。）")
    L.append("")

    # ---- 10. 数据来源与致谢
    L.append("## 10. 数据来源与致谢")
    L.append("")
    L.append(f"- 数据来源：**OpenAlex**（CC0 许可，可自由使用与再分发）。")
    L.append(f"- 官方引用句：{OPENALEX_CITATION}")
    L.append("- 官方申请 API key 提额（本版不实现接入，仅告知）："
             "https://openalex.org/settings/api")
    L.append("- 本技能不存储、不镜像全文 PDF；不提供影响因子 / 分区 / 任何质量评分。")
    L.append("")
    return "\n".join(L) + "\n"


def _inline(text):
    """行内标记：**粗体** -> <strong>，`代码` -> <code>。先转义再替换。"""
    s = _esc(text)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
    return s


def _is_table_sep(cells):
    return bool(cells) and all(re.match(r"^:?-{2,}:?$", c.strip()) for c in cells)


def _split_row(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def build_report_html(md_text, title):
    """Markdown -> 真正渲染的 HTML（P1-2）。

    v1.0.0 把每一行表格塞进 `<pre>`，浏览器里看到的是带着竖线的纯文本，
    `**粗体**` 也原样裸露 —— 那不是「报告」，是套了 HTML 皮的 Markdown 源码。
    这里做真正的块级解析：表格 -> `<table>`、编号列表 -> `<ol>`、
    项目符号 -> `<ul>`、引用 -> `<blockquote>`。
    """
    lines = md_text.splitlines()
    body = []
    i = 0
    while i < len(lines):
        s = lines[i].rstrip()
        if not s.strip():
            i += 1
            continue
        if s.startswith("### "):
            body.append(f"<h3>{_inline(s[4:])}</h3>")
            i += 1
            continue
        if s.startswith("## "):
            body.append(f"<h2>{_inline(s[3:])}</h2>")
            i += 1
            continue
        if s.startswith("# "):
            body.append(f"<h1>{_inline(s[2:])}</h1>")
            i += 1
            continue
        if s.startswith(">"):
            quote = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                seg = lines[i].strip().lstrip(">").strip()
                quote.append(seg)
                i += 1
            body.append("<blockquote>" + "<br>".join(_inline(x) for x in quote)
                        + "</blockquote>")
            continue
        if s.strip().startswith("|"):
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(_split_row(lines[i]))
                i += 1
            head, rest = rows[0], rows[1:]
            body.append("<table>")
            body.append("<thead><tr>"
                        + "".join(f"<th>{_inline(c)}</th>" for c in head)
                        + "</tr></thead>")
            body.append("<tbody>")
            for r in rest:
                if _is_table_sep(r):
                    continue
                body.append("<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in r)
                            + "</tr>")
            body.append("</tbody></table>")
            continue
        if re.match(r"^\d+\.\s", s):
            items = []
            while i < len(lines):
                cur = lines[i].rstrip()
                m = re.match(r"^(\d+)\.\s+(.*)$", cur)
                if not m:
                    break
                sub = []
                i += 1
                while i < len(lines) and re.match(r"^\s+-\s", lines[i]):
                    sub.append(_inline(lines[i].strip()[2:]))
                    i += 1
                chunk = _inline(m.group(2))
                if sub:
                    chunk += "<ul>" + "".join(f"<li>{x}</li>" for x in sub) + "</ul>"
                items.append(f"<li>{chunk}</li>")
            body.append("<ol>" + "".join(items) + "</ol>")
            continue
        if re.match(r"^\s*-\s", s):
            items = []
            while i < len(lines) and re.match(r"^\s*-\s", lines[i]):
                items.append(f"<li>{_inline(lines[i].strip()[2:])}</li>")
                i += 1
            body.append("<ul>" + "".join(items) + "</ul>")
            continue
        para = []
        while i < len(lines):
            cur = lines[i].rstrip()
            if (not cur.strip() or cur.startswith("#") or cur.startswith(">")
                    or cur.strip().startswith("|") or re.match(r"^\d+\.\s", cur)
                    or re.match(r"^\s*-\s", cur)):
                break
            para.append(_inline(cur))
            i += 1
        if para:
            body.append("<p>" + "<br>".join(para) + "</p>")
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)}</title>
<style>
 body{{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue",
 "PingFang SC","Microsoft YaHei",sans-serif;max-width:900px;margin:0 auto;padding:28px 20px;
 color:#1f2328;line-height:1.65;background:#fff}}
 h1{{font-size:24px;border-bottom:2px solid #e5e7eb;padding-bottom:10px}}
 h2{{font-size:19px;margin-top:30px;color:#0b5cad;border-left:4px solid #0b5cad;padding-left:10px}}
 blockquote{{color:#57606a;border-left:3px solid #d0d7de;margin:8px 0;padding:2px 12px;
 background:#f6f8fa}}
 table{{border-collapse:collapse;width:100%;margin:10px 0;font-size:14px}}
 th,td{{border:1px solid #d0d7de;padding:6px 10px;text-align:left;vertical-align:top}}
 th{{background:#f6f8fa;font-weight:600}}
 td code,th code,p code,li code{{background:#f6f8fa;padding:1px 4px;border-radius:3px;
 font-family:ui-monospace,Consolas,monospace;font-size:12.5px}}
 ol{{padding-left:22px}}
 ol>li{{margin:10px 0 4px}}
 ol>li ul{{margin:4px 0 0;padding-left:20px}}
 ol>li ul li{{margin:2px 0;color:#57606a;font-size:14px}}
 ul{{padding-left:22px}}
 ul>li{{margin:3px 0}}
</style></head><body>
{chr(10).join(body)}
</body></html>
"""


def cmd_report(args, ui, ctx):
    out_dir = args.out_dir
    os.makedirs(out_dir, exist_ok=True)
    in_path = args.in_file
    if not in_path:
        g = os.path.join(out_dir, "graded.json")
        in_path = g if os.path.isfile(g) else os.path.join(out_dir, "records.json")
    records = load_records(in_path)
    if not args.title:
        raise UsageError("report 需要 --title")

    base_records = None
    base_path = os.path.join(out_dir, "records.json")
    if os.path.abspath(base_path) != os.path.abspath(in_path) and os.path.isfile(base_path):
        try:
            base_records = load_records(base_path)
        except UsageError:
            base_records = None

    strategy = read_out_json(out_dir, "strategy.json")
    quota = read_out_json(out_dir, "quota.json")

    # P1-1 / P2-1：三个消费入口统一先过这道闸。返回的问题描述写进报告正文，
    # 让「这是一次中止后的不完整结果集」在报告里留痕，而不是只在 stderr 说一句。
    notes = assert_consumable(records, strategy, ui, in_path=in_path,
                              base_records=base_records, command="report")

    md = build_report_md(records, base_records, args.title, strategy, quota,
                         args.with_abstract, consumption_notes=notes)
    missing = [s for s in REPORT_SECTIONS if s not in md]
    if missing:
        raise UpstreamError(f"报告缺少固定章节：{missing}")

    md_path = os.path.join(out_dir, "report.md")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(md)
    files = [md_path]
    if not args.no_html:
        html_path = os.path.join(out_dir, "report.html")
        with open(html_path, "w", encoding="utf-8") as f:
            f.write(build_report_html(md, args.title))
        files.append(html_path)
    for p in files:
        ui.progress(f"已写出：{p}（{os.path.getsize(p)} 字节）")

    summary = {"command": "report", "title": args.title, "n_records": len(records),
               "sections": REPORT_SECTIONS,
               "files": [os.path.abspath(p) for p in files]}
    if args.json:
        ui.emit(summary)
    else:
        ui.info(f"REPORT|records={len(records)}|sections={len(REPORT_SECTIONS)}")
    return EXIT_OK


# ---------------------------------------------------------------- watch（E4）


def cmd_watch(args, ui, ctx):
    name = norm_space(args.name)
    if not name:
        raise UsageError("--name 不能为空")
    if any(sep in name for sep in ("/", "\\", "..")):
        raise UsageError("--name 不能包含路径分隔符（状态文件按该名落盘）")
    compiled = compile_query(oql=args.oql, search=args.search, filter_str=args.filter)
    if args.max <= 0:
        raise UsageError(f"--max 必须为正整数，收到 {args.max}")

    out_dir = args.out_dir
    state_dir = os.path.join(out_dir, "state")
    os.makedirs(state_dir, exist_ok=True)
    state_path = os.path.join(state_dir, f"{name}.json")
    delta_path = os.path.join(out_dir, f"delta_{name}.json")

    state = None
    if os.path.isfile(state_path):
        try:
            with open(state_path, "r", encoding="utf-8") as f:
                state = json.load(f)
        except (OSError, json.JSONDecodeError) as exc:
            raise UsageError(f"状态文件损坏，请删除后重跑：{state_path} —— {exc}")
    first_run = state is None

    # 增量追踪必须拿最新状态：**恒强制回源**，缓存不参与新增判定；
    # 中途中止时同样先落盘已取到的页（P1-2）
    records, total, _urls, origins, canonical = fetch_works_guarded(
        compiled, args, ctx, revalidate=True)
    if not records:
        ui.warn(f"0 命中：检索式「{compiled.get('oql') or args.search}」未命中；"
                f"未写状态、未生成 delta（不伪造题录）")
        raise BusinessError("0 命中：未生成增量结果")

    seen = (state or {}).get("seen") or {}
    new, updated, unchanged = [], [], []
    for r in records:
        key = r.get("id") or ""
        old = seen.get(key)
        if old is None:
            new.append(r)
            continue
        if int(r.get("cited_by_count") or 0) != int(old.get("cited_by_count") or 0) \
                or (r.get("title") or "") != (old.get("title") or ""):
            r["prev_cited_by_count"] = old.get("cited_by_count")
            updated.append(r)
        else:
            unchanged.append(r)

    delta = {"name": name,
             "oql": compiled.get("oql") or oql_from_classic(
                 compiled.get("search", ""), compiled.get("filter", "")),
             "generated_on": utc_now_iso(), "first_run": first_run,
             "total_results": total, "downloaded": len(records),
             "upstream_requests": ctx.ledger.requests,
             "fetch_origin": (origins[0]["origin"] if origins else None),
             "counts": {"new": len(new), "updated": len(updated),
                        "unchanged": len(unchanged)},
             "new": new, "updated": updated}
    write_json(delta_path, delta)

    new_seen = dict(seen)
    for r in records:
        new_seen[r.get("id") or ""] = {
            "title": r.get("title", ""),
            "cited_by_count": int(r.get("cited_by_count") or 0),
            "last_seen": utc_now_iso()}
    write_json(state_path, {"name": name,
                            "oql": delta["oql"], "last_run": utc_now_iso(),
                            "seen": new_seen})

    ui.info(f"WATCH|name={name}|new={len(new)}|updated={len(updated)}"
            f"|unchanged={len(unchanged)}")
    if first_run:
        ui.info("首次运行：全量落地为基线（后续只报变化）")
    ui.progress(f"已写出：{delta_path}（只含 new / updated）")
    ui.progress(f"状态文件：{state_path}")
    if args.json:
        result = dict(delta)
        result["command"] = "watch"
        result["out_file"] = os.path.abspath(delta_path)
        result["state_file"] = os.path.abspath(state_path)
        ui.emit(result)
    return EXIT_OK


# ---------------------------------------------------------------- quota（E2）


def cmd_quota(args, ui, ctx):
    out_dir = args.out_dir
    os.makedirs(out_dir, exist_ok=True)
    # 一次最小代价的真实请求（list 价 $0.0001），只为读响应头
    params = [("per_page", "1"), ("select", "id")]
    if ctx.mailto:
        params.append(("mailto", ctx.mailto))
    payload, headers, origin = ctx.fetcher.get(WORKS_PATH, params, revalidate=True)
    ctx.ledger.update_headers(headers, from_cache=False)
    rl = ctx.ledger.rate_limit
    write_json(os.path.join(out_dir, "quota.json"), ctx.ledger.to_dict())

    summary = {"command": "quota", "requests": ctx.ledger.requests,
               "estimated_cost_usd": round(ctx.ledger.cost_usd, 6),
               "fetch_origin": origin["origin"],
               "limit_usd": rl.get("limit-usd"), "remaining_usd": rl.get("remaining-usd"),
               "limit": rl.get("limit"), "remaining": rl.get("remaining"),
               "reset_seconds": rl.get("reset"), "reset_in": rl.get("reset_in"),
               "reset_at_local": rl.get("reset_at_local"),
               "out_file": os.path.abspath(os.path.join(out_dir, "quota.json"))}
    if args.json:
        ui.emit(summary)
    else:
        ui.info(f"QUOTA|limit_usd={summary['limit_usd']}|"
                f"remaining_usd={summary['remaining_usd']}|"
                f"limit={summary['limit']}|remaining={summary['remaining']}")
        ui.info(f"重置倒计时：{summary['reset_in'] or '（上游未给出）'}"
                f"（预计 {summary['reset_at_local'] or '—'}）")
        ui.info("每日额度用尽后请求会被上游拒绝；可到 "
                "https://openalex.org/settings/api 免费申请官方 key 提额（本版不实现接入）")
    return EXIT_OK


# ---------------------------------------------------------------- 离线自检（编译黄金用例 + 守护反向验证）


#: 编译黄金用例（OQL -> 期望的 search / filter）。
#: P0-1 / P1-1 / P1-4 是同一根因的三种表现（编译器拆解重组而非原样透传），
#: 这一组用例就是那个根因的**回归护栏**：任何一条被改坏都会立刻变红。
_GOLDEN_COMPILE = [
    ("G1  纯 AND",
     "semaglutide AND obesity", "semaglutide AND obesity", ""),
    ("G2  AND + 括号 OR + 引号短语（规格书示例，P0-1 的案发现场）",
     'semaglutide AND ("weight loss" OR obesity)',
     'semaglutide AND ("weight loss" OR obesity)', ""),
    ("G3  引号短语必须在位（P1-1）",
     '"weight loss" AND obesity', '"weight loss" AND obesity', ""),
    ("G4  NOT 必须参与检索且保持 `A NOT B` 形态（P1-4）",
     "semaglutide NOT mice", "semaglutide NOT mice", ""),
    ("G5  纯 field:value -> filter",
     "publication_year:2023", "", "publication_year:2023"),
    ("G6  文本 AND 字段条件 -> search + filter",
     "semaglutide AND publication_year:2023",
     "semaglutide", "publication_year:2023"),
    ("G7  同字段多值 OR -> filter 的 | 合并",
     "publication_year:2020 OR publication_year:2023",
     "", "publication_year:2020|2023"),
    ("G8  AND + OR + NOT 混合",
     "semaglutide AND (obesity OR weight loss) NOT mice",
     "semaglutide AND (obesity OR weight loss) NOT mice", ""),
    ("G9  NOT 作用于括号组",
     "NOT (mice OR rats)", "NOT (mice OR rats)", ""),
    ("G10 隐式 AND 还原为空格",
     "weight loss", "weight loss", ""),
    ("G11 多个字段条件同 AND",
     "semaglutide AND publication_year:2023 AND type:article",
     "semaglutide", "publication_year:2023,type:article"),
    ("G12 双括号组",
     "(a OR b) AND (c OR d)", "(a OR b) AND (c OR d)", ""),
    # G13（第 3 轮补）：多层嵌套。AND 优先级高于 OR 已由真机 R3/R4 确认
    # （上游回赠 `semaglutide AND (obesity OR (tirzepatide AND weight loss))`），
    # 因此内层冗余括号可以省掉；这一条用来钉死「删 / 加括号策略」的边界。
    ("G13 多层嵌套 AND > OR（第 3 轮补，钉住括号策略）",
     "semaglutide AND (obesity OR (weight loss AND tirzepatide))",
     "semaglutide AND (obesity OR weight loss AND tirzepatide)", ""),
]

#: 必须**报用法错误**的用例（绝不静默丢弃、绝不降级）
_GOLDEN_REJECT = [
    ("R1  文本与字段条件混在 OR 里", "semaglutide OR publication_year:2023"),
    ("R2  NOT 修饰字段条件", "NOT publication_year:2023"),
    ("R3  白名单外字段", "zzz:1"),
    ("R4  括号不配对", "(a AND b"),
    ("R5  OR 组里混字段条件", "a AND (b OR year:2020)"),
]


def _selftest_html():
    """P1-2 守护：HTML 必须是渲染件，不是套皮的 Markdown 源码。"""
    md = "\n".join([
        "# T", "", "| 项 | 值 |", "|---|---|", "| A | 1 |", "",
        "1. **标题** — 作者.", "   - 摘要：x", "", "- 要点", "",
        f"引用 {OPENALEX_CITATION}",
    ])
    html = build_report_html(md, "T")
    checks = [
        ("表格渲染为 <table>", "<table>" in html and "<th>" in html
         and "<td>" in html),
        ("不再有 <pre class='row'> 裸竖线", "<pre class='row'>" not in html),
        ("没有裸露的 ** 标记", "**" not in html),
        ("粗体渲染为 <strong>", "<strong>标题</strong>" in html),
        ("编号列表渲染为 <ol><li>", "<ol>" in html and "<li>" in html),
        ("CC0 致谢句保持原样（& 不被转义）", "Priem, Piwowar & Orr" in html),
    ]
    return checks


def _md_cell(text):
    """markdown 表格单元格转义：`|` 会劈裂列，换行会截断行。"""
    return str(text or "").replace("|", "/").replace("\n", " ")


def cmd_self_test(args, ui, ctx):
    """离线自检：**不联网、不花额度**，可反复跑。

    覆盖四组护栏：
      1. OQL 编译黄金用例（P0-1 / P1-1 / P1-4 的根因回归）
      2. 同源校验（P0-2 的守护）
      3. 中途中止落盘（P1-3 的守护）
      4. HTML 渲染（P1-2 的守护）
      5. 消费前置校验（P1-1 / P2-1 的守护）
      6. 中途中止落盘与退出码语义（P1-2 / P1-3 的守护）
    """
    rows = []

    def add(name, ok, detail=""):
        rows.append((name, "PASS" if ok else "FAIL", detail))

    # 结构性护栏要读自身源码；读不到就让护栏变红（不许「读不到 = 通过」）
    try:
        with open(os.path.abspath(__file__), "r", encoding="utf-8") as f:
            source = f.read()
    except OSError as exc:
        source = ""
        rows.append(("源码读取失败（结构护栏无法工作）", "FAIL", str(exc)))

    for name, oql, want_s, want_f in _GOLDEN_COMPILE:
        try:
            got = compile_oql(oql)
        except Exception as exc:                              # noqa: BLE001
            add(name, False, f"抛异常 {type(exc).__name__}: {exc}")
            continue
        ok = got["search"] == want_s and got["filter"] == want_f
        add(name, ok, f"search={got['search']!r} filter={got['filter']!r}"
                      + ("" if ok else f"（期望 search={want_s!r} filter={want_f!r}）"))

    for name, oql in _GOLDEN_REJECT:
        try:
            got = compile_oql(oql)
            add(name, False, f"未报错（得到 search={got['search']!r} "
                             f"filter={got['filter']!r}）")
        except UsageError as exc:
            add(name, True, f"UsageError（退出码 1）：{str(exc)[:70]}…")
        except Exception as exc:                              # noqa: BLE001
            add(name, False, f"异常类型不对：{type(exc).__name__}: {exc}")

    # ---- P0-2 守护：同源校验
    same = [{"source_oql": "Q1"}, {"source_oql": "Q1"}]
    diff = [{"source_oql": "Q1"}, {"source_oql": "Q2"}]
    r_same = source_consistency_report(same, "Q1")
    r_diff = source_consistency_report(diff, "Q1")
    add("P0-2 同源：相同检索式判为一致",
        r_same["consistent"] and r_same["mismatch"] == 0,
        f"mismatch={r_same['mismatch']}")
    add("P0-2 同源：不同检索式判为不一致",
        (not r_diff["consistent"]) and r_diff["mismatch"] == 1,
        f"mismatch={r_diff['mismatch']}")

    # ---- P1-3 / P1-2 守护：中途中止也要落盘
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        strategy = {"command": "search", "oql": "Q1"}
        led = QuotaLedger()
        led.add_request(PRICE_SEARCH, "https://api.openalex.org/works?search=x")
        files = persist_search_outputs(td, [{"id": "W1"}], strategy, led,
                                       aborted="额度不足（自检注入）",
                                       abort_kind="quota")
        names = sorted(os.path.basename(f) for f in files)
        ok_names = names == ["quota.json", "records.json", "strategy.json"]
        ok_abort = bool(read_json(os.path.join(td, "strategy.json")).get("aborted"))
        ok_kind = read_json(os.path.join(td, "strategy.json")).get("abort_kind") == "quota"
        ok_records = len(read_json(os.path.join(td, "records.json"))) == 1
        add("P1-3 中止落盘：三件套齐全", ok_names, f"{names}")
        add("P1-3 中止落盘：strategy.json 标记 aborted", ok_abort, "")
        add("P1-3 中止落盘：abort_kind 随之落盘", ok_kind, "")
        add("P1-3 中止落盘：已取记录不丢", ok_records, "")
        # 一条都没取到时不许用空数组冲掉上一次成功的结果（只留失败痕迹）
        td2 = os.path.join(td, "keep")
        os.makedirs(td2, exist_ok=True)
        write_json(os.path.join(td2, "records.json"), [{"id": "OLD"}])
        files2 = persist_search_outputs(td2, [], strategy, led,
                                        aborted="网络异常（自检注入）",
                                        abort_kind="network", write_records=False)
        kept = read_json(os.path.join(td2, "records.json"))
        add("P1-2 中止保全：0 条时不覆盖上次结果",
            len(kept) == 1 and sorted(os.path.basename(f) for f in files2)
            == ["quota.json", "strategy.json"],
            f"records={kept} files={[os.path.basename(f) for f in files2]}")

        # SearchAbort 的退出码语义：额度 -> 3（业务失败），网络 -> 2（上游）
        sa_q = SearchAbort("额度不足", {"records": []}, exit_code=EXIT_BUSINESS,
                           kind="quota")
        sa_n = SearchAbort("上游 500", {"records": []}, exit_code=EXIT_UPSTREAM,
                           kind="network")
        add("P1-2 中止语义：额度->退出码 3",
            isinstance(sa_q.as_error(), BusinessError)
            and sa_q.exit_code == EXIT_BUSINESS, type(sa_q.as_error()).__name__)
        add("P1-2 中止语义：网络->退出码 2",
            isinstance(sa_n.as_error(), UpstreamError)
            and sa_n.exit_code == EXIT_UPSTREAM, type(sa_n.as_error()).__name__)

    # ---- P1-1 守护：消费前置校验（grade / export / report 共用）
    with tempfile.TemporaryDirectory() as td3:
        _ui = UI(False)
        _st = {"oql": "Q1", "downloaded": 2, "total_results": 9}
        ok_rec = [{"source_oql": "Q1", "downloaded_count": 2, "total_results": 9},
                  {"source_oql": "Q1", "downloaded_count": 2, "total_results": 9}]
        # ① 同源 + 配套 -> 放行，**不产生**任何提示
        try:
            n1 = assert_consumable(ok_rec, _st, _ui,
                                   in_path=os.path.join(td3, "records.json"),
                                   command="self-test")
            add("P1-1 消费闸：同源配套放行", n1 == [], f"notes={n1}")
        except UsageError as exc:
            add("P1-1 消费闸：同源配套放行", False, f"误报致命：{exc}")
        # ② 异源 -> 必须 UsageError（退出码 1），绝不静默
        bad = [dict(r, source_oql="另一条检索式") for r in ok_rec]
        try:
            assert_consumable(bad, _st, _ui,
                              in_path=os.path.join(td3, "records.json"),
                              command="self-test")
            add("P1-1 消费闸：异源必须拒绝", False, "未报错（会静默产出拼装件）")
        except UsageError:
            add("P1-1 消费闸：异源必须拒绝", True, "UsageError（退出码 1）")
        except Exception as exc:                                  # noqa: BLE001
            add("P1-1 消费闸：异源必须拒绝", False,
                f"异常类型不对：{type(exc).__name__}")
        # ③ 中止 -> 不致命，但必须留痕（报告要写进去）
        _sta = dict(_st, aborted=True, abort_kind="network", abort_reason="上游 500")
        try:
            n3 = assert_consumable(ok_rec, _sta, _ui,
                                   in_path=os.path.join(td3, "records.json"),
                                   command="self-test")
            add("P1-1 消费闸：中止在报告留痕",
                len(n3) >= 1 and "不完整结果集" in "".join(n3), f"notes={n3}")
        except UsageError as exc:
            add("P1-1 消费闸：中止在报告留痕", False, f"被误判为致命：{exc}")
        # ④ 空集合法性：「真的 0 命中」/「中止一条没取到」/「无策略」三句话必须各不相同
        msgs = []
        for _es in ({"oql": "Q1", "total_results": 0},
                    {"oql": "Q1", "aborted": True, "abort_kind": "network",
                     "total_results": 5},
                    None):
            try:
                assert_consumable([], _es, _ui,
                                  in_path=os.path.join(td3, "records.json"),
                                  command="self-test")
                msgs.append("")
            except UsageError as exc:
                msgs.append(str(exc))
        add("P1-1 消费闸：空集合三种成因话术两两不同",
            all(msgs) and len(set(msgs)) == 3 and "0 命中" in msgs[0]
            and "中止" in msgs[1] and "无法判断" in msgs[2],
            f"{[m[:40] + '…' for m in msgs]}")

    # ---- 结构性护栏：防止以后某个入口又直接去调分页函数 / 自己加一段 if
    def _body_of(name):
        m = re.search(r"^def " + re.escape(name) + r"\(.*?(?=^\S|\Z)",
                      source, re.M | re.S)
        return m.group(0) if m else ""

    def _line_of(pos):
        b = source.rfind("\n", 0, pos) + 1
        e = source.find("\n", pos)
        return source[b:(e if e != -1 else len(source))]

    # ① 只数**调用点**：`def` 行与注释行都不算。v1.0.2 首版把 def 行也算进去，
    #   于是 `_guarded >= 2` 实际只要求「还剩 1 处调用」，绕过一处仍全绿 ——
    #   这是测试方坐实的阈值失效，现在按调用点计。
    _guarded = [m.start() for m in re.finditer(r"fetch_works_guarded\(", source)
                if not _line_of(m.start()).lstrip().startswith(("def ", "#"))]
    # _paginate_works 只允许出现在「它自己的 def 行」和 fetch_works 包壳里；
    # 任何别的函数直接调它，都等于绕过了统一落盘。
    _defs = [(m.start(), m.group(1)) for m in
             re.finditer(r"^def (\w+)\(", source, re.M)]

    def _owner(pos):
        name = ""
        for dpos, dname in _defs:
            if dpos <= pos:
                name = dname
            else:
                break
        return name

    _illegal = [p for p in re.finditer(r"_paginate_works\(", source)
                if _owner(p.start()) not in ("_paginate_works", "fetch_works")]
    add("P1-2 结构：取数调用点数 >= 2（def 行与注释不计）",
        bool(source) and len(_guarded) >= 2 and not _illegal,
        f"调用点 {len(_guarded)} 处 / 绕过管辖 {len(_illegal)} 处")
    # ② 逐个入口点名：调用点数只能防「删掉一处」，防不住「某入口换了别的写法」，
    #    所以 search / watch 的函数体里必须**各自**出现 guarded 调用。
    # 这个字面量**必须**拼出来，不能直写：护栏统计的是自身源码，
    # 直写会让自己变成第 3 个「调用点」，把阈值悄悄抬高（正是上一版失效的同类错误）。
    _needle = "fetch_works_" + "guarded("
    for _c, _fn in (("search", "cmd_search"), ("watch", "cmd_watch")):
        _body = _body_of(_fn)
        add(f"P1-2 结构：{_c} 入口取数走 {_needle}",
            bool(_body) and _needle in _body, "")
    for _cmd, _fn in (("grade", "cmd_grade"), ("export", "cmd_export"),
                      ("report", "cmd_report")):
        _body = _body_of(_fn)
        add(f"P1-1 结构：{_cmd} 先过 assert_consumable",
            bool(_body) and "assert_consumable(" in _body, "")

    # ---- P2-2 守护：结果表单元格转义（`|` 会劈列、换行会截行）
    _c1 = _md_cell("G7  同字段多值 OR -> filter 的 | 合并")
    _c2 = _md_cell("a|b\nc")
    add("P2-2 表格：用例名里的 | 必须转义",
        "|" not in _c1 and "/" in _c1, f"{_c1!r}")
    add("P2-2 表格：明细里的 | 与换行都必须转义",
        "|" not in _c2 and "\n" not in _c2 and "/" in _c2, f"{_c2!r}")
    _row = "| {} | {} | {} | {} |".format(1, _md_cell("含 | 竖线"), "PASS",
                                          _md_cell("含 | 竖线"))
    add("P2-2 表格：转义后每行仍是 5 个竖线（列数不被劈开）",
        _row.count("|") == 5, f"{_row!r}")

    # ---- P1-2 守护：HTML 渲染
    for name, ok in _selftest_html():
        add(f"P1-2 {name}", ok, "")

    failed = [r for r in rows if r[1] == "FAIL"]
    # P2-2：① 用例名也要转义——只转义 detail 时，名字里含 `|` 的行仍会被劈成多列；
    #      ② 结果表是这个子命令的主输出，走 stdout（`--json` 时自动退回 stderr，
    #         保证 stdout 只有一行 JSON）。
    table = ["| # | 用例 | 结果 | 明细 |", "|---|---|---|---|"]
    for i, (name, verdict, detail) in enumerate(rows, 1):
        table.append("| {} | {} | {} | {} |".format(
            i, _md_cell(name), verdict, _md_cell(detail)))
    ui.info("\n".join(table))

    summary = {"command": "self-test", "total": len(rows), "passed": len(rows) - len(failed),
               "failed": len(failed),
               "failed_cases": [r[0] for r in failed],
               "network_requests": 0,
               "note": "全部离线执行，不发起任何 HTTP 请求、不消耗额度"}
    if args.json:
        ui.emit(summary)
    else:
        ui.info(f"SELFTEST|total={summary['total']}|passed={summary['passed']}"
                f"|failed={summary['failed']}")
        for name in summary["failed_cases"]:
            ui.warn(f"失败用例：{name}")
    return EXIT_OK if not failed else EXIT_BUSINESS


# ---------------------------------------------------------------- 运行上下文


class Ctx:
    def __init__(self, args, ui):
        self.args = args
        self.ui = ui
        self.api_base = (getattr(args, "api_base", None) or OPENALEX_BASE).rstrip("/")
        self.mailto = getattr(args, "mailto", None) or os.environ.get("OPENALEX_MAILTO", "")
        self.use_cache = not bool(getattr(args, "no_cache", False))
        self.cache_ttl = getattr(args, "cache_ttl", CACHE_TTL_DEFAULT)
        self.force = bool(getattr(args, "force", False))
        self.verbose = bool(getattr(args, "verbose", False))
        self.out_dir = getattr(args, "out_dir", DEFAULT_OUT_DIR)
        self.ledger = QuotaLedger()
        self.cache_dir = None if not self.use_cache else os.path.join(
            self.out_dir, ".cache", "openalex")
        self.fetcher = Fetcher(self)


# ---------------------------------------------------------------- argparse


class _Parser(argparse.ArgumentParser):
    """用法错误统一退出码 1（argparse 默认 2，与规格冲突）。"""

    def error(self, message):
        print(f"用法错误：{message}", file=sys.stderr)
        print(f"提示：{self.prog} --help 查看用法", file=sys.stderr)
        sys.exit(EXIT_USAGE)


def _add_common(p):
    p.add_argument("--out-dir", default=DEFAULT_OUT_DIR,
                   help=f"产物目录（默认 {DEFAULT_OUT_DIR}）")
    p.add_argument("--json", action="store_true", help="stdout 只输出一行 JSON")
    p.add_argument("--no-cache", action="store_true", help="不读也不写本地缓存，强制实时请求")
    p.add_argument("--cache-ttl", type=float, default=CACHE_TTL_DEFAULT,
                   help=f"缓存有效期秒数（默认 {CACHE_TTL_DEFAULT} = 24 小时）")
    p.add_argument("--mailto", default=None,
                   help="polite pool 邮箱（也可设环境变量 OPENALEX_MAILTO）")
    p.add_argument("--min-interval", type=float, default=DEFAULT_MIN_INTERVAL,
                   help=f"请求最小间隔秒数（默认 {DEFAULT_MIN_INTERVAL}，额度感知节流）")
    p.add_argument("--corpus", default="core", choices=["core", "all"],
                   help="语料口径（默认 core）")
    p.add_argument("--api-base", default=OPENALEX_BASE,
                   help="API 根地址（默认 https://api.openalex.org；仅供自测与镜像）")
    p.add_argument("--api-key", default=None,
                   help="预留参数：本免费版不实现 key 接入，值不会写入任何产物或日志")
    p.add_argument("--force", action="store_true",
                   help="额度耗尽时仍继续发起请求（自担超额风险）")
    p.add_argument("--verbose", action="store_true", help="输出每个请求的 URL 与状态码")


def _add_query_args(p):
    p.add_argument("--oql", default=None, help="OQL 检索式（与 --search/--filter 互斥）")
    p.add_argument("--search", default=None, help="经典语法：全文检索词")
    p.add_argument("--filter", default=None, help="经典语法：filter 串")


def build_parser():
    ap = _Parser(prog="oalit.py", description="OpenAlex 循证检索管线（免费版）")
    sub = ap.add_subparsers(dest="cmd")

    s = sub.add_parser("search", help="检索 OpenAlex 作品")
    _add_query_args(s)
    s.add_argument("--max", type=int, default=100, help="最多下载多少条（默认 100）")
    s.add_argument("--per-page", type=int, default=DEFAULT_PER_PAGE,
                   help=f"每页条数（默认 {DEFAULT_PER_PAGE}，上限 {MAX_PER_PAGE}）")
    s.add_argument("--sort", default="", help="排序，如 cited_by_count:desc")
    s.add_argument("--year", default=None, help="年份或区间，如 2020 或 2020-2025")
    s.add_argument("--type", default=None, help="作品类型，如 article")
    s.add_argument("--exclude-retracted", action="store_true",
                   help="上游过滤撤稿作品（默认提示但不强制剔除）")
    s.add_argument("--dry-run", action="store_true",
                   help="只打印将发起的 URL 与估算消耗，不发请求、不落产物")
    _add_common(s)

    r = sub.add_parser("resolve", help="两步 ID 解析（作者/机构/期刊/主题/资助方）")
    r.add_argument("--type", required=True,
                   choices=sorted(ENTITY_ENDPOINTS.keys()), help="实体类型")
    r.add_argument("--name", required=True, help="实体名称")
    r.add_argument("--limit", type=int, default=5, help="候选条数（默认 5）")
    _add_common(r)

    g = sub.add_parser("grade", help="证据分级（study_designs）")
    g.add_argument("--in", dest="in_file", default=None, help="输入记录 JSON（默认 records.json）")
    g.add_argument("--exclude-retracted", action="store_true", help="剔除撤稿条目")
    _add_common(g)

    e = sub.add_parser("export", help="导出 RIS / BibTeX / CSV / 参考文献表")
    e.add_argument("--style", nargs="+", default=list(DEFAULT_STYLES),
                   choices=list(REF_STYLES), help="参考文献表风格，可多选")
    e.add_argument("--in", dest="in_file", default=None,
                   help="输入记录 JSON（默认 graded.json，其次 records.json）")
    _add_common(e)

    rp = sub.add_parser("report", help="生成十节报告（md + html）")
    rp.add_argument("--title", required=True, help="报告标题")
    rp.add_argument("--with-abstract", action="store_true", help="结果清单附摘要")
    rp.add_argument("--no-html", action="store_true", help="不生成 report.html")
    rp.add_argument("--in", dest="in_file", default=None, help="输入记录 JSON")
    _add_common(rp)

    w = sub.add_parser("watch", help="增量追踪（只报 new / updated）")
    w.add_argument("--name", required=True, help="订阅名（决定状态文件与 delta 文件名）")
    _add_query_args(w)
    w.add_argument("--max", type=int, default=100, help="每次最多取多少条（默认 100）")
    w.add_argument("--per-page", type=int, default=DEFAULT_PER_PAGE, help="每页条数")
    w.add_argument("--sort", default="publication_date:desc", help="排序")
    w.add_argument("--year", default=None, help="年份或区间")
    w.add_argument("--type", default=None, help="作品类型")
    w.add_argument("--exclude-retracted", action="store_true", help="上游过滤撤稿作品")
    _add_common(w)

    q = sub.add_parser("quota", help="读取上游额度响应头")
    _add_common(q)

    st = sub.add_parser("self-test", help="离线自检：编译黄金用例与守护（不联网、不花额度）")
    _add_common(st)
    return ap


def main(argv=None):
    ap = build_parser()
    args = ap.parse_args(argv)
    if not args.cmd:
        ap.error("需要子命令：search / resolve / grade / export / report / watch / "
                 "quota / self-test")
    set_min_interval(getattr(args, "min_interval", DEFAULT_MIN_INTERVAL))
    ui = UI(args.json)
    if getattr(args, "api_key", None):
        ui.warn("本免费版不实现 API key 接入（能力留给收费版）；"
                "--api-key 的值不会写入任何产物、日志或缓存。")
    try:
        ctx = Ctx(args, ui)
        if args.cmd == "search":
            return cmd_search(args, ui, ctx)
        if args.cmd == "resolve":
            return cmd_resolve(args, ui, ctx)
        if args.cmd == "grade":
            return cmd_grade(args, ui, ctx)
        if args.cmd == "export":
            return cmd_export(args, ui, ctx)
        if args.cmd == "report":
            return cmd_report(args, ui, ctx)
        if args.cmd == "watch":
            return cmd_watch(args, ui, ctx)
        if args.cmd == "quota":
            return cmd_quota(args, ui, ctx)
        if args.cmd == "self-test":
            return cmd_self_test(args, ui, ctx)
        ap.error(f"未知子命令：{args.cmd}")
    except UsageError as exc:
        print(f"错误（用法/输入）：{exc}", file=sys.stderr)
        return EXIT_USAGE
    except BusinessError as exc:
        print(f"错误（业务失败）：{exc}", file=sys.stderr)
        return EXIT_BUSINESS
    except UpstreamError as exc:
        label = "上游限流" if "429" in str(exc) else "上游不可用"
        print(f"错误（{label}）：{exc}", file=sys.stderr)
        return EXIT_UPSTREAM
    except OSError as exc:
        print(f"错误（文件系统）：{exc}", file=sys.stderr)
        return EXIT_USAGE
    except KeyboardInterrupt:
        print("已中断", file=sys.stderr)
        return EXIT_UPSTREAM
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())

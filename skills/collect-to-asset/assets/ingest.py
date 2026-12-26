#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
收藏即资产 · 抓取器（ingest.py）

将收件箱里的链接抓成干净的 Markdown 正文，落到 raw/ 目录，
交给 AI（agent 本身）做结构化提炼，产出 notes/。

设计原则
--------
1. 脚本只做「确定性」的事：抓取、提取正文、写文件、记录状态。
2. 结构化提炼交给 AI —— 不在这里调用任何大模型 API，因此零密钥、零调用费。
3. 只依赖 trafilatura + Python 标准库，不引入其它第三方依赖。

用法
----
  python ingest.py add <url> [<url> ...]     把链接加入收件箱
  python ingest.py add --clip                把剪贴板里的链接加入收件箱（macOS）
  python ingest.py fetch [--limit N] [--url U]   抓取收件箱中待处理的链接
  python ingest.py list                      查看收件箱与处理状态
  python ingest.py pending                   列出已抓取、等待结构的文件
  python ingest.py mark <slug> done          标记某篇已完成结构化
  python ingest.py stats                     统计概况
  python ingest.py doctor                    自检环境（依赖、目录、网络）

所有命令支持 --root 指定知识库根目录，默认 ./收藏即资产
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from html.parser import HTMLParser as HTMLParserBase
from pathlib import Path

# ---------- 常量 ----------

DEFAULT_ROOT = "收藏即资产"
DEFAULT_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
TIMEOUT = 25

# 跟踪参数，抓取前去干净，避免同一篇文章生成多个条目
TRACKING_PREFIXES = ("utm_", "spm", "from", "scene", "srcid", "sharer_", "share_", "mpshare", "ref", "fbclid")

STATE_FILE = ".state.json"


# ---------- 工具函数 ----------

def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def today_str():
    return datetime.now().strftime("%Y-%m-%d")


def clean_url(url: str) -> str:
    """去掉常见的跟踪参数，统一 scheme。"""
    try:
        p = urllib.parse.urlsplit(url.strip())
        if not p.scheme:
            return url.strip()
        kept = [
            (k, v) for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True)
            if not any(k.lower().startswith(pref) for pref in TRACKING_PREFIXES)
        ]
        return urllib.parse.urlunsplit((p.scheme, p.netloc, p.path, urllib.parse.urlencode(kept), ""))
    except Exception:
        return url.strip()


def is_url(s: str) -> bool:
    return bool(re.match(r"^https?://", s.strip(), re.I))


def extract_urls(text: str):
    """从任意文本里抽出所有 URL（微信复制的分享文案也能处理）。"""
    found = re.findall(r"https?://[^\s\u4e00-\u9fff\"'<>，。）]+", text or "")
    return [clean_url(u.rstrip(".,;)")) for u in found]


def slugify(title: str, url: str) -> str:
    base = re.sub(r"[^\w\u4e00-\u9fff]+", "-", (title or "").strip())
    base = re.sub(r"-{2,}", "-", base).strip("-")[:36]
    digest = hashlib.md5(url.encode("utf-8")).hexdigest()[:6]
    return f"{base}-{digest}" if base else f"article-{digest}"


def human_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / 1024 / 1024:.1f} MB"


# ---------- 知识库 ----------

class Library:
    def __init__(self, root: str):
        self.root = Path(root).expanduser().resolve()
        self.raw = self.root / "raw"
        self.notes = self.root / "notes"
        self.reports = self.root / "reports"
        self.inbox = self.root / "inbox.md"
        self.state_path = self.root / STATE_FILE

    def ensure(self):
        for d in (self.root, self.raw, self.notes, self.reports):
            d.mkdir(parents=True, exist_ok=True)
        if not self.inbox.exists():
            self.inbox.write_text(
                "# 收件箱\n\n"
                "> 在微信 / 今日头条 / 浏览器看到好文章，把**链接**粘到下面，每行一条。\n"
                "> 然后让 AI 处理这个文件即可。处理完会在行尾打勾。\n\n"
                "<!-- 格式：- [ ] 链接   # 可选备注 -->\n\n",
                encoding="utf-8",
            )

    # --- 状态 ---

    def load_state(self) -> dict:
        if self.state_path.exists():
            try:
                return json.loads(self.state_path.read_text(encoding="utf-8"))
            except Exception:
                return {}
        return {}

    def save_state(self, state: dict):
        self.state_path.write_text(
            json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8"
        )

    # --- 收件箱 ---

    def read_inbox(self):
        """返回 [(索引, 状态字符, url, 备注)]"""
        if not self.inbox.exists():
            return []
        items = []
        for i, line in enumerate(self.inbox.read_text(encoding="utf-8").splitlines()):
            m = re.match(r"^\s*-\s*\[( |x|~)\]\s*(\S+)\s*(?:#\s*(.*))?$", line)
            if m:
                status, url, note = m.group(1), m.group(2), (m.group(3) or "").strip()
                items.append({"line": i, "status": status, "url": url, "note": note})
        return items

    def add_to_inbox(self, urls, note=""):
        self.ensure()
        text = self.inbox.read_text(encoding="utf-8")
        existing = {it["url"] for it in self.read_inbox()}
        added, skipped = [], []
        lines = []
        for u in urls:
            u = clean_url(u)
            if not is_url(u):
                continue
            if u in existing:
                skipped.append(u)
                continue
            lines.append(f"- [ ] {u}" + (f"   # {note}" if note else ""))
            existing.add(u)
            added.append(u)
        if lines:
            if not text.endswith("\n"):
                text += "\n"
            text += "\n".join(lines) + "\n"
            self.inbox.write_text(text, encoding="utf-8")
        return added, skipped

    def mark_inbox(self, url, status="x"):
        """把收件箱里某条链接的状态标记改掉。"""
        if not self.inbox.exists():
            return
        lines = self.inbox.read_text(encoding="utf-8").splitlines()
        out = []
        for line in lines:
            m = re.match(r"^(\s*-\s*\[)( |x|~)(\]\s*)(\S+)(.*)$", line)
            if m and m.group(4) == url:
                stamp = f"  → ✅ {today_str()}" if status == "x" else ""
                line = f"{m.group(1)}{status}{m.group(3)}{m.group(4)}{m.group(5).split('→ ✅')[0].rstrip()}{stamp}"
            out.append(line)
        self.inbox.write_text("\n".join(out) + "\n", encoding="utf-8")


# ---------- 抓取 ----------

def http_get(url: str) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": DEFAULT_UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        raw = resp.read()
        charset = resp.headers.get_content_charset() or "utf-8"
    try:
        return raw.decode(charset, errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


# --- 零依赖兜底提取器 ---------------------------------------------------
# 当 trafilatura 不可用时使用（不装任何包也能跑通抓取）。
# 质量低于 trafilatura，但对结构规整的页面可用。

class _FallbackExtractor(HTMLParserBase):
    SKIP = {
        "script", "style", "noscript", "svg", "iframe", "nav", "footer",
        "header", "aside", "form", "button", "select", "input", "textarea",
        "video", "audio", "canvas", "template",
    }
    HEAD = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}
    PARA = {
        "p", "div", "section", "article", "main", "ul", "ol", "table", "tr",
        "blockquote", "pre", "figure", "figcaption", "dt", "dd", "hr",
    }

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.skip_depth = 0
        self.buf = []
        self.pending_head = 0

    def _flush(self, mode="p"):
        t = re.sub(r"[ \t\u00a0]+", " ", "".join(self.buf))
        t = re.sub(r"\n{2,}", "\n", t).strip()
        self.buf = []
        if t:
            self.out.append((mode, t))

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip_depth += 1
            return
        if self.skip_depth:
            return
        if tag == "br":
            self.buf.append("\n")
        elif tag in self.HEAD:
            self._flush()
            self.pending_head = self.HEAD[tag]
        elif tag == "li":
            self._flush()
            self.buf.append("• ")
        elif tag == "img":
            d = dict(attrs)
            src = d.get("src") or d.get("data-src") or ""
            if src.startswith("http"):
                self.buf.append(f"![{d.get('alt', '')}]({src})")
        elif tag in self.PARA:
            self._flush()

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skip_depth = max(0, self.skip_depth - 1)
            return
        if self.skip_depth:
            return
        if tag in self.HEAD:
            self._flush(f"h{self.pending_head}")
            self.pending_head = 0
        elif tag in self.PARA or tag == "li":
            self._flush()

    def handle_data(self, data):
        if not self.skip_depth:
            self.buf.append(data)

    def text(self):
        self._flush()
        blocks = []
        for mode, t in self.out:
            blocks.append(("#" * int(mode[1]) + " " + t) if mode.startswith("h") else t)
        md = "\n\n".join(blocks)
        # 丢掉导航/菜单类超短碎片行
        kept = [ln for ln in md.split("\n") if len(ln.strip()) > 1]
        return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()


def _extract_fallback(html: str) -> str:
    p = _FallbackExtractor()
    try:
        p.feed(html)
    except Exception:
        pass
    return p.text()


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


def extract_article(html: str, url: str) -> dict:
    """提取正文。优先 trafilatura，不可用时回退到内置提取器。"""
    meta = {}
    text = ""
    engine = "builtin"

    try:
        import trafilatura

        text = trafilatura.extract(
            html,
            url=url,
            output_format="markdown",
            include_links=True,
            include_images=True,
            include_formatting=True,
            with_metadata=False,
            favor_precision=False,
        ) or ""
        if text:
            engine = "trafilatura"
        try:
            m = trafilatura.extract_metadata(html)
            if m:
                meta = {
                    "title": (m.title or "").strip(),
                    "author": (m.author or "").strip(),
                    "site": (m.sitename or "").strip(),
                    "date": (m.date or "").strip(),
                }
        except Exception:
            pass
    except ImportError:
        pass

    # trafilatura 缺失或结果太短 → 用内置兜底
    fb = ""
    if not text or len(_norm(text)) < 120:
        fb = _extract_fallback(html)
        if len(_norm(fb)) > len(_norm(text)):
            text = fb
            engine = "builtin"

    if not meta.get("title"):
        t = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
        meta["title"] = re.sub(r"\s+", " ", t.group(1)).strip() if t else ""

    if not meta.get("site"):
        meta["site"] = urllib.parse.urlsplit(url).netloc

    meta["text"] = text
    meta["engine"] = engine
    meta["wordcount"] = len(_norm(text))
    return meta



def fetch_one(url: str, lib: Library):
    """抓取单篇，写入 raw/，返回结果字典。"""
    started = time.time()
    result = {"url": url, "ok": False, "error": "", "slug": "", "title": "", "wordcount": 0, "path": ""}
    try:
        html = http_get(url)
    except urllib.error.HTTPError as e:
        result["error"] = f"HTTP {e.code}"
        return result
    except Exception as e:
        result["error"] = f"{type(e).__name__}: {e}"
        return result

    try:
        art = extract_article(html, url)
    except Exception as e:
        result["error"] = f"提取失败 {type(e).__name__}: {e}"
        return result

    if not art["text"] or art["wordcount"] < 60:
        result["error"] = f"正文过短或为空（{art['wordcount']} 字），可能被反爬或需登录"
        return result

    slug = slugify(art["title"], url)
    out = lib.raw / f"{slug}.md"
    front = [
        "---",
        f'title: "{art["title"].replace(chr(34), chr(39))}"',
        f'url: "{url}"',
        f'author: "{art.get("author", "")}"',
        f'site: "{art.get("site", "")}"',
        f'published: "{art.get("date", "")}"',
        f'fetched_at: "{now_str()}"',
        f"wordcount: {art['wordcount']}",
        f"extractor: {art.get('engine', '')}",
        "status: raw",
        "---",
        "",
        f"# {art['title']}",
        "",
        f"> 来源：{art.get('site', '')} ｜ 原文：{url}",
        "",
        art["text"],
        "",
    ]
    out.write_text("\n".join(front), encoding="utf-8")

    result.update(
        ok=True, slug=slug, title=art["title"], wordcount=art["wordcount"],
        path=str(out), elapsed=round(time.time() - started, 1),
    )
    return result


# ---------- 命令 ----------

def cmd_add(args, lib: Library):
    lib.ensure()
    urls = []
    if args.clip:
        try:
            txt = subprocess.run(["pbpaste"], capture_output=True, text=True, timeout=10).stdout
            urls += extract_urls(txt)
        except Exception as e:
            print(f"读取剪贴板失败：{e}")
    urls += [u for u in (args.url or []) if is_url(u)]
    if not urls:
        print("没有找到可用的链接。用法：ingest.py add https://...  或  ingest.py add --clip")
        return 1
    added, skipped = lib.add_to_inbox(urls, note=args.note or "")
    print(f"✅ 新增 {len(added)} 条")
    for u in added:
        print(f"   + {u}")
    if skipped:
        print(f"⏭  已在收件箱中，跳过 {len(skipped)} 条")
    print(f"\n收件箱：{lib.inbox}")
    return 0


def cmd_fetch(args, lib: Library):
    lib.ensure()
    state = lib.load_state()

    targets = []
    if args.url:
        targets = [(u, u) for u in args.url]
    else:
        for it in lib.read_inbox():
            if it["status"] in (" ", "~"):
                if it["url"] in state and state[it["url"]].get("status") == "done":
                    continue
                targets.append((it["url"], it["url"]))
    if args.limit:
        targets = targets[: args.limit]

    if not targets:
        print("收件箱没有待抓取的链接。")
        print("先用 `ingest.py add <url>` 添加。")
        return 0

    print(f"开始抓取 {len(targets)} 篇…\n")
    ok_list, fail_list = [], []
    for i, (url, _) in enumerate(targets, 1):
        print(f"[{i}/{len(targets)}] {url[:88]}")
        res = fetch_one(url, lib)
        if res["ok"]:
            print(f"    ✅ {res['title'][:52]}  ({res['wordcount']} 字, {res['elapsed']}s)")
            print(f"       → raw/{res['slug']}.md")
            ok_list.append(res)
            lib.mark_inbox(url, "~")
            state[url] = {
                "status": "fetched", "slug": res["slug"], "title": res["title"],
                "wordcount": res["wordcount"], "fetched_at": now_str(), "path": res["path"],
            }
        else:
            print(f"    ❌ {res['error']}")
            fail_list.append(res)
            state[url] = {"status": "failed", "error": res["error"], "fetched_at": now_str()}
    lib.save_state(state)

    print("\n" + "=" * 62)
    print(f"成功 {len(ok_list)} 篇 ｜ 失败 {len(fail_list)} 篇")
    if fail_list:
        print("\n失败的链接（多为需要登录、反爬或已删除）：")
        for r in fail_list:
            print(f"  - {r['url'][:76]}\n    {r['error']}")

    if ok_list:
        print("\n" + "-" * 62)
        print("接下来：以下文件等待结构化（由 AI 逐篇提炼）")
        print("-" * 62)
        for r in ok_list:
            print(f"  raw/{r['slug']}.md\t{r['title'][:40]}")
    return 0


def cmd_pending(args, lib: Library):
    state = lib.load_state()
    rows = [(k, v) for k, v in state.items() if v.get("status") == "fetched"]
    if not rows:
        print("没有等待结构化的文件。")
        return 0
    print(f"等待结构化：{len(rows)} 篇\n")
    for url, v in rows:
        p = Path(v.get("path", ""))
        exists = "✅" if p.exists() else "⚠️ 文件缺失"
        print(f"{exists}  {v.get('slug')}")
        print(f"      {v.get('title', '')}")
        print(f"      {url}")
        print()


def cmd_mark(args, lib: Library):
    state = lib.load_state()
    hit = 0
    for url, v in state.items():
        if v.get("slug") == args.slug or url == args.slug:
            v["status"] = args.status
            v["marked_at"] = now_str()
            lib.mark_inbox(url, "x" if args.status == "done" else "~")
            hit += 1
    lib.save_state(state)
    if hit:
        print(f"✅ 已标记 {args.slug} → {args.status}（{hit} 条）")
    else:
        print(f"未找到 {args.slug}")
        return 1
    return 0


def cmd_list(args, lib: Library):
    items = lib.read_inbox()
    if not items:
        print("收件箱是空的。")
        return 0
    marks = {" ": "待抓取", "~": "已抓取待结构化", "x": "已完成"}
    print(f"收件箱共 {len(items)} 条：\n")
    for it in items:
        print(f"[{marks.get(it['status'], '?')}] {it['url'][:86]}")
        if it["note"]:
            print(f"           备注：{it['note']}")
    return 0


def cmd_stats(args, lib: Library):
    state = lib.load_state()
    raw_files = list(lib.raw.glob("*.md"))
    note_files = list(lib.notes.glob("*.md"))
    raw_bytes = sum(f.stat().st_size for f in raw_files)
    note_bytes = sum(f.stat().st_size for f in note_files)
    by = {}
    for v in state.values():
        by[v.get("status", "?")] = by.get(v.get("status", "?"), 0) + 1
    print(f"知识库：{lib.root}\n")
    print(f"  收件箱      {len(lib.read_inbox())} 条链接")
    print(f"  原始正文    {len(raw_files)} 篇  ({human_size(raw_bytes)})")
    print(f"  结构化笔记  {len(note_files)} 篇  ({human_size(note_bytes)})")
    print(f"  累计抓取字数 {sum(v.get('wordcount', 0) for v in state.values()):,} 字")
    if by:
        print("\n  状态分布：" + "，".join(f"{k} {v}" for k, v in sorted(by.items())))
    if raw_files:
        rate = f"{len(note_files) / len(raw_files) * 100:.0f}%"
        print(f"\n  资产化率    {rate}（结构化笔记 / 原始正文）")
    return 0


def cmd_doctor(args, lib: Library):
    print("环境自检\n" + "-" * 40)
    print(f"Python      {sys.version.split()[0]}")
    try:
        import trafilatura
        print(f"trafilatura {trafilatura.__version__}  ✅（正文提取质量最佳）")
    except ImportError:
        print("trafilatura 未安装  ○（不影响使用，将启用内置提取器）")
        print(f"  想提升提取质量可执行：{sys.executable} -m pip install trafilatura")
    print(f"知识库根目录 {lib.root}")
    lib.ensure()
    for d in (lib.raw, lib.notes, lib.reports):
        print(f"  {d.name}/  {'✅ 存在' if d.exists() else '❌ 缺失'}")
    print(f"  收件箱        {'✅' if lib.inbox.exists() else '将自动创建'}")
    print("\n抓取能力自检（尝试 example.com）…")
    res = fetch_one("https://example.com", lib)
    if res["ok"]:
        print("  ✅ 抓取与提取均正常")
    elif "过短" in res["error"] or "空" in res["error"]:
        print("  ✅ 网络通畅、提取器可用（example.com 是占位页，正文本身就短）")
    else:
        print(f"  ❌ {res['error']}")
    return 0


# ---------- 入口 ----------

def main():
    ap = argparse.ArgumentParser(
        prog="ingest.py",
        description="收藏即资产 · 把链接抓成干净的 Markdown，交给 AI 结构化成个人知识资产",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--root", default=DEFAULT_ROOT, help=f"知识库根目录（默认 {DEFAULT_ROOT}）")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("add", help="把链接加入收件箱")
    p.add_argument("url", nargs="*", help="一个或多个链接")
    p.add_argument("--clip", action="store_true", help="从剪贴板读取（macOS）")
    p.add_argument("--note", default="", help="给这批链接加一条备注")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("fetch", help="抓取收件箱中待处理的链接")
    p.add_argument("--limit", type=int, default=0, help="最多抓几篇（0=全部）")
    p.add_argument("--url", nargs="*", help="直接抓指定链接，不看收件箱")
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("list", help="查看收件箱")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("pending", help="列出等待结构化的文件")
    p.set_defaults(func=cmd_pending)

    p = sub.add_parser("mark", help="标记某篇的处理状态")
    p.add_argument("slug")
    p.add_argument("status", choices=["fetched", "done", "failed"])
    p.set_defaults(func=cmd_mark)

    p = sub.add_parser("stats", help="统计概况")
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser("doctor", help="环境自检")
    p.set_defaults(func=cmd_doctor)

    args = ap.parse_args()
    if not getattr(args, "func", None):
        ap.print_help()
        return 0
    lib = Library(args.root)
    return args.func(args, lib) or 0


if __name__ == "__main__":
    sys.exit(main())

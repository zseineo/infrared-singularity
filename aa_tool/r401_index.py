"""やる夫まとめ索引站 rss.r401.net 的作者頁／作品頁解析（自動翻譯「作者頁」模式用）。

作者頁 ``/yaruo/authors/<id>`` 的第一頁列出該作者在各まとめ站的所有作品（同一部作品
被幾個站收錄就有幾筆）；作品頁 ``/yaruo/categories/<id>`` 列出該站每一話的外部網址，
話數與「完結」標籤只有作品頁才有。本模組只負責解析、去重複與挑版本，不含 UI；
抓網頁一律由呼叫端傳入 ``fetch(url) -> html``，方便離線測試。
"""
from __future__ import annotations

import difflib
import html
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import urljoin

from aa_tool.text_extraction import main_chapter_number

_BASE = "https://rss.r401.net"
_AUTHOR_URL_RE = re.compile(
    r"^https?://rss\.r401\.net/yaruo/authors/(\d+)/?(?:[?#].*)?$", re.I)

_HEAD_RE = re.compile(r'<h2 class="item-list-h2">(.*?)</h2>', re.S)
_WORK_RE = re.compile(
    r'<a href="/yaruo/categories/(\d+)">(.*?)</a>'
    r'.*?href="/yaruo/sites/\d+">(.*?)</a>'
    r'.*?class="item-date">(.*?)</div>', re.S)
_TAG_RE = re.compile(r'href="/yaruo/tags/\d+">(.*?)</a>', re.S)
_CHAPTER_RE = re.compile(
    r'<a [^>]*class="exlink"[^>]*href="([^"]+)"[^>]*>(.*?)</a>'
    r'.*?class="item-date">(.*?)</div>', re.S)
_PAGE_RE = re.compile(r'href="/yaruo/categories/\d+\?[^"]*?page=(\d+)')
_DATE_RE = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日")

# 標題裡的【…】／[…]：多半是「R-18」「安価」之類的標註，各站寫法不一，比對時去掉
_BRACKET_RE = re.compile(r"【[^】]*】|\[[^\]]*\]")
# 合集：一筆裡裝了作者的各種短篇／投下，內容常與單獨列出的作品重複
_COLLECTION_RE = re.compile(r"◆|作品集|投下所|短編|雑談所")
_SIMILAR_RATIO = 0.85


@dataclass
class Version:
    """某個まとめ站收錄的一個版本（作者頁的一筆）。"""
    cat_id: str
    title: str
    site: str
    date: str                       # YYYY-MM-DD（可直接比大小）；讀不到為空字串
    count: "int | None" = None      # 話數；None＝還沒讀到作品頁（或讀取失敗）
    complete: bool = False          # 有「完結」標籤
    error: str = ""                 # 作品頁讀取失敗的原因


@dataclass
class Work:
    """去重複後的一部作品：同名的各版本。"""
    key: str
    versions: "list[Version]" = field(default_factory=list)
    collection: bool = False        # 作品集／投下所之類的合集
    similar: "list[str]" = field(default_factory=list)   # 標題相近的其他作品


def author_id(url: str) -> str:
    """作者頁網址的作者編號；不是作者頁網址時回空字串。"""
    m = _AUTHOR_URL_RE.match((url or "").strip())
    return m.group(1) if m else ""


def is_author_url(url: str) -> bool:
    return bool(author_id(url))


def _text(fragment: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", "", fragment)).split())


def _date(fragment: str) -> str:
    m = _DATE_RE.search(fragment)
    return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}" if m else ""


def _item_list(page_html: str) -> str:
    """``id="item-list"`` 之後的清單區塊（避開側欄與麵包屑裡的同類連結）。"""
    i = page_html.find('id="item-list"')
    if i < 0:
        return ""
    j = page_html.find("</main>", i)
    return page_html[i:j if j > 0 else len(page_html)]


# ── 作者頁 ──

def parse_author_page(page_html: str) -> "tuple[str, list[Version]]":
    """解析作者頁，回傳 (作者名, 各筆作品)，順序同頁面（新→舊）。"""
    m = _HEAD_RE.search(page_html)
    items = [Version(cid, _text(t), _text(site), _date(d))
             for cid, t, site, d in _WORK_RE.findall(_item_list(page_html))]
    return (_text(m.group(1)) if m else ""), items


def fetch_author(url: str, fetch: Callable[[str], str]) -> "tuple[str, list[Version]]":
    """抓作者頁第一頁。網址的查詢字串一律去掉：第一頁才是「全部作品」，
    ``?page=2`` 之後是按日期列的更新記錄，不是作品清單的下一頁。"""
    aid = author_id(url)
    if not aid:
        raise ValueError("不是 rss.r401.net 的作者頁網址")
    name, items = parse_author_page(fetch(f"{_BASE}/yaruo/authors/{aid}"))
    if not items:
        raise ValueError("作者頁裡找不到任何作品（網頁結構可能改版）")
    return name, items


# ── 去重複 ──

def title_key(title: str) -> str:
    """比對同名用：全半形統一，去掉【…】標註、空白與所有標點符號，不分大小寫。"""
    t = unicodedata.normalize("NFKC", title)
    core = _BRACKET_RE.sub("", t)
    for s in (core, t):   # 整個標題都在括號裡時去完會變空 → 用原標題
        k = re.sub(r"[\W_]+", "", s).lower()
        if k:
            return k
    return t.strip().lower()


def group_works(items: "list[Version]") -> "list[Work]":
    """同名的歸成一部，順序依各作品第一次出現的位置；並標出合集與標題相近的作品。

    標題只是相近的**不合併**：續篇（「…」與「…アフター」）與錯字／改題在字面上分不出來，
    合併錯了會少翻一部，所以只標記讓使用者自己決定。
    """
    works: "dict[str, Work]" = {}
    for v in items:
        k = title_key(v.title)
        works.setdefault(k, Work(k)).versions.append(v)
    out = list(works.values())
    for w in out:
        w.collection = any(_COLLECTION_RE.search(v.title) for v in w.versions)
    singles = [w for w in out if not w.collection]
    for i, a in enumerate(singles):
        for b in singles[i + 1:]:
            if difflib.SequenceMatcher(None, a.key, b.key).ratio() >= _SIMILAR_RATIO:
                a.similar.append(b.versions[0].title)
                b.similar.append(a.versions[0].title)
    return out


def best_version(work: Work) -> Version:
    """同名的各版本挑一個：有完結標籤 → 話數較多 → 日期較新（依序比，前者相同才比後者）。"""
    return max(work.versions, key=lambda v: (v.complete, v.count or 0, v.date))


# ── 作品頁 ──

def category_url(cat_id: str, page: int = 1) -> str:
    """作品頁網址（舊→新）。"""
    return (f"{_BASE}/yaruo/categories/{cat_id}?order=a"
            + (f"&page={page}" if page > 1 else ""))


def parse_category_page(page_html: str) -> "tuple[list[str], list[tuple[str, str]], int]":
    """解析作品頁，回傳 (標籤, [(話標題, 外部網址)], 末頁頁碼)。"""
    i = page_html.find('id="item-list"')
    tags = [_text(t) for t in _TAG_RE.findall(page_html[:i if i > 0 else 0])]
    chapters = [(_text(t), urljoin(_BASE, html.unescape(u)))
                for u, t, _d in _CHAPTER_RE.findall(_item_list(page_html))]
    last = max((int(p) for p in _PAGE_RE.findall(page_html)), default=1)
    return tags, chapters, last


def load_version_info(v: Version, fetch: Callable[[str], str]) -> None:
    """讀作品頁，填入 ``count``／``complete``（最多抓兩頁：第一頁與末頁）。

    每頁筆數固定，話數＝第一頁筆數×(末頁−1)＋末頁筆數，不必把中間各頁都抓下來。
    失敗時寫進 ``error``，不丟例外（一部讀不到不該讓整份清單打不開）。
    """
    try:
        tags, chapters, last = parse_category_page(fetch(category_url(v.cat_id)))
        n = len(chapters)
        if last > 1:
            n = n * (last - 1) + len(
                parse_category_page(fetch(category_url(v.cat_id, last)))[1])
        v.count, v.complete, v.error = n, "完結" in tags, ""
    except Exception as e:  # noqa: BLE001
        v.error = str(e).split("\n")[0] or type(e).__name__


def fetch_chapters(cat_id: str, fetch: Callable[[str], str]) -> "list[tuple[str, str]]":
    """某作品全部的話 [(話標題, 外部網址)]，由第一話到最新一話，重複網址只留第一個。"""
    _tags, chapters, last = parse_category_page(fetch(category_url(cat_id)))
    for p in range(2, last + 1):
        chapters += parse_category_page(fetch(category_url(cat_id, p)))[1]
    seen: "set[str]" = set()
    uniq = []
    for t, u in chapters:
        if u not in seen:
            seen.add(u)
            uniq.append((t, u))
    return sort_chapters(uniq)


def sort_chapters(chapters: "list[tuple[str, str]]") -> "list[tuple[str, str]]":
    """索引站依收錄日期排序，偶有話數錯位（第22話之後才是第2話）→ 依話數重排。

    只在每一話都讀得出話數、而且話數不重複時才重排：有番外、前後編或分部重新
    計數（第1部第3話…第2部第3話）時話數不能代表順序，維持日期順序。
    """
    nums = [main_chapter_number(t) for t, _u in chapters]
    if None in nums or len(set(nums)) != len(nums):
        return chapters
    return [c for _n, c in sorted(zip(nums, chapters), key=lambda x: x[0])]

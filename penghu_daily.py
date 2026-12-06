#!/usr/bin/env python3
"""
penghu_daily.py — 每日蒐集「澎湖」相關資訊，輸出成 JSON（每天一個檔）。

來源類型：news 新聞 / gov 公家機關 / video 影片 / blog 部落格 / social 社群

用法：
  python penghu_daily.py --days 14                 # 回補 14 天（含今天）
  python penghu_daily.py --estimate --days 14      # 只統計量，不寫檔
  python penghu_daily.py                           # 每日排程：預設抓最近 4 天（重疊去重）
  python penghu_daily.py --since 2026-11-01 --until 2026-11-30
  python penghu_daily.py --sources news,video

環境：所有來源都免 API key。
  - 影片走 YouTube 搜尋頁解析；若之後有 YOUTUBE_API_KEY 會自動改用官方 API（更穩）
  - 部落格若設了 BRAVE_API_KEY 會加開 Brave 搜尋，否則只剩 Google News 收錄量（偏少）
依賴：pip install requests feedparser beautifulsoup4
"""
import argparse
import hashlib
import html
import json
import logging
import os
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from urllib.parse import parse_qsl, quote, urlencode, urlparse, urlunparse

import feedparser
import requests
from bs4 import BeautifulSoup

import topics

ENV_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")


def load_env(path=None):
    """讀專案根目錄的 .env（KEY=VALUE）；已存在的環境變數優先，不會被覆蓋。"""
    path = path or ENV_FILE
    if not os.path.exists(path):
        return
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and v and not os.getenv(k):
            os.environ[k] = v


load_env()

TZ = timezone(timedelta(hours=8))
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
SLEEP = 0.8

# 強關鍵字：單獨出現就算澎湖相關
KEYWORDS_STRONG = ["澎湖", "菊島", "馬公"]
# 弱關鍵字：必須接「島/鄉/村/嶼」才算（避免「吉貝兒」「七美與計分板」這類誤判）
KEYWORDS_WEAK = re.compile(r"(七美|望安|西嶼|白沙|湖西|吉貝|虎井|桶盤|目斗)(島|鄉|村|嶼|嶼燈塔)")

CFG = {
    # 新聞：Google News 不吃 after:/before: 日期運算子，改成抓回來自己按日期過濾
    "gnews_news_queries": ["澎湖", "馬公", "澎湖縣政府", "澎湖 旅遊", "澎湖 活動",
                           "澎湖 交通", "澎湖 航班", "澎湖 美食", "吉貝", "七美", "望安", "西嶼"],
    "cna_feeds": ["https://feeds.feedburner.com/rsscna/local"],
    # 公家機關：縣府官方 RSS（最新消息、活動訊息）+ 澎管處最新消息列表
    "gov_rss_feeds": [
        ("https://www.penghu.gov.tw/NwsRss?websiteid=ch&menuid=10088", "澎湖縣政府"),
        ("https://www.penghu.gov.tw/ActiveRss?websiteid=ch&menuid=10146", "澎湖縣政府"),
    ],
    "gov_nsa_list": "https://www.penghu-nsa.gov.tw/ActivitiesListC001210.aspx",
    "gov_skip_title_prefix": ("【轉知】", "[轉知]"),
    "gov_domains_hint": ("penghu.gov.tw", "penghu-nsa.gov.tw", "gov.tw"),
    # 影片（搜尋頁每組關鍵字只回約 20 支，靠多組關鍵字擴大覆蓋）
    "youtube_queries": ["澎湖", "澎湖 旅遊", "澎湖 美食", "澎湖 景點", "澎湖 vlog",
                        "澎湖 花火節", "澎湖 民宿", "馬公", "吉貝", "七美", "望安",
                        "澎湖 自由行", "澎湖 三天兩夜", "澎湖 海鮮"],
    # 部落格
    "gnews_blog_queries": ["澎湖 景點", "澎湖 三天兩夜", "澎湖 民宿", "澎湖 行程", "澎湖 自由行"],
    "blog_sites": ["pixnet.net", "vocus.cc", "blogspot.com", "medium.com", "matters.town",
                   "wordpress.com", "blog.udn.com", "potatomedia.co", "tumblr.com"],
    "brave_pages": 3,
    # 免 key 的部落格源：Medium 標籤 feed、WordPress.com 公開搜尋 API
    "medium_tags": ["澎湖", "penghu"],
    "wp_terms": ["澎湖 旅遊", "澎湖 景點", "澎湖 美食", "澎湖 民宿", "澎湖 行程"],
    # 人氣榜：影片用 YouTube API 依觀看數排序（需要 YOUTUBE_API_KEY），部落格用 Brave 搜尋排名 + 頁面人氣數
    "youtube_popular_queries": ["澎湖 旅遊", "澎湖 景點", "澎湖 美食", "澎湖 自由行",
                                "澎湖 三天兩夜", "澎湖 vlog", "澎湖 花火節", "澎湖 跳島",
                                "澎湖 浮潛", "七美 一日遊", "望安 旅遊", "吉貝 水上活動",
                                "澎湖北環", "澎湖南環", "澎湖 民宿 開箱"],
    "youtube_popular_days": 365,
    "blog_queries": ["澎湖 景點", "澎湖 三天兩夜", "澎湖 民宿", "澎湖 美食", "澎湖 自由行", "澎湖 離島"],
    "blog_metric_max": 30,      # 每次最多去文章頁抓幾篇的人氣數（每篇一個請求）
    "rankings_top": 100,
    "media_on_blog": ["penghudaily", "phdaily", "penghunews"],
    # 有提供 CSV/RSS 的站點就放這裡（(網址, 名稱, 類型)），沒填也不影響
    "extra_feeds": [
        ("https://penghudaily.blogspot.com/feeds/posts/default", "澎湖日報", "news"),
        ("https://decing.tw/feed/", "decing.tw", "blog"),
        # 澎湖旅遊部落客的 WordPress RSS（只留標題/摘要命中關鍵字的文章）
        ("https://bobbytravel.tw/feed/", "波比看世界", "blog"),
        ("https://bobowin.blog/feed/", "BoboWin", "blog"),
        ("https://kenalice.tw/feed/", "Ken&Alice 玩樂誌", "blog"),
        ("https://mimigo.tw/feed/", "Mimi韓", "blog"),
        ("https://dongandwilliam.tw/feed/", "D&W黑白雙搭", "blog"),
    ],
    # 台灣旅遊部落客的 WordPress 站：用 WP REST API 撈「澎湖」分類文章（有日期、數量多）
    "wp_sites": ["bobbytravel.tw", "mimigo.tw", "dongandwilliam.tw", "kenalice.tw",
                 "decing.tw", "bobowin.blog", "maggieblog.tw"],
    "seeds_file": os.path.join(os.path.dirname(os.path.abspath(__file__)), "seeds.json"),
    "pool_cap": 120,            # 影片與部落格池各自的上限
    # 社群（PTT 澎湖板已停更，主力靠其他看板搜尋）
    "ptt_boards_index": ["PH-sea"],
    "ptt_search_boards": ["Travel", "Food", "Lifeismoney", "EatToDie", "Kaohsiung",
                          "Tainan", "WomenTalk"],
    "ptt_max_pages": 3,
}

BLOG_DOMAINS = tuple(CFG["blog_sites"])
VIDEO_DOMAINS = ("youtube.com", "youtu.be")
SOCIAL_DOMAINS = ("facebook.com", "threads.net", "instagram.com", "x.com", "twitter.com", "ptt.cc", "reddit.com", "dcard.tw")

log = logging.getLogger("penghu")
ERRORS = []  # 每次請求失敗都記錄，main 用來判斷「0 筆是真的沒有，還是被擋」

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": UA, "Accept-Language": "zh-TW,zh;q=0.9"})


# ───────────────────────── 共用工具 ─────────────────────────
def http_get(url, **kw):
    headers = {**kw.pop("headers", {})}
    last = None
    for i in range(3):
        try:
            r = SESSION.get(url, headers=headers, timeout=30, **kw)
            if r.status_code == 429:
                last = requests.RequestException("429 Too Many Requests")
                time.sleep(5 * (i + 1))
                continue
            r.raise_for_status()
            time.sleep(SLEEP)
            return r
        except requests.RequestException as e:
            resp = getattr(e, "response", None)
            body = resp.text[:200].replace("\n", " ") if resp is not None else ""
            last = RuntimeError(f"{e} | {body}" if body else str(e))  # 保留 API 回應，才分得出配額或被擋
            time.sleep(2 * (i + 1))
    raise last if last else requests.RequestException("unknown error")


def safe(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except Exception as e:  # noqa: BLE001
        log.warning("%s 失敗：%s", getattr(fn, "__name__", "call"), str(e)[:200])
        ERRORS.append(str(e))
        return None


def norm_url(u):
    p = urlparse(u)
    q = [(k, v) for k, v in parse_qsl(p.query)
         if not k.lower().startswith(("utm_", "fbclid", "gclid", "ref", "cmpid"))]
    path = p.path.rstrip("/") or "/"
    return urlunparse((p.scheme, p.netloc.lower(), path, "", urlencode(q), ""))


def clean_text(html, limit=400):
    t = BeautifulSoup(html or "", "html.parser").get_text(" ", strip=True)
    return re.sub(r"\s+", " ", t)[:limit]


def domain_of(u):
    return (urlparse(u).netloc or "").lower().removeprefix("www.")


def classify(domain, default="news"):
    if domain.endswith(".gov.tw") or domain in CFG["gov_domains_hint"]:
        return "gov"
    if domain.endswith(VIDEO_DOMAINS):
        return "video"
    if any(domain == d or domain.endswith("." + d) for d in SOCIAL_DOMAINS):
        return "social"  # Google News 偶爾會收錄 FB 貼文（例如氣象署特報）
    # 澎湖日報等「媒體開在 blogspot 上」的不算個人部落格
    if any(m in domain for m in CFG["media_on_blog"]):
        return "news"
    if domain.endswith(BLOG_DOMAINS):
        return "blog"
    return default


def struct_to_dt(st):
    return datetime(*st[:6], tzinfo=timezone.utc).astimezone(TZ) if st else None


def _dedup_by_id(items):
    """同一個 id 只留一筆（多組 query 會重複命中，保留觀看數較高者）"""
    best = {}
    for it in items:
        old = best.get(it["id"])
        if not old or (it["extra"].get("views") or 0) > (old["extra"].get("views") or 0):
            best[it["id"]] = it
    return list(best.values())


def make_item(source_type, source_name, title, url, published, summary="", query="", extra=None):
    nu = norm_url(url)
    return {
        "id": hashlib.sha1(nu.encode()).hexdigest()[:16],
        "source_type": source_type,
        "source_name": source_name,
        "title": re.sub(r"\s+", " ", (title or "")).strip(),
        "url": url,
        "published_at": published.isoformat(timespec="seconds") if published else None,
        "summary": summary,
        "query": query,
        "fetched_at": datetime.now(TZ).isoformat(timespec="seconds"),
        "extra": extra or {},
    }


# ── 內容生命週期：新聞有時效、玩法沒有 ─────────────────────────────
GOV_TIMED_KW = ("公告", "管制", "補助", "報名", "活動", "停航", "停駛", "延期",
                "徵件", "招標", "說明會", "封閉", "停水", "停電", "抽籤",
                "申請", "受理", "截止", "開幕", "施放", "交通疏導")

EXPIRY_PATS = [
    r"至\s*(\d{1,3})\s*[/月]\s*(\d{1,2})\s*日?(?:止|前)?",
    r"(?:截止|截止日|受理至|報名至)[:：]?\s*(\d{1,3})\s*[/月]\s*(\d{1,2})",
    r"(\d{1,3})\s*[/月]\s*(\d{1,2})\s*日?\s*(?:前|截止|止)",
    r"活動(?:期間|日期)[:：]?\s*(\d{1,3})\s*[/月]\s*(\d{1,2})",
]


def extract_expiry(title, summary, base_day):
    """從標題／摘要抓「至 12/20」「12月20日截止」這種結束日；抓不到回 None。
    只認帶「至／截止／前／止／期間」的日期，避免把新聞裡的事件日誤當期限。"""
    text = "%s %s" % (title or "", (summary or "")[:600])
    for pat in EXPIRY_PATS:
        m = re.search(pat, text)
        if not m:
            continue
        mon, day = int(m.group(1)), int(m.group(2))
        if mon > 12 or day > 31:      # 可能是 115/12/20 的民國年格式，交給下面處理
            continue
        try:
            y = date.fromisoformat(base_day).year if base_day else datetime.now(TZ).year
            d = date(y, mon, day)
        except ValueError:
            continue
        # 月份比發文月小很多 → 應是隔年（例如 12 月發文寫「至 2/28」）
        base = date.fromisoformat(base_day) if base_day else datetime.now(TZ).date()
        if (base - d).days > 60:
            d = date(y + 1, mon, day)
        return d
    m = re.search(r"(\d{3})/(\d{1,2})/(\d{1,2})", text)   # 民國 115/12/20
    if m:
        y = int(m.group(1))
        if 100 <= y <= 200:
            try:
                return date(y + 1911, int(m.group(2)), int(m.group(3)))
            except ValueError:
                return None
    return None


def annotate_lifecycle(it):
    """標記 evergreen（常青）與 expires_at（失效日），首頁靠這兩個欄位分層"""
    t = it.get("source_type")
    title = it.get("title") or ""
    if t in ("blog", "video"):
        ever = True
    elif t in ("news", "social"):
        ever = False
    else:                                  # gov：公告類有時效，其餘視為常設資訊
        ever = not any(k in title for k in GOV_TIMED_KW)
    it["evergreen"] = ever
    if ever:
        it.pop("expires_at", None)
        return it
    d = extract_expiry(title, it.get("summary") or "", (it.get("published_at") or "")[:10])
    if d:
        it["expires_at"] = d.isoformat()
    return it


def is_active(it, today=None, fresh_days=2):
    """還在首頁有效期內：常青永遠有效；有時效的看 expires_at，沒有就用最近幾天"""
    today = today or datetime.now(TZ).date()
    if it.get("evergreen"):
        return True
    exp = it.get("expires_at")
    if exp:
        try:
            return date.fromisoformat(exp) >= today
        except ValueError:
            pass
    pub = (it.get("published_at") or "")[:10]
    try:
        return (today - date.fromisoformat(pub)).days <= fresh_days
    except ValueError:
        return False


def has_keyword(item):
    text = item["title"] + " " + item["summary"]
    return any(k in text for k in KEYWORDS_STRONG) or bool(KEYWORDS_WEAK.search(text))


def in_window(item, start, end):
    if not item["published_at"]:
        return False
    d = datetime.fromisoformat(item["published_at"]).date()
    return start <= d <= end


def roc_to_date(s):
    """'115-11-24' → date(2026,11,24)"""
    m = re.match(r"(\d{2,3})-(\d{1,2})-(\d{1,2})", s)
    if not m:
        return None
    y = int(m.group(1))
    return date(y + 1911 if y < 1000 else y, int(m.group(2)), int(m.group(3)))


def rel_time_to_dt(txt, now=None):
    """YouTube 的 '3 天前' / '1 小時前' → datetime"""
    now = now or datetime.now(TZ)
    m = re.search(r"(\d+)\s*(秒|分鐘|小時|天|週|個月|年)前", txt or "")
    if not m:
        return None
    n, unit = int(m.group(1)), m.group(2)
    delta = {"秒": timedelta(seconds=n), "分鐘": timedelta(minutes=n), "小時": timedelta(hours=n),
             "天": timedelta(days=n), "週": timedelta(weeks=n), "個月": timedelta(days=30 * n),
             "年": timedelta(days=365 * n)}[unit]
    return now - delta


# ───────────────────────── 新聞（Google News RSS + 中央社地方） ─────────────────────────
def gnews(query, start, end, default_type="news"):
    url = ("https://news.google.com/rss/search?q=" + quote(query)
           + "&hl=zh-TW&gl=TW&ceid=TW:zh-Hant")
    r = http_get(url)
    feed = feedparser.parse(r.content)
    if len(feed.entries) >= 95:
        log.warning("Google News「%s」達 ~100 則上限，較舊的文章可能已被截掉", query)
    out = []
    for e in feed.entries:
        src = getattr(e, "source", None)
        src_name = getattr(src, "title", "") if src else ""
        src_dom = domain_of(getattr(src, "href", "")) if src else ""
        title = e.title
        if src_name and title.endswith(" - " + src_name):
            title = title[: -len(src_name) - 3]
        extra = {"domain": src_dom}
        if src_name == "LINE TODAY" and " | " in title:  # 聚合平台：標題尾巴才是真正的媒體
            title, outlet = title.rsplit(" | ", 1)
            extra.update({"aggregator": "LINE TODAY", "outlet": outlet.strip()})
            src_name = outlet.strip()
        out.append(make_item(classify(src_dom, default_type), src_name or src_dom or "Google News",
                             title, e.link, struct_to_dt(getattr(e, "published_parsed", None)),
                             clean_text(getattr(e, "summary", "")), query, extra))
    return out


def rss_items(url, name, stype, require_kw=False):
    """固定 RSS 來源（有日期的部落格/地方媒體）"""
    r = safe(http_get, url)
    if not r:
        return []
    out = []
    for e in feedparser.parse(r.content).entries:
        it = make_item(stype, name, e.title, e.link,
                       struct_to_dt(getattr(e, "published_parsed", None)),
                       clean_text(getattr(e, "summary", "")), "rss",
                       {"domain": domain_of(e.link)})
        if require_kw and not has_keyword(it):
            continue
        out.append(it)
    return out


def collect_news(start, end):
    items = []
    for q in CFG["gnews_news_queries"]:
        items += safe(gnews, q, start, end) or []
    for fu in CFG["cna_feeds"]:
        r = safe(http_get, fu)
        if not r:
            continue
        for e in feedparser.parse(r.content).entries:
            it = make_item("news", "中央社", e.title, e.link,
                           struct_to_dt(getattr(e, "published_parsed", None)),
                           clean_text(getattr(e, "summary", "")), "cna")
            if has_keyword(it):
                items.append(it)
    for fu, name, stype in CFG["extra_feeds"]:
        if stype == "news":
            items += safe(rss_items, fu, name, "news") or []
    return [it for it in items if has_keyword(it)]


# ───────────────────────── 公家機關 ─────────────────────────
def collect_gov(start, end):
    items = []
    # 澎湖國家風景區管理處：最新消息列表（列表頁每一列都帶發佈日期）
    r = safe(http_get, CFG["gov_nsa_list"])
    if r:
        soup = BeautifulSoup(r.text, "html.parser")
        for row in soup.select("div.kf_div_tr"):
            a = row.find("a", href=True)
            if not a or "ActivitiesDetail" not in a["href"]:
                continue
            title = a.get_text(" ", strip=True)
            if not title or len(title) < 6:
                continue
            m = re.search(r"(\d{2,3})-(\d{1,2})-(\d{1,2})", row.get_text(" ", strip=True))
            d = roc_to_date(m.group(0)) if m else None
            if not d:
                continue
            href = a["href"]
            full = href if href.startswith("http") else "https://www.penghu-nsa.gov.tw/" + href.lstrip("/")
            items.append(make_item("gov", "澎管處", title, full,
                                   datetime.combine(d, datetime.min.time(), TZ),
                                   "", "最新消息", {"agency": "澎湖國家風景區管理處"}))
    # 縣府/局處相關新聞（含 gov.tw 來源）
    for feed_url, agency in CFG["gov_rss_feeds"]:
        r = safe(http_get, feed_url)
        if not r:
            continue
        for e in feedparser.parse(r.content).entries:
            title = e.title or ""
            if title.startswith(CFG["gov_skip_title_prefix"]):
                continue
            items.append(make_item("gov", agency, title, e.link,
                                   struct_to_dt(getattr(e, "published_parsed", None)),
                                   clean_text(getattr(e, "summary", "")), "rss",
                                   {"agency": agency}))
    return items


# ───────────────────────── 影片（YouTube，免 key） ─────────────────────────
def _yt_walk(node, key, out):
    if isinstance(node, dict):
        if key in node:
            out.append(node[key])
        for v in node.values():
            _yt_walk(v, key, out)
    elif isinstance(node, list):
        for v in node:
            _yt_walk(v, key, out)


def parse_duration(text):
    """'37:06' / '1:02:33' → 秒數；'LIVE' 或空白回 None"""
    if not text:
        return None
    parts = text.strip().split(":")
    if not parts or not all(p.isdigit() for p in parts):
        return None
    sec = 0
    for p in parts:
        sec = sec * 60 + int(p)
    return sec or None


# 影音分類：查的是「這支片對讀者有什麼用」，不是流量大小
VID_LOCAL_CH = ("澎湖有線", "國家海洋研究院", "澎湖縣政府", "澎湖國家風景區",
                "交通部觀光署", "澎湖科技大學", "澎湖縣文化", "澎湖生活博物館",
                "澎湖縣議會", "行政院南部", "海洋委員會")
VID_LOCAL_KW = ("紀錄片", "文史", "耆老", "口述歷史", "地方誌", "信仰",
                "宮廟", "文化資產", "褒歌", "聚落保存", "石滬工法")
VID_NEWS_CH = ("新聞", "NEWS", "新聞網")
VID_GUIDE_KW = ("攻略", "必訪", "必吃", "行程", "自由行", "懶人包", "景點", "怎麼玩",
                "交通", "機票", "住宿", "民宿", "花費", "費用", "幾天幾夜", "一日遊",
                "環島", "跳島", "安排", "帶你玩", "玩遍", "開箱", "這樣玩", "深度旅遊",
                "玩什麼", "必去")
VID_TOPIC_KW = ("實況", "遊戲", "剪輯", "精華", "對戰", "積分", "爬分")


def classify_video(title, channel, duration=None):
    """回 cat：local 在地紀錄／news 新聞影音／guide 攻略長片／topic 話題短片"""
    t, ch = (title or ""), (channel or "")
    if any(k in ch for k in VID_LOCAL_CH) or any(k in t for k in VID_LOCAL_KW):
        return "local"
    if any(k in ch.upper() for k in VID_NEWS_CH):
        return "news"
    if any(k in t for k in VID_GUIDE_KW):
        return "guide"
    if any(k in t for k in VID_TOPIC_KW) or (duration or 0) < 480:
        return "topic"
    return "vlog"


VID_CAT_LABEL = {"guide": "攻略長片", "vlog": "旅人日誌", "local": "在地紀錄",
                 "topic": "話題短片", "news": "新聞影音"}


def annotate_video(it, recheck=False):
    """把人氣池的影片補上分類、時長、日期精度（可重複執行，之後才能做分析）"""
    if it.get("source_type") != "video":
        return it
    ex = it.setdefault("extra", {})
    dur = ex.get("duration")
    if dur is None:
        dur = parse_duration(ex.get("length") or "")
        if dur:
            ex["duration"] = dur
    cat = ex.get("cat")
    if recheck or cat not in VID_CAT_LABEL:
        ex["cat"] = classify_video(it.get("title"), it.get("source_name"), dur)
    rel = ex.get("published_text") or ""
    ex.setdefault("date_prec", "rel" if re.search(r"前|ago", rel) else "exact")
    return it


def yt_search_html(query):
    url = ("https://www.youtube.com/results?search_query=" + quote(query) + "&sp=CAI%3D")
    r = http_get(url)
    m = re.search(r"var ytInitialData = (\{.*?\});</script>", r.text)
    if not m:
        raise RuntimeError(f"YouTube 頁面沒有 ytInitialData（可能被擋或出現同意頁）：{query}")
    try:
        data = json.loads(m.group(1))
    except json.JSONDecodeError as e:
        raise RuntimeError(f"YouTube ytInitialData 解析失敗：{query}") from e
    vids = []
    _yt_walk(data, "videoRenderer", vids)
    out = []
    for v in vids:
        vid = v.get("videoId")
        if not vid:
            continue
        title = "".join(x.get("text", "") for x in v.get("title", {}).get("runs", []))
        ch = (v.get("ownerText", {}).get("runs", [{}])[0].get("text", "")
              or v.get("longBylineText", {}).get("runs", [{}])[0].get("text", ""))
        rel = v.get("publishedTimeText", {}).get("simpleText", "")
        views = v.get("viewCountText", {}).get("simpleText", "")
        length = v.get("lengthText", {}).get("simpleText", "")
        out.append({"video_id": vid, "title": title, "channel": ch, "rel": rel,
                    "views": views, "length": length, "dur": parse_duration(length)})
    return out


def parse_count(text):
    """'觀看次數：1,234 次' / '1.2萬次觀看' / '3.4億次觀看' / '1.2K views' → int；解析不了回 None"""
    if not text:
        return None
    if re.search(r"沒有人|尚無|No views", text):
        return 0
    m = re.search(r"([\d,]+(?:\.\d+)?)\s*(萬|億|K|M|B)?", text)
    if not m:
        return None
    mult = {"萬": 10_000, "億": 100_000_000, "K": 1_000, "M": 1_000_000, "B": 1_000_000_000}.get(m.group(2), 1)
    return int(float(m.group(1).replace(",", "")) * mult)


def _yt_utc(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _yt_api_search(key, q, order, after, before=None):
    params = {"part": "snippet", "type": "video", "q": q, "order": order, "maxResults": 50,
              "publishedAfter": after, "regionCode": "TW", "relevanceLanguage": "zh-Hant", "key": key}
    if before:
        params["publishedBefore"] = before
    data = safe(lambda: http_get("https://www.googleapis.com/youtube/v3/search", params=params).json())
    found = {}
    for rank, it in enumerate((data or {}).get("items", []), 1):
        sn, vid = it["snippet"], it["id"]["videoId"]
        pub = datetime.fromisoformat(sn["publishedAt"].replace("Z", "+00:00")).astimezone(TZ)
        found[vid] = make_item("video", sn.get("channelTitle", "YouTube"), sn["title"],
                               f"https://www.youtube.com/watch?v={vid}", pub,
                               clean_text(sn.get("description", "")), q,
                               {"video_id": vid, "channel_id": sn.get("channelId"), "search_rank": rank})
    return found


def _yt_attach_stats(key, found):
    """videos.list 補觀看／按讚／留言數（每 50 支 1 單位配額）"""
    ids = list(found)
    for i in range(0, len(ids), 50):
        params = {"part": "statistics", "id": ",".join(ids[i:i + 50]), "key": key}
        data = safe(lambda: http_get("https://www.googleapis.com/youtube/v3/videos", params=params).json())
        for v in (data or {}).get("items", []):
            st = v.get("statistics", {})
            for src, dst in (("viewCount", "views"), ("likeCount", "likes"), ("commentCount", "comments")):
                if src in st:
                    found[v["id"]]["extra"][dst] = int(st[src])


def _collect_video_api(key, start, end):
    after = _yt_utc(datetime.combine(start, datetime.min.time(), TZ))
    before = _yt_utc(datetime.combine(end + timedelta(days=1), datetime.min.time(), TZ))
    found = {}
    for q in CFG["youtube_queries"]:
        found.update(_yt_api_search(key, q, "date", after, before))
    _yt_attach_stats(key, found)
    return [it for it in found.values() if has_keyword(it)]


def youtube_popular(key):
    """近 N 天、依觀看數排序的澎湖影片（人氣榜用，不依發佈日歸檔）"""
    after = _yt_utc(datetime.now(TZ) - timedelta(days=CFG["youtube_popular_days"]))
    found = {}
    for q in CFG["youtube_popular_queries"]:
        found.update(_yt_api_search(key, q, "viewCount", after))
    _yt_attach_stats(key, found)
    for it in found.values():
        it["extra"]["pool"] = "popular"
    return [it for it in found.values() if has_keyword(it)]


def yt_search_popular(query, days=365):
    """免 key 的「依觀看數排序」搜尋，只留最近 N 天內上片的（大概日期用相對時間推）"""
    url = ("https://www.youtube.com/results?search_query=" + quote(query)
           + "&sp=CAMSAhAB")   # CAMSAhAB = 依觀看次數排序
    r = http_get(url)
    m = re.search(r"var ytInitialData = (\{.*?\});</script>", r.text)
    if not m:
        raise RuntimeError(f"YouTube 人氣搜尋沒有 ytInitialData：{query}")
    data = json.loads(m.group(1))
    vids = []
    _yt_walk(data, "videoRenderer", vids)
    now = datetime.now(TZ)
    out = []
    for v in vids:
        vid, title = v.get("videoId"), "".join(x.get("text", "") for x in v.get("title", {}).get("runs", []))
        rel = v.get("publishedTimeText", {}).get("simpleText", "")
        pub = rel_time_to_dt(rel, now)
        if not vid or not pub or (now - pub).days > days:
            continue
        ch = (v.get("ownerText", {}).get("runs", [{}])[0].get("text", "") or "")
        length = v.get("lengthText", {}).get("simpleText", "")
        out.append({"video_id": vid, "title": title, "channel": ch, "rel": rel,
                    "views": v.get("viewCountText", {}).get("simpleText", ""), "pub": pub,
                    "length": length, "dur": parse_duration(length)})
    return out


def collect_popular_video(days=None):
    """網紅/熱門澎湖影片（人氣池，不依發佈日歸檔）"""
    days = days or CFG["youtube_popular_days"]
    items = safe(collect_seed_video) or []
    for q in CFG["youtube_popular_queries"]:
        for v in safe(yt_search_popular, q, days) or []:
            extra = {"video_id": v["video_id"], "views_text": v["views"],
                     "published_text": v["rel"], "pool": "popular",
                     "length": v.get("length") or "", "duration": v.get("dur")}
            n = parse_count(v["views"])
            if n is not None:
                extra["views"] = n
            items.append(make_item("video", v["channel"] or "YouTube", v["title"],
                                   f"https://www.youtube.com/watch?v={v['video_id']}", v["pub"],
                                   "", f"popular:{q}", extra))
    return _dedup_by_id([it for it in items if has_keyword(it)])


YT_RSS = "https://www.youtube.com/feeds/videos.xml?channel_id="


def yt_channel_rss(cid):
    """頻道 RSS（免金鑰、免配額）：回傳最近 15 支影片的基本資料"""
    r = http_get(YT_RSS + cid)
    out = []
    for m in re.finditer(r"<entry>(.*?)</entry>", r.text, re.S):
        e = m.group(1)
        vid = re.search(r"<yt:videoId>([^<]+)</yt:videoId>", e)
        title = re.search(r"<title>(.*?)</title>", e, re.S)
        pub = re.search(r"<published>([^<]+)</published>", e)
        name = re.search(r"<author>\s*<name>([^<]+)</name>", e, re.S)
        if not (vid and title and pub):
            continue
        try:
            when = datetime.fromisoformat(pub.group(1).replace("Z", "+00:00")).astimezone(TZ)
        except ValueError:
            continue
        out.append({"video_id": vid.group(1), "title": html.unescape(title.group(1).strip()),
                    "channel": html.unescape((name.group(1) if name else "").strip()),
                    "pub": when})
    return out


def collect_channel_video(max_fetch=40):
    """地方媒體／公部門的 YouTube 頻道（白名單）。

    這些頻道 99% 的影片跟澎湖無關（國海院全台都跑），所以逐支過 has_keyword；
    過關的才補片長與觀看數，其餘丟掉。抓的是「在地視角」那一類。
    """
    chans = _seeds().get("youtube_channels") or []
    items, fetched = [], 0
    for c in chans:
        cid = c.get("id") if isinstance(c, dict) else c
        if not cid:
            continue
        for v in safe(yt_channel_rss, cid) or []:
            it = make_item("video", v["channel"] or "YouTube", v["title"],
                           f"https://www.youtube.com/watch?v={v['video_id']}", v["pub"],
                           "", "channel:" + cid,
                           {"video_id": v["video_id"], "pool": "popular", "channel_id": cid})
            if not has_keyword(it):
                continue
            if fetched < max_fetch:
                fetched += 1
                meta = safe(yt_watch_meta, v["video_id"]) or {}
                if meta.get("duration"):
                    it["extra"]["duration"] = meta["duration"]
                if meta.get("views"):
                    it["extra"]["views"] = meta["views"]
            if (it["extra"].get("duration") or 0) < 120:  # 2 分鐘以下的活動 CF／預告不收
                continue
            items.append(it)
    best = {}
    for it in _dedup_by_id(items):        # 同頻道同標題重複上傳（長短版）留最長那支
        k = (it.get("source_name"), it.get("title"))
        cur = best.get(k)
        if not cur or (it["extra"].get("duration") or 0) > (cur["extra"].get("duration") or 0):
            best[k] = it
    return list(best.values())


def collect_video(start, end):
    key = os.getenv("YOUTUBE_API_KEY")
    items = []
    if key:
        items = safe(_collect_video_api, key, start, end) or []
        if items:
            return items
        log.warning("YouTube API 無結果，改用搜尋頁解析")
    now = datetime.now(TZ)
    for q in CFG["youtube_queries"]:
        for v in safe(yt_search_html, q) or []:
            pub = rel_time_to_dt(v["rel"], now)
            if not pub:
                continue
            extra = {"video_id": v["video_id"], "views_text": v["views"],
                     "published_text": v["rel"],
                     "length": v.get("length") or "", "duration": v.get("dur")}
            n = parse_count(v["views"])
            if n is not None:
                extra["views"] = n
            items.append(make_item("video", v["channel"] or "YouTube", v["title"],
                                   f"https://www.youtube.com/watch?v={v['video_id']}", pub, "", q, extra))
    return [it for it in items if has_keyword(it)]


# ───────────────────────── 部落格 ─────────────────────────
# 部落格沒有統一的人氣數：先試著從文章頁抓「人氣／瀏覽／閱讀」後面的數字（例如 Pixnet 的「人氣(1,234)」），
# 抓不到的就只剩搜尋排名 search_rank。這組規則沒有對真實頁面驗證過，請用 --probe-blog <網址> 確認。
BLOG_METRIC_PATTERNS = [("人氣", r"人氣[\s:：(（\[]*([\d,]{1,12})"),
                        ("瀏覽", r"瀏覽(?:次數|人次)?[\s:：(（]*([\d,]{1,12})"),
                        ("閱讀", r"閱讀(?:次數)?[\s:：(（]*([\d,]{1,12})")]


def blog_metric(url):
    r = http_get(url)
    text = BeautifulSoup(r.text, "html.parser").get_text(" ", strip=True)
    for label, pat in BLOG_METRIC_PATTERNS:
        m = re.search(pat, text)
        if m and int(m.group(1).replace(",", "")) > 0:
            return label, int(m.group(1).replace(",", ""))
    return None


def attach_blog_metrics(items, limit):
    done = 0
    for it in items:
        if done >= limit:
            break
        if "views" in it["extra"]:
            continue
        done += 1
        res = safe(blog_metric, it["url"])
        if res:
            it["extra"]["views"], it["extra"]["metric_label"] = res[1], res[0]


def brave_blog(key, freshness):
    sites = " OR ".join(f"site:{d}" for d in CFG["blog_sites"])
    best = {}
    for q in CFG["blog_queries"]:
        rank = 0
        for offset in range(CFG["brave_pages"]):
            params = {"q": f"{q} ({sites})", "count": 20, "offset": offset, "country": "TW",
                      "search_lang": "zh-hant", "freshness": freshness}
            data = safe(lambda: http_get("https://api.search.brave.com/res/v1/web/search", params=params,
                                         headers={"X-Subscription-Token": key,
                                                  "Accept": "application/json"}).json())
            res = ((data or {}).get("web") or {}).get("results", [])
            if not res:
                break
            for r in res:
                rank += 1
                pub = None
                if r.get("page_age"):
                    try:
                        pub = datetime.fromisoformat(r["page_age"].replace("Z", "+00:00"))
                        pub = pub.replace(tzinfo=pub.tzinfo or timezone.utc).astimezone(TZ)
                    except ValueError:
                        pass
                it = make_item("blog", domain_of(r["url"]), clean_text(r.get("title", "")), r["url"], pub,
                               clean_text(r.get("description", "")), f"brave:{q}", {"search_rank": rank})
                if not has_keyword(it):
                    continue
                old = best.get(it["id"])
                if old is None or rank < old["extra"]["search_rank"]:
                    best[it["id"]] = it
    return list(best.values())


def _seeds():
    try:
        return json.load(open(CFG["seeds_file"], encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def yt_watch_meta(video_id):
    """從影片頁抓標題、頻道、發佈日、觀看數（免 API key）"""
    r = http_get(f"https://www.youtube.com/watch?v={video_id}")
    page = r.text
    def grab(pat):
        m = re.search(pat, page)
        return m.group(1) if m else None
    title = grab(r'<meta name="title" content="([^"]+)"') or grab(r'"title":"([^"]{4,120})"')
    ch = grab(r'"ownerChannelName":"([^"]+)"')
    up = grab(r'"uploadDate":"([^"]+)"') or grab(r'"publishDate":"([^"]+)"')
    vc = grab(r'"viewCount":"(\d+)"')
    ln = grab(r'"lengthSeconds":"(\d+)"')
    pub = None
    if up:
        try:
            pub = datetime.fromisoformat(up).astimezone(TZ)
        except ValueError:
            pass
    return {"title": title, "channel": ch, "pub": pub,
            "views": int(vc) if vc else None,
            "duration": int(ln) if ln else None}


def collect_seed_video():
    """seeds.json 裡人工精選的澎湖影片（網紅/旅遊節目），補上真實觀看數"""
    items = []
    for vid in _seeds().get("youtube", []):
        m = safe(yt_watch_meta, vid)
        if not m or not m.get("title"):
            continue
        extra = {"video_id": vid, "pool": "popular"}
        if m.get("duration"):
            extra["duration"] = m["duration"]
        if m.get("views") is not None:
            extra["views"] = m["views"]
            extra["views_text"] = f"{m['views']:,} 次觀看"
        items.append(make_item("video", m.get("channel") or "YouTube", m["title"],
                               f"https://www.youtube.com/watch?v={vid}", m.get("pub"),
                               "", "seed:youtube", extra))
    return _dedup_by_id([i for i in items if has_keyword(i)])


def page_meta(url):
    """抓一般網頁的 og / JSON-LD 標題、描述、發佈時間（部落格種子用）"""
    r = http_get(url)
    page = r.text
    def grab(*pats):
        for pat in pats:
            m = re.search(pat, page, re.I | re.S)
            if m:
                return m.group(1)
        return None
    title = grab(r'<meta property="og:title" content="([^"]+)"',
                 r'<meta name="twitter:title" content="([^"]+)"',
                 r'<title[^>]*>(.*?)</title>')
    summ = grab(r'<meta property="og:description" content="([^"]+)"',
                r'<meta name="description" content="([^"]+)"')
    when = grab(r'"datePublished"\s*:\s*"([^"]+)"',
                r'<meta property="article:published_time" content="([^"]+)"')
    pub = None
    if when:
        try:
            pub = datetime.fromisoformat(when.replace("Z", "+00:00")).astimezone(TZ)
        except ValueError:
            pass
    return {"title": clean_text(title or ""), "summary": clean_text(summ or ""), "pub": pub}


def collect_seed_blog():
    """seeds.json 裡人工精選的澎湖旅遊攻略文"""
    items = []
    for u in _seeds().get("blogs", []):
        m = safe(page_meta, u)
        if not m or not m.get("title"):
            continue
        items.append(make_item("blog", domain_of(u) or "blog", m["title"], u, m.get("pub"),
                               (m.get("summary") or "")[:280], "seed:blog",
                               {"domain": domain_of(u), "pool": "popular", "seed": True}))
    return _dedup_by_id([i for i in items if has_keyword(i)])


def wp_site_posts(host, per_cat=100, max_cats=3):
    """WordPress 站：先找名稱含「澎湖」的分類，再撈該分類的文章（有發佈日）"""
    base = f"https://{host}/wp-json/wp/v2"
    cats = safe(lambda: http_get(f"{base}/categories?search=%E6%BE%8E%E6%B9%96&per_page=20"
                                 "&_fields=id,name,count").json()) or []
    ids = [c["id"] for c in cats if isinstance(c, dict) and "澎湖" in c.get("name", "")
           and c.get("count", 0) >= 2][:max_cats]
    posts = []
    if ids:
        q = f"{base}/posts?categories={','.join(map(str, ids))}&per_page={per_cat}" \
            "&_fields=link,title,date,excerpt"
        posts = safe(lambda: http_get(q).json()) or []
    if not isinstance(posts, list):        # 分類沒命中就退回最近文章再過濾
        posts = safe(lambda: http_get(f"{base}/posts?per_page=100&_fields=link,title,date,excerpt").json()) or []
    items = []
    for po in posts if isinstance(posts, list) else []:
        title = clean_text(re.sub(r"<[^>]+>", "", po.get("title", {}).get("rendered", "")))
        summ = clean_text(re.sub(r"<[^>]+>", "", po.get("excerpt", {}).get("rendered", "")))
        pub = None
        try:
            pub = datetime.fromisoformat(po["date"]).replace(tzinfo=TZ)
        except (KeyError, ValueError):
            pass
        it = make_item("blog", host, title, po.get("link", ""), pub, summ[:280], f"wp-site:{host}",
                       {"domain": host, "platform": "wordpress", "pool": "popular"})
        if has_keyword(it):
            items.append(it)
    return items


def collect_wp_sites():
    items = []
    for h in CFG["wp_sites"]:
        got = safe(wp_site_posts, h) or []
        log.info("WP 站 %s：%d 篇澎湖文章", h, len(got))
        items += got
    return _dedup_by_id(items)


def collect_medium(tags=None):
    """Medium 標籤 feed（免 key、有發佈日期）——澎湖旅遊長文的主要來源之一"""
    items = []
    for t in (tags or CFG["medium_tags"]):
        r = safe(http_get, "https://medium.com/feed/tag/" + quote(t))
        if not r:
            continue
        for e in feedparser.parse(r.content).entries:
            it = make_item("blog", "Medium", e.title, e.link,
                           struct_to_dt(getattr(e, "published_parsed", None)),
                           clean_text(getattr(e, "summary", ""))[:280], f"medium:{t}",
                           {"domain": "medium.com", "platform": "medium", "tag": t})
            if has_keyword(it):
                items.append(it)
    return _dedup_by_id(items)


def collect_wordpress(terms=None):
    """WordPress.com 公開搜尋 API（免 key、有發佈日期）"""
    items = []
    for q in (terms or CFG["wp_terms"]):
        url = "https://public-api.wordpress.com/rest/v1.1/read/search?number=20&q=" + quote(q)
        data = safe(lambda: http_get(url).json())
        for p in (data or {}).get("posts", []):
            pub = None
            try:
                pub = datetime.fromisoformat((p.get("date") or "").replace("Z", "+00:00")).astimezone(TZ)
            except (TypeError, ValueError):
                pass
            it = make_item("blog", p.get("site_name") or domain_of(p.get("URL", "")),
                           clean_text(p.get("title", "")), p.get("URL", ""), pub,
                           clean_text(p.get("excerpt", ""))[:280], f"wp:{q}",
                           {"domain": domain_of(p.get("URL", "")), "platform": "wordpress"})
            if has_keyword(it):
                items.append(it)
    return _dedup_by_id(items)


def collect_blog(start, end):
    items = []
    for fu, name, stype in CFG["extra_feeds"]:
        if stype == "blog":
            items += safe(rss_items, fu, name, "blog", True) or []
    for q in CFG["gnews_blog_queries"]:
        for it in safe(gnews, q, start, end, "blog") or []:
            # 只留真正的部落格平台，避免媒體/LINE 討論牆被誤判
            if domain_of(it["extra"].get("domain", "")) and \
                    it["extra"].get("domain", "").endswith(BLOG_DOMAINS):
                it["source_type"] = "blog"
                if has_keyword(it):
                    items.append(it)
    items += safe(collect_medium) or []
    items += safe(collect_wordpress) or []
    key = os.getenv("BRAVE_API_KEY")
    if key:
        items += safe(brave_blog, key, f"{start:%Y-%m-%d}to{end:%Y-%m-%d}") or []
    attach_blog_metrics(items, CFG["blog_metric_max"])
    return items


def collect_popular_blog():
    """近一年的澎湖部落格（人氣池，不依發佈日歸檔）"""
    items = (safe(collect_medium) or []) + (safe(collect_wordpress) or [])
    items += safe(collect_seed_blog) or []
    items += safe(collect_wp_sites) or []
    key = os.getenv("BRAVE_API_KEY")
    if key:
        items += safe(brave_blog, key, "py") or []
    attach_blog_metrics(items, CFG["blog_metric_max"])
    for it in items:
        it["extra"]["pool"] = "popular"
    return items


def write_pool(path, items, cap=None):
    cap = cap or CFG["pool_cap"]
    """人氣池：影片依觀看數、部落格依發佈日排序，去重後各留 cap 筆（跨天累積，不進每日檔）"""
    doc = {"updated_at": None, "items": []}
    if os.path.exists(path):
        try:
            doc = json.load(open(path, encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    pool = {i["id"]: i for i in doc.get("items", [])}
    for it in items:
        old = pool.get(it["id"])
        if old:                     # 保留既有的人氣數（觀看數可能後來才抓到）
            it["extra"] = {**old.get("extra", {}), **it["extra"]}
        pool[it["id"]] = it
    # 頻道白名單的影片：同頻道同標題（長短版）只留最長那支
    seen = {}
    for i in [x for x in pool.values() if x["source_type"] == "video"]:
        if not (i.get("extra") or {}).get("channel_id"):
            continue
        if (i["extra"].get("duration") or 0) < 120:   # 活動 CF／預告不入池
            pool.pop(i["id"], None)
            continue
        k = (i.get("source_name"), i.get("title"))
        cur = seen.get(k)
        if cur and (cur["extra"].get("duration") or 0) >= (i["extra"].get("duration") or 0):
            pool.pop(i["id"], None)
        else:
            if cur:
                pool.pop(cur["id"], None)
            seen[k] = i
    vids = sorted((i for i in pool.values() if i["source_type"] == "video"),
                  key=lambda i: i["extra"].get("views") or 0, reverse=True)[:cap]
    blogs = sorted((i for i in pool.values() if i["source_type"] == "blog"),
                   key=lambda i: i.get("published_at") or "", reverse=True)[:cap]
    for it in vids:
        annotate_video(it, recheck=True)
    for it in pool.values():
        annotate_lifecycle(it)
    stat = {"video": {}, "duration": 0, "date_rel": 0, "channels": {}}
    buckets = {}
    for it in vids:
        ex = it.get("extra") or {}
        cat = ex.get("cat", "topic")
        stat["video"][cat] = stat["video"].get(cat, 0) + 1
        buckets.setdefault(cat, []).append((ex.get("views") or 0, ex.get("duration") or 0))
        if ex.get("duration"):
            stat["duration"] += 1
        if ex.get("date_prec") == "rel":
            stat["date_rel"] += 1
        stat["channels"][it.get("source_name", "")] = stat["channels"].get(it.get("source_name", ""), 0) + 1
    def _med(xs):
        xs = sorted(xs)
        return xs[len(xs) // 2] if xs else 0
    stat["cat_profile"] = {k: {"n": len(v), "views_median": _med([x[0] for x in v]),
                               "mins_median": round(_med([x[1] for x in v]) / 60)}
                           for k, v in buckets.items()}
    stat["channels"] = dict(sorted(stat["channels"].items(), key=lambda x: -x[1])[:8])
    out = {"updated_at": datetime.now(TZ).isoformat(timespec="seconds"),
           "stats": stat, "items": vids + blogs}
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    os.replace(path + ".tmp", path)
    return out


def build_rankings(outdir, popular_items, top):
    """合併「歷史每日檔」與「人氣池」，輸出 rankings.json：影片依觀看數、部落格依人氣數（抓不到則依搜尋排名）"""
    pool = {}
    for fn in sorted(os.listdir(outdir)):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}\.json", fn):
            continue
        try:
            doc = json.load(open(os.path.join(outdir, fn), encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        for it in doc.get("items", []):
            if it["source_type"] in ("video", "blog"):
                pool[it["id"]] = it
    for it in popular_items:
        old = pool.get(it["id"])
        if old:
            it["extra"] = {**old["extra"], **it["extra"]}
        pool[it["id"]] = it
    video = sorted((i for i in pool.values() if i["source_type"] == "video"),
                   key=lambda i: i["extra"].get("views") or 0, reverse=True)[:top]

    def bkey(i):
        e = i["extra"]
        return (0 if e.get("views") else 1, -(e.get("views") or 0), e.get("search_rank", 10 ** 6))

    blog = sorted((i for i in pool.values() if i["source_type"] == "blog"), key=bkey)[:top]
    doc = {"updated_at": datetime.now(TZ).isoformat(timespec="seconds"),
           "basis": {"video": "觀看數（views）", "blog": "人氣數（views，抓得到才有），其餘依搜尋排名（search_rank）"},
           "video": video, "blog": blog}
    path = os.path.join(outdir, "rankings.json")
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
    os.replace(path + ".tmp", path)
    return doc


# ───────────────────────── 社群（PTT / Reddit） ─────────────────────────
def ptt_rows(board, url, tag):
    r = safe(http_get, url, cookies={"over18": "1"})
    if r is None:
        return []
    soup = BeautifulSoup(r.text, "html.parser")
    today = datetime.now(TZ).date()
    out = []
    for row in soup.select("div.r-ent"):
        a = row.select_one("div.title a")
        dnode = row.select_one("div.date")
        if not a or not dnode:
            continue
        try:
            m, d = [int(x) for x in dnode.get_text(strip=True).split("/")]
        except ValueError:
            continue
        dd = date(today.year, m, d)
        if dd > today + timedelta(days=1):
            dd = date(today.year - 1, m, d)
        out.append(make_item("social", f"PTT/{board}", a.get_text(strip=True),
                             "https://www.ptt.cc" + a["href"],
                             datetime.combine(dd, datetime.min.time(), TZ), "", tag,
                             {"platform": "ptt", "board": board,
                              "author": (row.select_one("div.author").get_text(strip=True)
                                         if row.select_one("div.author") else ""),
                              "date_precision": "day"}))
    return out


def collect_social(start, end):
    items = []
    # 澎湖板：直接翻列表頁（不靠搜尋，才抓得到全部新文）
    for board in CFG["ptt_boards_index"]:
        for page in range(1, CFG["ptt_max_pages"] + 1):
            url = (f"https://www.ptt.cc/bbs/{board}/index.html" if page == 1
                   else f"https://www.ptt.cc/bbs/{board}/index{page - 1}.html")
            rows = ptt_rows(board, url, "看板")
            if not rows:
                break
            items += rows
            if min(datetime.fromisoformat(x["published_at"]).date() for x in rows) < start:
                break
    # 其他看板：用站內搜尋（PB/Japan_Travel 等看板會直接 404/500，失敗就跳過）
    for board in CFG["ptt_search_boards"]:
        url = f"https://www.ptt.cc/bbs/{board}/search?page=1&q={quote('澎湖')}"
        items += ptt_rows(board, url, "搜尋")
    return [it for it in items if has_keyword(it)]


# video 放第一個：YouTube 在大量請求之後比較容易被擋
COLLECTORS = {"video": collect_video, "news": collect_news, "gov": collect_gov,
              "blog": collect_blog, "social": collect_social}


# ───────────────────────── 輸出 ─────────────────────────
def item_day(it):
    if it["published_at"]:
        return datetime.fromisoformat(it["published_at"]).date().isoformat()
    return it["fetched_at"][:10]


def write_days(items, outdir, start, end):
    os.makedirs(outdir, exist_ok=True)
    by_day = defaultdict(dict)
    for it in items:
        by_day[item_day(it)][it["id"]] = it
    written = {}
    for day, new in sorted(by_day.items()):
        path = os.path.join(outdir, f"{day}.json")
        merged, old_cov = {}, None
        if os.path.exists(path):
            try:
                old = json.load(open(path, encoding="utf-8"))
                merged = {x["id"]: x for x in old.get("items", [])}
                old_cov = old.get("coverage")
            except (json.JSONDecodeError, KeyError):
                merged = {}
        merged.update(new)
        lst = sorted(merged.values(), key=lambda x: (x["source_type"], x["published_at"] or ""))
        # 主題分類（規則在 topics.py，改規則要一起改 RULES_VERSION 並 --retag）
        for it in lst:
            it["topics"] = topics.classify(it.get("title", ""))
            it["topics_ver"] = topics.RULES_VERSION
            annotate_lifecycle(it)
        # coverage：當天或隔天就抓到的是 live，事後回補的是 backfill（新聞經 Google News 回補會偏少，
        # 做日趨勢時請只用 live）。一旦標成 live 就不降級。
        is_live = (datetime.now(TZ).date() - date.fromisoformat(day)).days <= 1
        coverage = "live" if (is_live or old_cov == "live") else "backfill"
        doc = {"date": day,
               "coverage": coverage,
               "generated_at": datetime.now(TZ).isoformat(timespec="seconds"),
               "counts": dict(Counter(x["source_type"] for x in lst)),
               "items": lst}
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        written[day] = len(lst)
        log.info("寫入 %s：%d 筆 %s", os.path.basename(path), len(lst), doc["counts"])

    # 索引檔：掃整個資料夾重建（每日排程只寫幾天，不能只用本次寫入的天數）
    per_day, per_type = {}, Counter()
    today = datetime.now(TZ).date()
    active_total, archived_total, active_type = 0, 0, Counter()
    files = sorted(f for f in os.listdir(outdir) if re.fullmatch(r"\d{4}-\d{2}-\d{2}\.json", f))
    for fn in files:
        try:
            doc = json.load(open(os.path.join(outdir, fn), encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        c = doc.get("counts", {})
        per_day[fn[:-5]] = {"count": sum(c.values()), "counts": c, "coverage": doc.get("coverage", "unknown")}
        per_type.update(c)
        act = [it for it in doc.get("items", []) if is_active(it, today)]
        active_total += len(act)
        archived_total += sum(c.values()) - len(act)
        active_type.update(it["source_type"] for it in act)
    index = {"generated_at": datetime.now(TZ).isoformat(timespec="seconds"),
             "last_run_window": {"start": start.isoformat(), "end": end.isoformat(),
                                 "days": (end - start).days + 1},
             "range": {"first": files[0][:-5], "last": files[-1][:-5]} if files else None,
             "total": active_total,
             "total_all": sum(v["count"] for v in per_day.values()),
             "archived": archived_total,
             "by_type": dict(active_type),
             "by_type_all": dict(per_type),
             "by_day": per_day, "files": files}
    with open(os.path.join(outdir, "index.json"), "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, indent=2)
    return index, written


def print_estimate(items, start, end):
    days = (end - start).days + 1
    cnt = Counter(it["source_type"] for it in items)
    size = Counter()
    for it in items:
        size[it["source_type"]] += len(json.dumps(it, ensure_ascii=False).encode())
    print(f"\n區間 {start} ~ {end}（{days} 天）去重後共 {len(items)} 筆")
    print(f"{'來源':<8}{'筆數':>8}{'平均/天':>10}{'JSON KB':>10}")
    for t in COLLECTORS:
        print(f"{t:<8}{cnt[t]:>8}{cnt[t] / days:>10.1f}{size[t] / 1024:>10.1f}")
    print(f"{'合計':<8}{len(items):>8}{len(items) / days:>10.1f}{sum(size.values()) / 1024:>10.1f}")


def title_key(t):
    """去掉「| 媒體名」尾巴與標點，用來判斷同一則新聞被多家轉載"""
    base = re.split(r"[|｜]", t)[0]
    return re.sub(r"[\s\W_]+", "", base)[:26]


def main():
    ap = argparse.ArgumentParser(description="每日蒐集澎湖相關資訊")
    ap.add_argument("--days", type=int, default=4, help="往前抓幾天（含今天），預設 4（重疊去重）")
    ap.add_argument("--since")
    ap.add_argument("--until")
    ap.add_argument("--sources", default=",".join(COLLECTORS))
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"))
    ap.add_argument("--retry-wait", type=int, default=30,
                    help="來源有失敗且 0 筆時，等幾秒再重試一輪（0 = 不重試）")
    ap.add_argument("--no-rankings", action="store_true", help="不更新 rankings.json（人氣榜）")
    ap.add_argument("--probe-blog", metavar="URL", help="測試單一部落格文章頁抓不抓得到人氣數，然後結束")
    ap.add_argument("--retag", action="store_true", help="只重新套用 topics.py 的主題規則，不重新抓取")
    ap.add_argument("--estimate", action="store_true")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")

    if a.retag:
        print(f"已重新標註 {topics.apply(a.out)} 筆（規則版本 {topics.RULES_VERSION}）")
        return 0

    if a.probe_blog:
        print("結果：", safe(blog_metric, a.probe_blog) or "沒抓到（頁面沒有人氣/瀏覽/閱讀數，或是 JS 才會載入）")
        return 0

    today = datetime.now(TZ).date()
    end = date.fromisoformat(a.until) if a.until else today
    start = date.fromisoformat(a.since) if a.since else end - timedelta(days=a.days - 1)

    items = {}
    names = [s.strip() for s in a.sources.split(",") if s.strip()]
    for name in names:
        def run(n=name):
            before = len(ERRORS)
            res = [it for it in COLLECTORS[n](start, end) if in_window(it, start, end)]
            return res, len(ERRORS) - before

        got, errs = run()
        if errs and not got and a.retry_wait:
            log.warning("%s 有 %d 次失敗且 0 筆，%d 秒後重試一輪", name, errs, a.retry_wait)
            time.sleep(a.retry_wait)
            got, errs = run()
        log.info("%s：%d 筆（失敗 %d 次）", name, len(got), errs)
        for it in got:
            items.setdefault(it["id"], it)
    items = list(items.values())
    if ERRORS:
        log.warning("本次共 %d 次請求失敗，資料量可能偏低；最後一筆：%s", len(ERRORS), ERRORS[-1][:150])

    # 同一則新聞被多家轉載時，標題幾乎相同 → 只留一筆（不同來源的觀點不重複計數）
    uniq = {}
    for it in items:
        k = (it["source_type"], item_day(it), title_key(it["title"]))
        if k in uniq:
            log.debug("標題重複略過：%s", it["title"][:30])
            continue
        uniq[k] = it
    log.info("標題去重：%d → %d 筆", len(items), len(uniq))
    items = list(uniq.values())

    if a.estimate:
        print_estimate(items, start, end)
    else:
        idx, written = write_days(items, a.out, start, end)
        print(f"\n完成：本次寫入 {sum(written.values())} 筆（目錄累計 {idx['total']} 筆 / {len(idx['files'])} 個檔案）→ {a.out}")
        print(f"來源分布：{idx['by_type']}")
        if not a.no_rankings and {"video", "blog"} & set(names):
            pop = []
            if "video" in names:
                if os.getenv("YOUTUBE_API_KEY"):
                    pop += safe(youtube_popular, os.getenv("YOUTUBE_API_KEY")) or []
                else:
                    pop += safe(collect_popular_video) or []
                pop += safe(collect_channel_video) or []
            if "blog" in names:
                pop += collect_popular_blog()
            rk = build_rankings(a.out, pop, CFG["rankings_top"])
            print(f"人氣榜：影片 {len(rk['video'])} 筆、部落格 {len(rk['blog'])} 筆 → rankings.json")
            pool = write_pool(os.path.join(a.out, "pool.json"), pop)
            nv = sum(1 for i in pool["items"] if i["source_type"] == "video")
            print(f"人氣池：影片 {nv} 筆、部落格 {len(pool['items']) - nv} 筆 → pool.json（跨天累積，供讀者版取用）")


if __name__ == "__main__":
    sys.exit(main())
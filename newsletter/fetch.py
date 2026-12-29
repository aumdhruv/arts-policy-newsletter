"""Source adapters. Each returns a list of dicts: title, url, snippet, published (YYYY-MM-DD), outlet."""

import email
import html
import imaplib
import os
import re
import time
from datetime import date, timedelta
from email.header import decode_header, make_header
from email.utils import parseaddr
from html.parser import HTMLParser
from urllib.parse import parse_qs, quote_plus, urlsplit

import feedparser
import requests

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; newsletter-feed-reader/1.0)"}
TIMEOUT = 25


def strip_html(text: str, limit: int = 700) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def entry_date(entry) -> str | None:
    for key in ("published_parsed", "updated_parsed"):
        t = entry.get(key)
        if t:
            return date(t.tm_year, t.tm_mon, t.tm_mday).isoformat()
    return None


def get(url: str, **kw) -> requests.Response:
    """Get a page, trying again after a pause if the site is briefly down or busy."""
    for attempt in range(3):
        try:
            r = requests.get(url, headers=HEADERS, timeout=TIMEOUT, **kw)
            r.raise_for_status()
            return r
        except requests.RequestException as exc:
            status = exc.response.status_code if exc.response is not None else 0
            if attempt == 2 or (400 <= status < 500 and status not in (408, 429)):
                raise
            time.sleep(3 * (attempt + 1))


def fetch_rss(src: dict, since: date) -> list[dict]:
    feed = feedparser.parse(get(src["url"]).content)
    out = []
    for e in feed.entries:
        out.append({
            "title": strip_html(e.get("title", ""), 300),
            "url": e.get("link", ""),
            "snippet": strip_html(e.get("summary", "")),
            "published": entry_date(e),
            "outlet": src.get("outlet") or src["name"],
        })
    return out


def fetch_google_news(src: dict, since: date) -> list[dict]:
    """The same search on Google News (wide coverage, headlines only) and Bing News (fewer
    results, but with the outlet's own link and a few lines of text)."""
    out = []
    try:
        out += bing_news(src["query"])
    except Exception:
        pass  # Google's results alone are still worth keeping
    days = max(1, (date.today() - since).days)
    q = quote_plus(f"{src['query']} when:{days}d")
    try:
        feed = feedparser.parse(get(f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en").content)
    except Exception:
        if not out:
            raise
        return out  # and Bing's alone are too
    for e in feed.entries:
        outlet = (e.get("source") or {}).get("title", "")
        title = strip_html(e.get("title", ""), 300)
        if outlet and title.endswith(f" - {outlet}"):
            title = title[: -len(outlet) - 3]
        out.append({
            "title": title,
            "url": e.get("link", ""),
            "snippet": "",  # Google News gives no text beyond the headline
            "published": entry_date(e),
            "outlet": outlet or "Google News",
        })
    return out


def bing_news(query: str) -> list[dict]:
    """Bing returns about a dozen results a page; a few pages plus newest-first gives most of them."""
    base = f"https://www.bing.com/news/search?q={quote_plus(query)}&format=rss&setlang=en-US&cc=US"
    entries, seen = [], set()
    for extra in ("", "&first=11", "&first=21", "&first=31", '&qft=sortbydate%3d"1"'):
        for e in feedparser.parse(get(base + extra).content).entries:
            link = e.get("link", "")
            link = parse_qs(urlsplit(link).query).get("url", [link])[0]  # Bing wraps the outlet's link
            if link not in seen:
                seen.add(link)
                entries.append((e, link))
    out = []
    for e, link in entries:
        out.append({
            "title": strip_html(e.get("title", ""), 300),
            "url": link,
            "snippet": strip_html(e.get("summary", "")),
            "published": entry_date(e),
            "outlet": e.get("news_source") or urlsplit(link).netloc.removeprefix("www."),
        })
    return out


def fetch_courtlistener(src: dict, since: date) -> list[dict]:
    q = quote_plus(src["query"])
    feed = feedparser.parse(get(
        f"https://www.courtlistener.com/feed/search/?q={q}&type=o&order_by=dateFiled+desc"
    ).content)
    out = []
    for e in feed.entries:
        link = e.get("link", "")
        if link.startswith("/"):
            link = "https://www.courtlistener.com" + link
        out.append({
            "title": strip_html(e.get("title", ""), 300),
            "url": link,
            "snippet": strip_html(e.get("summary", ""), 1200),
            "published": entry_date(e),
            "outlet": "CourtListener",
        })
    return out


def fetch_federal_register(src: dict, since: date) -> list[dict]:
    params = {
        "conditions[agencies][]": src["agency"],
        "conditions[publication_date][gte]": since.isoformat(),
        "order": "newest",
        "per_page": 50,
        "fields[]": ["title", "abstract", "html_url", "publication_date", "type", "agencies"],
    }
    if src.get("term"):
        params["conditions[term]"] = src["term"]
    data = get("https://www.federalregister.gov/api/v1/documents.json", params=params).json()
    out = []
    for d in data.get("results", []):
        agency = ", ".join(a.get("name", "") for a in d.get("agencies") or [] if a.get("name"))
        out.append({
            "title": d.get("title", ""),
            "url": d.get("html_url", ""),
            "snippet": f"{d.get('type', '')} from {agency}. {d.get('abstract') or ''}".strip()[:1200],
            "published": d.get("publication_date"),
            "outlet": "Federal Register",
        })
    return out


class _LinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links, self._href, self._text = [], None, []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._text = []

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href:
            self.links.append((self._href, re.sub(r"\s+", " ", "".join(self._text)).strip()))
            self._href = None


SKIP_LINK = re.compile(r"unsubscribe|preferences|privacy|manage|view in browser|log ?in|sign ?in|terms", re.I)


def fetch_imap(src: dict, since: date) -> list[dict]:
    host, user, pw = (os.environ.get(k) for k in ("IMAP_HOST", "IMAP_USER", "IMAP_PASSWORD"))
    if not (host and user and pw):
        raise RuntimeError("IMAP_HOST, IMAP_USER and IMAP_PASSWORD are not set")
    out = []
    with imaplib.IMAP4_SSL(host) as box:
        box.login(user, pw)
        box.select(src.get("folder", "INBOX"))
        _, ids = box.search(None, "UNSEEN", "SINCE", since.strftime("%d-%b-%Y"))
        for msg_id in ids[0].split():
            _, data = box.fetch(msg_id, "(RFC822)")
            msg = email.message_from_bytes(data[0][1])
            sender = str(make_header(decode_header(msg.get("From", ""))))
            outlet = parseaddr(sender)[0] or parseaddr(sender)[1]
            sent = email.utils.parsedate_to_datetime(msg["Date"]).date().isoformat() if msg["Date"] else None
            for part in msg.walk():
                if part.get_content_type() != "text/html":
                    continue
                parser = _LinkParser()
                parser.feed(part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "replace"))
                for href, text in parser.links:
                    if len(text) >= 30 and href.startswith("http") and not SKIP_LINK.search(text):
                        out.append({"title": text, "url": href, "snippet": "", "published": sent, "outlet": outlet})
    return out


ADAPTERS = {
    "rss": fetch_rss,
    "google_news": fetch_google_news,
    "courtlistener": fetch_courtlistener,
    "federal_register": fetch_federal_register,
    "imap": fetch_imap,
}


def keyword_matcher(keywords: list[str]):
    parts = []
    for kw in keywords:
        word = re.escape(kw.rstrip("*").lower())
        parts.append(rf"\b{word}" if kw.endswith("*") else rf"\b{word}\b")
    pattern = re.compile("|".join(parts), re.I)
    return lambda text: bool(pattern.search(text))


def fetch_all(sources: dict, lookback_days: int, log=print) -> list[dict]:
    since = date.today() - timedelta(days=lookback_days)
    matches = keyword_matcher(sources.get("keywords", []))
    results = []
    for src in sources["source"]:
        if not src.get("enabled", True):
            continue
        try:
            items = ADAPTERS[src["kind"]](src, since)
        except Exception as exc:  # one broken feed shouldn't stop the run
            log(f"  {src['name']}: failed ({exc})")
            continue
        kept = 0
        for it in items:
            if not it["title"] or not it["url"].startswith(("https://", "http://")):
                continue
            if it["published"] and it["published"] < since.isoformat():
                continue
            if src.get("filter") and not matches(f"{it['title']} {it['snippet']}"):
                continue
            it["source"] = src["name"]
            it["source_type"] = src.get("type", "news")
            results.append(it)
            kept += 1
        log(f"  {src['name']}: {kept} of {len(items)}")
    return results

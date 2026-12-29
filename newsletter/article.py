"""Read an article's text so there is more than a headline to summarize.

Only free pages are read. Paywalled or blocked pages give little or no text and are skipped.
Google News links are turned back into the outlet's own link first, where Google allows it."""

import re
import time

import requests

BROWSER = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"
}
BLOCKED = re.compile(r"enable (js|javascript)|disable any ad blocker|are you a robot|access denied|subscribe to continue", re.I)
# Lines that are page furniture, not the article: cookie notices, share buttons, audio players.
FURNITURE = re.compile(
    r"cookie|technical storage or access|tracking technologies|share on (facebook|x|twitter)|opens in new window"
    r"|audio player|sign up for (our|the) newsletter|all rights reserved",
    re.I,
)
# Sites that refuse automated readers or put everything behind a paywall, and video pages with no article.
UNREADABLE = re.compile(
    r"//([^/]+\.)?(reuters|msn|wsj|nytimes|bloomberg|ft|washingtonpost|economist|youtube|facebook)\.com/|/videos?/",
    re.I,
)
MAX_CHARS = 2500


_decode_failures = 0  # Google refuses to translate links from some servers; stop asking after a few misses


def real_url(url: str) -> str | None:
    """The outlet's own address for a Google News link; other links come back unchanged."""
    global _decode_failures
    if "news.google.com" not in url:
        return url
    if _decode_failures >= 5:
        return None
    try:
        from googlenewsdecoder import gnewsdecoder

        d = gnewsdecoder(url, interval=0.5)
        if d.get("success") and d.get("decoded_url"):
            _decode_failures = 0
            return d["decoded_url"]
    except Exception:
        pass
    _decode_failures += 1
    return None


def read_page(link: str) -> bytes:
    """A web page, given up on if it is huge, slow or not a page at all, so one bad link can't stall a fetch."""
    give_up = time.monotonic() + 25
    with requests.get(link, headers=BROWSER, timeout=15, stream=True) as r:
        if r.status_code != 200 or "html" not in r.headers.get("Content-Type", "html"):
            return b""
        page = b""
        for chunk in r.iter_content(chunk_size=1 << 16):
            page += chunk
            if len(page) > 5_000_000 or time.monotonic() > give_up:
                return b""
    return page


def article_text(url: str) -> tuple[str | None, str]:
    """Returns (outlet link, main text). The text is empty when the page can't be read."""
    link = real_url(url)
    if not link:
        return None, ""
    if UNREADABLE.search(link):
        return link, ""
    try:
        import trafilatura

        page = read_page(link)
        if not page:
            return link, ""
        text = trafilatura.extract(page) or ""
    except Exception:
        return link, ""
    text = re.sub(r"[ \t]+", " ", text)
    text = "\n".join(line.strip() for line in text.split("\n") if line.strip() and not FURNITURE.search(line))
    if len(text) < 200 or BLOCKED.search(text[:300]):
        return link, ""
    return link, text[:MAX_CHARS]

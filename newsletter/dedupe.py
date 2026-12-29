"""Group items about the same story. Exact URL repeats are dropped; near-identical headlines
and headlines naming the same court case are folded into one story with several links."""

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from rapidfuzz import fuzz

TRACKING = re.compile(r"^(utm_|fbclid|gclid|mc_|cmpid|ref$|src$|smid|sh$|ito$)", re.I)


def clean_url(url: str) -> str:
    """The link readers get: same address without tracking parameters."""
    parts = urlsplit(url.strip())
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not TRACKING.match(k)])
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))


def canonical_url(url: str) -> str:
    """The key used to spot the same link twice."""
    parts = urlsplit(clean_url(url))
    host = parts.netloc.lower().removeprefix("www.")
    path = parts.path.rstrip("/") or "/"
    return urlunsplit(("https", host, path, parts.query, ""))


def normalize_title(title: str) -> str:
    t = title.lower()
    t = re.sub(r"[‘’“”'\"]", "", t)
    t = re.sub(r"[^a-z0-9 ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


CASE = re.compile(r"\b([A-Z][\w.&'-]*(?:\s+[A-Z][\w.&'-]*){0,4})\s+v\.?\s+([A-Z][\w.&'-]*(?:\s+[A-Z][\w.&'-]*){0,4})")


def case_name(title: str) -> str | None:
    m = CASE.search(title)
    if not m:
        return None
    first = m.group(1).split()[-1].lower()
    second = m.group(2).split()[0].lower()
    return f"{first} v {second}"


def same_story(a: str, b: str) -> bool:
    na, nb = normalize_title(a), normalize_title(b)
    if not na or not nb:
        return False
    if fuzz.token_sort_ratio(na, nb) >= 88:
        return True
    if min(len(na.split()), len(nb.split())) >= 6 and fuzz.token_set_ratio(na, nb) >= 95:
        return True
    ca, cb = case_name(a), case_name(b)
    return bool(ca and ca == cb)


SOURCE_RANK = {"court": 0, "government": 1, "news": 2}


def link_rank(item) -> tuple:
    """Lower is better: court and government records first, then direct outlet links,
    with Google News redirect links last."""
    google = "news.google.com" in item["url"]
    return (SOURCE_RANK.get(item["source_type"], 3), google)

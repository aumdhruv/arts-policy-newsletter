"""Fold repeat stories together.

Outlets word the same news differently ("Gotye sues Doechii..." and "Doechii said Gotye OK'd
her sample..."), so exact headline matching misses most repeats. Two headlines count as the
same story when they share enough uncommon words, weighted so that names like "Gotye" count
for much more than words like "lawsuit". Court records and government notices are only joined
to each other by case name, since many of them share boilerplate wording."""

import math
from collections import defaultdict
from datetime import date, timedelta

from .dedupe import case_name, normalize_title, same_story

STOP = set("""a an the and or but of to in on at for from by with as is are was were be been being it its this
that these those his her their our your my he she they we you i not no over after before about into than then up
down out new says say said will would could should may might can just more most how why what who when where which
amid against vs v re""".split())
WINDOW_DAYS = 5          # repeats are published within a few days of each other
PROTECTED = ("approved", "held", "rejected")


def stem(word: str) -> str:
    for suffix in ("ing", "ed", "es", "s"):
        if len(word) > len(suffix) + 3 and word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def words(title: str) -> frozenset:
    return frozenset(stem(w) for w in normalize_title(title).split() if w not in STOP and len(w) > 1)


def close_in_time(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return True
    try:
        return abs((date.fromisoformat(a[:10]) - date.fromisoformat(b[:10])).days) <= WINDOW_DAYS
    except ValueError:
        return True


def regroup(db, cfg, log=print) -> int:
    """Merge repeat stories among recent ones that haven't gone out. Returns how many were folded in."""
    since = (date.today() - timedelta(days=cfg["lookback_days"] + 14)).isoformat()
    stories = {
        r["id"]: r for r in db.execute(
            """SELECT id, headline, status, sort_status, published FROM stories
               WHERE status != 'merged' AND issue_id IS NULL AND created_at >= ?""",
            (since,),
        ).fetchall()
    }
    if not stories:
        return 0
    rows = db.execute(
        f"""SELECT story_id, title, source_type, published FROM items
            WHERE story_id IN ({",".join("?" * len(stories))})""",
        list(stories),
    ).fetchall()

    # One entry per headline: each item's title, plus the rewritten headline.
    entries = [(r["story_id"], r["title"], r["source_type"], r["published"]) for r in rows]
    entries += [(sid, s["headline"], "news", s["published"]) for sid, s in stories.items() if s["sort_status"] != "new"]
    toks = [words(e[1]) for e in entries]

    df: dict[str, int] = defaultdict(int)
    for t in toks:
        for w in t:
            df[w] += 1
    n = len(entries)
    weight = {w: math.log(n / c) ** 2 for w, c in df.items()}
    norm = [math.sqrt(sum(weight[w] for w in t)) or 1.0 for t in toks]

    # Only compare headlines that share at least one word that isn't everywhere.
    postings: dict[str, list[int]] = defaultdict(list)
    for i, t in enumerate(toks):
        for w in t:
            if df[w] <= max(25, n // 10):
                postings[w].append(i)

    parent = {sid: sid for sid in stories}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    protected_root = {sid: (s["status"] in PROTECTED or s["sort_status"] == "edited") for sid, s in stories.items()}

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra == rb or (protected_root[ra] and protected_root[rb]):
            return  # never fold together two stories the editor has already handled
        keep, drop = (ra, rb) if (protected_root[ra] or (not protected_root[rb] and ra < rb)) else (rb, ra)
        parent[drop] = keep
        protected_root[keep] = protected_root[keep] or protected_root[drop]

    for i in range(n):
        candidates = {j for w in toks[i] for j in postings.get(w, ()) if j > i}
        for j in candidates:
            si, sj = entries[i][0], entries[j][0]
            if si == sj or find(si) == find(sj) or not close_in_time(entries[i][3], entries[j][3]):
                continue
            if match(entries[i], entries[j], toks[i], toks[j], weight, norm[i], norm[j]):
                union(si, sj)

    folded = 0
    for sid in stories:
        root = find(sid)
        if root == sid:
            continue
        db.execute("UPDATE items SET story_id = ? WHERE story_id = ?", (root, sid))
        db.execute(
            "UPDATE stories SET status = 'merged', merged_into = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (root, sid),
        )
        # The kept story now has more sources to summarize from, unless the editor already handled it.
        if not protected_root[root] and stories[root]["sort_status"] in ("sorted", "keyword"):
            db.execute("UPDATE stories SET sort_status = 'new' WHERE id = ?", (root,))
        folded += 1
    db.commit()
    if folded:
        log(f"Folded {folded} repeat stories together")
    return folded


def match(a, b, ta, tb, weight, na, nb) -> bool:
    record_a, record_b = a[2] != "news", b[2] != "news"
    if record_a and record_b:
        # Court records and government notices: only the same case.
        ca, cb = case_name(a[1]), case_name(b[1])
        return bool(ca and ca == cb)
    if same_story(a[1], b[1]):
        return True
    shared = ta & tb
    if len(shared) < 2:
        return False
    score = sum(weight[w] for w in shared) / (na * nb)
    return (len(shared) >= 3 and score >= 0.4) or score >= 0.55

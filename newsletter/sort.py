"""Sort queued stories: is it on topic, which section, a plain headline and a two or three
sentence summary. Everything written here lands in the queue for a person to check.

The work is done by Qwen3 4B, a free open-source summarizer (Apache 2.0) that runs on the machine
doing the fetch. Without it, sections are guessed from keywords and summaries are left blank.

A story that still has no real summary after sorting is kept out of the queue (status 'nosummary').
If more coverage arrives later it is sorted again and shows up once it has one."""

import json
import os
import re
import time
from pathlib import Path

from .article import UNREADABLE, article_text
from .config import ROOT
from .dedupe import link_rank, same_story

GUIDE = """You sort items for {name}, a newsletter that rounds up arts and entertainment law and policy news every two weeks. It gives links and facts, never opinions.

Decide:
- relevant: true only if the item is about law or public policy affecting the arts, entertainment, media or cultural institutions (courts, lawsuits, copyright, censorship, government funding, visas, regulation). False for reviews, celebrity news, obituaries, general business news, and law news that has nothing to do with the arts.
- relevance: 3 = clearly belongs, 2 = probably, 1 = marginal, 0 = off topic.
- section: one of the sections below.
- headline: a short factual headline in sentence case, at most 14 words, using only facts in the item. Name the parties, court or agency when the text gives them.
- summary: two or three plain sentences of fact taken only from the Text lines: who did what, which court or agency, the claims or decision, amounts, dates, and what happens next if the text says. One sentence is fine when the text is short. Do not repeat the headline. Do not add anything the text does not say, and never mention the text itself or what it leaves out. No opinions, no predictions, no adjectives of judgment. If there is no Text line, set summary to an empty string. Never use em dashes.

Sections:
{sections}"""


def item_schema(sections: list[str]) -> dict:
    return {
        "type": "object",
        "properties": {
            "relevant": {"type": "boolean"},
            "relevance": {"type": "integer", "enum": [0, 1, 2, 3]},
            "section": {"type": "string", "enum": sections},
            "headline": {"type": "string"},
            "summary": {"type": "string"},
        },
        "required": ["relevant", "relevance", "section", "headline", "summary"],
        "additionalProperties": False,
    }


def guide(cfg) -> str:
    help_text = "\n".join(f"- {s}: {cfg.get('section_help', {}).get(s, '')}" for s in cfg["sections"])
    return GUIDE.format(name=cfg["name"], sections=help_text)


TEXT_BUDGET = 2000  # characters of article text given to the summarizer per story


def describe(story, items) -> str:
    lines = [f"Headline: {story['headline']}", f"Date: {story['published'] or 'unknown'}"]
    budget = TEXT_BUDGET
    for it in sorted(items, key=lambda i: -len(i["snippet"] or ""))[:3]:
        lines.append(f"Source: {it['outlet'] or it['source']} ({it['source_type']})")
        if it["snippet"] and budget > 200:
            lines.append(f"Text: {it['snippet'][:budget]}")
            budget -= len(it["snippet"][:budget])
    return "\n".join(lines)


def on_topic(text: str, items) -> bool:
    """True if the text is about this story: it contains at least half the words of one of the
    story's headlines. Catches pages that returned a cookie notice or a list of other stories."""
    from .group import words

    found = words(text)
    return any(w and len(w & found) / len(w) >= 0.5 for w in (words(i["title"]) for i in items))


def add_article_text(db, items) -> list:
    """Most links arrive with a headline and little else. Read up to six of the story's free
    articles until there is enough text to summarize, and keep the text and the outlet's own link."""
    items = [dict(i) for i in items]
    for it in items:  # text saved earlier that turns out to be a cookie notice or another page
        if len(it["snippet"] or "") >= 300 and not on_topic(it["snippet"], items):
            it["snippet"] = ""
            db.execute("UPDATE items SET snippet = '' WHERE id = ?", (it["id"],))
    if max((len(i["snippet"] or "") for i in items), default=0) >= 800:
        db.commit()
        return items  # already has a full article, not just a few short snippets
    tries = 0
    for it in sorted(items, key=lambda i: (bool(UNREADABLE.search(i["url"])), *link_rank(i))):
        if tries >= 6:
            break
        if len(it["snippet"] or "") >= 800:
            continue
        link, text = article_text(it["url"])
        if link is None:
            continue  # a Google link that couldn't be traced back; nothing was read, so it doesn't count
        tries += 1
        if link and link != it["url"]:
            it["url"] = link
            db.execute("UPDATE items SET url = ? WHERE id = ?", (link, it["id"]))
        if text and not on_topic(text, items):
            text = ""
        if len(text) > len(it["snippet"] or ""):
            it["snippet"] = text
            db.execute("UPDATE items SET snippet = ? WHERE id = ?", (text, it["id"]))
            if len(text) >= 800:
                break
    db.commit()
    return items


def restates(summary: str, headline: str) -> bool:
    """A summary no longer than a headline that says the same thing adds nothing. A longer one
    naturally repeats the headline's words and is kept."""
    from .group import words

    if len(summary.split()) > len(headline.split()) + 6:
        return False
    s, h = words(summary), words(headline)
    return same_story(summary, headline) or (bool(s) and len(s & h) / len(s) >= 0.5)


def clean(text: str) -> str:
    return re.sub(r"\s*\u2014\s*", ", ", text).strip()


RETRY_NOTE = (
    "Note: an earlier summary of this item only repeated the headline. Write two or three sentences "
    "with facts from the Text lines that the headline does not already say."
)

# Words that make an item arts law even when the summarizer judges it off topic.
ALWAYS_RELEVANT = re.compile(r"copyright|trademark|infring|fair use|royalt|right of publicity|likeness rights", re.I)

QUOTES = "'\"\u2018\u2019\u201c\u201d"
CONNECTORS = {"of", "and", "the", "for", "de", "la", "on", "in", "&"}  # inside names: Court of Appeal


def core(token: str) -> str:
    """A headline word without its punctuation or possessive: ‘Getty’s’ -> Getty."""
    return re.sub(r"['\u2019]s$", "", token.strip(QUOTES + "()[],:;?!.")).strip(QUOTES)


def title_cased(headline: str) -> bool:
    longer = [c for c in map(core, headline.split()[1:]) if len(c) > 3 and c[:1].isalpha()]
    return bool(longer) and sum(c[0].isupper() for c in longer) / len(longer) >= 0.6


def sentence_case(headline: str, evidence: str) -> str:
    """Turn a Title Case headline into sentence case. A word keeps its capital if it is the first
    word, an acronym, inside a quoted title, part of a name found in the article or summary, or
    written with a capital in the middle of a sentence there at least as often as without."""
    if not title_cased(headline):
        return headline  # already sentence case
    from .group import stem

    tokens = headline.split()
    cores = [core(t) for t in tokens]

    caps, lower, first, names = {}, {}, set(), {}
    for sentence in re.split(r"[.!?:;\n]+", evidence):
        ws = [core(w) for w in sentence.split()]
        run = []
        for i, w in enumerate(ws + [""]):
            if i == 0 and w[:1].isupper():
                first.add(stem(w.lower()))
            if i > 0 and w[:1].isupper():
                caps[stem(w.lower())] = caps.get(stem(w.lower()), 0) + 1
                run.append(w)
                continue
            if w[:1].islower():
                lower[stem(w)] = lower.get(stem(w), 0) + 1
            if run and w in CONNECTORS:
                run.append(w)
                continue
            while run and run[-1] in CONNECTORS:
                run.pop()
            if len(run) > 1:
                names[" ".join(run).lower()] = run
            run = []

    quoted = [m.span(1) for m in re.finditer(r"(?:^|\s)[\u2018\u201c\"'](.+?)[\u2019\u201d\"'](?=[\s,:;.?!]|$)", headline)]
    keep, pos = [], 0
    for t, c in zip(tokens, cores):
        start = headline.index(t, pos)
        pos = start + len(t)
        parts = c.split("-")
        keep.append(
            not keep  # first word
            or any(a <= start + 1 and start < b for a, b in quoted)
            or (c.isupper() and len(c) > 1)  # acronym
            or any(ch.isupper() for p in parts for ch in p[1:])  # McLean, iPhone
            or c[:1].isdigit()
            or caps.get(stem(c.lower()), 0) > lower.get(stem(c.lower()), 0)  # written as a name in the text
            or (stem(c.lower()) in first and stem(c.lower()) not in lower)  # only seen starting a sentence
        )
    # Names of several words found in the text ("Court of Appeal") take the text's own spelling.
    for size in range(5, 1, -1):
        for i in range(1, len(tokens) - size + 1):
            found = names.get(" ".join(cores[i:i + size]).lower())
            if found:
                for k in range(size):
                    tokens[i + k] = tokens[i + k].replace(cores[i + k], found[k], 1)
                    keep[i + k] = True

    out = []
    for t, c, k in zip(tokens, cores, keep):
        if not k and c:
            t = t.replace(c, "-".join(p[:1].lower() + p[1:] for p in c.split("-")), 1)
        out.append(t)
    return " ".join(out)


# Summarizer

class Sorter:
    def __init__(self, cfg, log):
        from llama_cpp import Llama, LlamaGrammar

        path = ROOT / cfg["summarizer"]["file"]
        if not path.exists():
            download(cfg["summarizer"]["download"], path, log)
        cores = os.cpu_count() or 2
        threads = cores // 2 if cores > 4 else cores
        try:
            self.engine = Llama(model_path=str(path), n_ctx=4096, n_threads=threads, verbose=False)
        except ValueError:  # a damaged download: get a fresh copy
            path.unlink()
            download(cfg["summarizer"]["download"], path, log)
            self.engine = Llama(model_path=str(path), n_ctx=4096, n_threads=threads, verbose=False)
        self.system = guide(cfg)
        self.grammar = LlamaGrammar.from_json_schema(json.dumps(item_schema(cfg["sections"])), verbose=False)

    def sort_one(self, story, items, note: str = "") -> dict:
        prompt = describe(story, items) + (f"\n\n{note}" if note else "")
        out = self.engine.create_chat_completion(
            messages=[{"role": "system", "content": self.system}, {"role": "user", "content": prompt}],
            grammar=self.grammar,
            temperature=0.1,
            max_tokens=400,
        )
        return json.loads(out["choices"][0]["message"]["content"])


def download(url: str, path: Path, log) -> None:
    import requests

    log(f"Downloading the summarizer to {path.name} (about 2.5 GB, only the first time)")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    for attempt in range(4):
        try:
            with requests.get(url, stream=True, timeout=60) as r:
                r.raise_for_status()
                with open(tmp, "wb") as f:
                    for chunk in r.iter_content(chunk_size=1 << 20):
                        f.write(chunk)
                expected = int(r.headers.get("Content-Length") or 0)
            if expected and tmp.stat().st_size != expected:
                raise OSError("the download was cut short")
            break
        except (requests.RequestException, OSError) as exc:
            if attempt == 3:
                raise
            log(f"  Download failed ({exc}), trying again")
            time.sleep(15 * (attempt + 1))
    tmp.replace(path)


def make_sorter(cfg, log):
    try:
        return Sorter(cfg, log)
    except ImportError:
        log("The summarizer (llama-cpp-python) is not installed.")
        return None


# Keyword fallback

KEYWORD_SECTIONS = [
    ("Visas", r"\bvisa|o-1|p-1|uscis|immigra"),
    ("Funding", r"endowment|\bnea\b|\bneh\b|imls|grant|funding|budget|public broadcasting"),
    ("Copyright", r"copyright|trademark|fair use|infring|licens|publicity"),
    ("Free Speech", r"first amendment|free speech|censor|\bbans?\b|banned|obscen"),
    ("Courts", r"court|judge|lawsuit|\bsue|ruling|appeal|settle"),
]


def keyword_section(text: str, sections: list[str]) -> str:
    for name, pattern in KEYWORD_SECTIONS:
        if name in sections and re.search(pattern, text, re.I):
            return name
    return sections[0]


# Run

def run(db, cfg, log=print, deadline: float | None = None) -> None:
    """Sort waiting stories, newest first, until they run out or the deadline (time.monotonic) passes."""
    if deadline is None:
        deadline = time.monotonic() + cfg["summarizer"].get("max_minutes", 45) * 60
    limit = cfg["summarizer"].get("max_per_run", 300)
    pending = db.execute(
        "SELECT * FROM stories WHERE sort_status = 'new' AND status != 'merged' ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()
    if not pending:
        log("Nothing new to sort.")
        return

    if time.monotonic() > deadline:
        log(f"Out of time, so {len(pending)} stories wait for the next fetch.")
        return

    sorter = make_sorter(cfg, log)
    if sorter is None and db.postgres:
        # On the live site a story without a summary must not reach the queue, so leave them waiting.
        raise RuntimeError("the summarizer did not load; new stories are saved and will be sorted next time")
    if sorter is None:
        log("No summarizer available, so sections are keyword guesses and summaries are left blank.")
    else:
        log(f"Sorting {len(pending)} stories")

    started, done, with_text = time.time(), 0, 0
    for story in pending:
        if time.monotonic() > deadline:
            log("  Out of time; the rest are sorted next time.")
            break
        items = db.execute("SELECT * FROM items WHERE story_id = ?", (story["id"],)).fetchall()
        if sorter is not None:
            items = add_article_text(db, items)
            with_text += any(i["snippet"] for i in items)
        if sorter is None:
            text = " ".join([story["headline"]] + [i["snippet"] for i in items])
            db.execute(
                "UPDATE stories SET section = ?, sort_status = 'keyword', updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (keyword_section(text, cfg["sections"]), story["id"]),
            )
            continue
        try:
            r = sorter.sort_one(story, items)
        except Exception as exc:
            # Hide it instead of trying the same story again every morning. New coverage brings it back.
            log(f"  story {story['id']} failed: {exc}")
            db.execute("UPDATE stories SET sort_status = 'sorted', status = 'nosummary' WHERE id = ?", (story["id"],))
            db.commit()
            continue
        has_text = any(i["snippet"] for i in items)
        headline = clean(r["headline"]) or story["headline"]
        summary = clean(r["summary"])
        # A summary that only repeats the headline adds nothing: ask once more for the details.
        if has_text and (not summary or restates(summary, headline)):
            try:
                summary = clean(sorter.sort_one(story, items, note=RETRY_NOTE)["summary"])
            except Exception:
                summary = ""
        # With no article text there is nothing to summarize.
        if not has_text or restates(summary, headline):
            summary = ""
        # Article text, the summary, and other outlets' headlines written in sentence case show which words are names.
        evidence = [summary] + [i["snippet"] or "" for i in items] + [i["title"] for i in items if not title_cased(i["title"])]
        headline = sentence_case(headline, "\n".join(evidence))

        relevant, relevance, section = bool(r["relevant"]) and r["relevance"] > 0, r["relevance"], r["section"]
        titles = " ".join([story["headline"]] + [i["title"] for i in items])
        if not relevant and ALWAYS_RELEVANT.search(titles):
            relevant, relevance = True, max(relevance, 1)
            section = keyword_section(titles, cfg["sections"])
        new_status = "filtered" if not relevant else ("pending" if summary else "nosummary")
        db.execute(
            """UPDATE stories SET headline = ?, summary = ?, section = ?, relevance = ?, sort_status = 'sorted',
               status = CASE WHEN status IN ('pending', 'filtered', 'nosummary') THEN ? ELSE status END,
               updated_at = CURRENT_TIMESTAMP WHERE id = ?""",
            (headline, summary, section, relevance, new_status, story["id"]),
        )
        done += 1
        db.commit()  # save each story right away so the editor sees it and nothing waits on it
        if done % 25 == 0:
            log(f"  {done} sorted ({time.time() - started:.0f}s)")
    db.commit()
    if sorter is not None:
        log(f"  {done} sorted in {time.time() - started:.0f}s, {with_text} of them with article text to summarize")

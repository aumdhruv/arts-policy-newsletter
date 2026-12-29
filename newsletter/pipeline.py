"""Fetch every source, drop repeats, group duplicates into stories, then sort new stories."""

import time
from datetime import date, datetime, timedelta, timezone

from . import sort
from .group import regroup
from .config import load_config, load_sources
from .db import ConnectionLost, connect
from .dedupe import canonical_url, clean_url, same_story
from .fetch import fetch_all


def ingest(db, items: list[dict], lookback_days: int) -> tuple[int, int]:
    since = (date.today() - timedelta(days=lookback_days + 14)).isoformat()
    recent = db.execute(
        """SELECT i.story_id, i.title FROM items i JOIN stories s ON s.id = i.story_id
           WHERE s.status != 'merged' AND s.created_at >= ?""",
        (since,),
    ).fetchall()
    known = [(r["story_id"], r["title"]) for r in recent]
    new_stories = new_links = 0

    for it in items:
        url = canonical_url(it["url"])
        if db.execute("SELECT 1 FROM items WHERE canonical_url = ?", (url,)).fetchone():
            continue
        story_id = next((sid for sid, title in known if same_story(title, it["title"])), None)
        if story_id is None:
            story_id = db.insert(
                "INSERT INTO stories (headline, published) VALUES (?, ?)", (it["title"], it["published"])
            )
            new_stories += 1
        else:
            new_links += 1
        db.execute(
            """INSERT INTO items (story_id, source, source_type, outlet, title, url, canonical_url, snippet, published)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (story_id, it["source"], it["source_type"], it["outlet"], it["title"], clean_url(it["url"]), url, it["snippet"], it["published"]),
        )
        known.append((story_id, it["title"]))
    db.commit()
    return new_stories, new_links


def resort_all(db, log) -> None:
    """Send every story the editor hasn't handled back through sorting, so it gets the current
    merging, article text and summary style."""
    db.execute(
        """UPDATE stories SET sort_status = 'new', status = 'pending'
           WHERE status IN ('pending', 'filtered', 'nosummary') AND sort_status IN ('sorted', 'keyword') AND issue_id IS NULL"""
    )
    db.commit()
    log("Re-sorting every story not yet handled by the editor")


def again(step, *args):
    """Do one step of the fetch, and do it over if the database connection drops partway through.
    Every step picks up from what is already saved, so repeating one never makes duplicates."""
    for attempt in range(4):
        try:
            return step(*args)
        except ConnectionLost:
            if attempt == 3:
                raise


FAILED = "Stopped with an error"
UNFINISHED = "Stopped before it finished"


def due(hours: int = 10) -> bool:
    """False if a fetch already worked in the last few hours. The backup run asks this first."""
    db = connect(patient=True)
    since = (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")
    row = db.execute(
        """SELECT 1 AS ok FROM fetch_runs WHERE finished_at IS NOT NULL AND started_at >= ?
           AND log NOT LIKE ? AND log NOT LIKE ? LIMIT 1""",
        (since, f"%{FAILED}%", f"%{UNFINISHED}%"),
    ).fetchone()
    db.close()
    return row is None


def run(log=print, rebuild: bool = False) -> None:
    cfg, sources = load_config(), load_sources()
    # One time limit for the whole fetch, however many rounds of sorting it takes.
    deadline = time.monotonic() + cfg["summarizer"].get("max_minutes", 45) * 60
    db = connect(patient=True)
    # Only one fetch runs at a time, so anything still open was cut off.
    db.execute(
        "UPDATE fetch_runs SET finished_at = CURRENT_TIMESTAMP, log = ? WHERE finished_at IS NULL", (UNFINISHED,)
    )
    db.commit()
    if rebuild:
        again(resort_all, db, log)
    run_id = db.insert("INSERT INTO fetch_runs (log) VALUES ('')")
    db.commit()
    lines: list[str] = []

    def say(msg: str) -> None:
        lines.append(msg)
        log(msg)

    def save_log() -> None:
        db.execute(
            "UPDATE fetch_runs SET finished_at = CURRENT_TIMESTAMP, log = ? WHERE id = ?", ("\n".join(lines), run_id)
        )
        db.commit()

    try:
        say("Fetching sources")
        items = fetch_all(sources, cfg["lookback_days"], say)
        if not items:
            raise RuntimeError("no source returned anything")
        stories, links = again(ingest, db, items, cfg["lookback_days"])
        say(f"{len(items)} items fetched, {stories} new stories, {links} added to existing stories as extra links")
        again(regroup, db, cfg, say)
        say("Sorting")
        again(sort.run, db, cfg, say, deadline)
        # The plainer headlines show a few more repeats; fold them and sort what changed.
        if again(regroup, db, cfg, say):
            again(sort.run, db, cfg, say, deadline)
    except BaseException as exc:
        db.rollback()
        say(f"{FAILED}: {str(exc) or type(exc).__name__}")
        raise
    finally:
        again(save_log)
        db.close()

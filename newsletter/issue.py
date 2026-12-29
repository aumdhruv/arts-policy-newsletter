"""Assemble an issue from approved stories, save it, and hand it to Buttondown as a draft."""

import json
import os
import re
from datetime import datetime, timedelta, timezone

import requests

from .dedupe import link_rank


MAX_LINKS = 3
SKIP_OUTLETS = ("facebook", "youtube", "msn", "yahoo")  # reposts, not reporting


class NothingToSave(Exception):
    """There are no approved stories, or another click has already saved them."""


def links_for(db, story_ids: list[int], limit: int | None = MAX_LINKS, preferred: list[str] = ()) -> dict[int, list[dict]]:
    """The links for many stories at once, with a single database query."""
    items = {sid: [] for sid in story_ids}
    if story_ids:
        marks = ",".join("?" * len(story_ids))
        for it in db.execute(f"SELECT * FROM items WHERE story_id IN ({marks}) ORDER BY id", story_ids).fetchall():
            items[it["story_id"]].append(it)
    return {sid: best_links(its, limit, preferred) for sid, its in items.items()}


def best_links(items: list, limit: int | None = MAX_LINKS, preferred: list[str] = ()) -> list[dict]:
    """The best few links for a story: court and government records first, then well-known
    outlets, then other outlets' own links ahead of Google redirects. A big story can have
    twenty; readers need three."""
    known = [p.lower() for p in preferred]

    def rank(it):
        outlet = (it["outlet"] or "").lower()
        is_known = any(outlet == k or outlet.startswith(k + " ") for k in known)
        source_rank, google = link_rank(it)
        return (source_rank, not is_known, google)

    items = sorted((i for i in items if i["url"].startswith(("https://", "http://"))), key=rank)
    links, seen = [], set()
    for it in items:
        outlet = it["outlet"] or it["source"]
        if outlet in seen or any(s in (outlet + it["url"]).lower() for s in SKIP_OUTLETS):
            continue
        seen.add(outlet)
        links.append({"outlet": outlet, "url": it["url"]})
    return links[:limit] or [{"outlet": i["outlet"] or i["source"], "url": i["url"]} for i in items[:1]]


def sentence(text: str) -> str:
    text = (text or "").strip()
    return text + "." if text and text[-1] not in ".!?\"')" else text


def headline_end(headline: str) -> str:
    """The headline with a period, unless it already ends in a question mark or other end punctuation."""
    text = " ".join((headline or "").split())
    return text if re.search(r"[.!?][\"'\u2019\u201d]?$", text) else text + "."


def draft_sections(db, cfg) -> list[dict]:
    rows = db.execute(
        """SELECT * FROM stories WHERE status = 'approved' AND issue_id IS NULL
           ORDER BY COALESCE(position, 9999), COALESCE(relevance, 0) DESC, published DESC"""
    ).fetchall()
    links = links_for(db, [r["id"] for r in rows], preferred=cfg.get("preferred_outlets", []))
    sections = []
    for name in cfg["sections"]:
        stories = [
            {"id": r["id"], "headline": r["headline"], "summary": sentence(r["summary"]), "links": links[r["id"]]}
            for r in rows
            if (r["section"] if r["section"] in cfg["sections"] else cfg["sections"][0]) == name
        ]
        if stories:
            sections.append({"name": name, "stories": stories})
    return sections


def plain(text: str) -> str:
    """Text that shows up in the email exactly as written, even with characters Markdown treats as formatting."""
    text = re.sub(r"([\\`*_\[\]<>~])", r"\\\1", " ".join((text or "").split()))
    return text.replace("{{", "{ {").replace("{%", "{ %")


def link_url(url: str) -> str:
    return url.replace("(", "%28").replace(")", "%29").replace(" ", "%20")


def to_markdown(issue: dict) -> str:
    parts = []
    if issue.get("intro"):
        parts.append(issue["intro"])
    for sec in issue["sections"]:
        parts.append(f"## {sec['name']}")
        for s in sec["stories"]:
            links = ", ".join(f"[{plain(l['outlet'])}]({link_url(l['url'])})" for l in s["links"])
            parts.append(" ".join(p for p in (f"**{plain(headline_end(s['headline']))}**", plain(s["summary"]), links) if p))
    return "\n\n".join(parts) + "\n"


def next_number(db) -> int:
    row = db.execute("SELECT MAX(number) AS n FROM issues").fetchone()
    return (row["n"] or 0) + 1


def finalize(db, cfg, subject: str, intro: str) -> dict:
    sections = draft_sections(db, cfg)
    if not sections:
        raise NothingToSave
    number = next_number(db)
    sent_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    ids = [s.pop("id") for sec in sections for s in sec["stories"]]
    issue = {"number": number, "subject": subject, "intro": intro, "sent_at": sent_at, "sections": sections}
    issue_id = db.insert(
        "INSERT INTO issues (number, subject, intro, body, sent_at) VALUES (?, ?, ?, ?, ?)",
        (number, subject, intro, json.dumps(issue, ensure_ascii=False), sent_at),
    )
    for i in ids:
        # If a second click got here first, its stories are taken: drop this copy.
        taken = db.execute(
            "UPDATE stories SET issue_id = ? WHERE id = ? AND issue_id IS NULL AND status = 'approved'", (issue_id, i)
        )
        if taken.rowcount != 1:
            db.rollback()
            raise NothingToSave
    db.commit()
    return issue


def load_issue(db, number: int) -> dict | None:
    row = db.execute("SELECT body FROM issues WHERE number = ?", (number,)).fetchone()
    return json.loads(row["body"]) if row else None


def update_issue(db, number: int, **changes) -> None:
    body = load_issue(db, number)
    if body is not None:
        body.update(changes)
        db.execute("UPDATE issues SET body = ? WHERE number = ?", (json.dumps(body, ensure_ascii=False), number))
        db.commit()


def emailed(db, issue: dict) -> bool | None:
    """Whether Buttondown has sent the issue. None if Buttondown can't say right now."""
    if issue.get("emailed") or not issue.get("draft_id"):
        return True  # issues without a saved draft id were sent by hand
    status = email_status(issue["draft_id"])
    if status in SENT:
        update_issue(db, issue["number"], emailed=True)
        return True
    return None if status is None else False


def public_issues(db, cfg) -> list[dict]:
    """Issues sent long enough ago to show on the public site, or posted early by the editor, newest first."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=cfg["archive_delay_days"])
    rows = db.execute("SELECT body FROM issues WHERE sent_at IS NOT NULL ORDER BY number DESC").fetchall()
    issues = [json.loads(r["body"]) for r in rows]
    return [
        i for i in issues
        if i.get("posted_early") or (datetime.fromisoformat(i["sent_at"]) <= cutoff and emailed(db, i) is not False)
    ]


def save_copies(db, cfg, folder) -> None:
    """Write each issue on the public site to its own file, as a record outside the database."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=cfg["archive_delay_days"])
    for r in db.execute("SELECT body FROM issues WHERE sent_at IS NOT NULL ORDER BY number").fetchall():
        i = json.loads(r["body"])
        sent_long_ago = datetime.fromisoformat(i["sent_at"]) <= cutoff and (i.get("emailed") or not i.get("draft_id"))
        if i.get("posted_early") or sent_long_ago:
            folder.mkdir(exist_ok=True)
            text = f"# {i['subject']}\n\n{i['sent_at'][:10]}\n\n{to_markdown(i)}"
            (folder / f"{i['number']:03d}.md").write_text(text, encoding="utf-8", newline="\n")


def post_now(db, number: int) -> None:
    """Put an issue on the public site now instead of waiting out the delay."""
    update_issue(db, number, posted_early=True)


def undo_save(db, number: int) -> str:
    """Put a saved issue's stories back under Next issue and delete its draft. Returns a problem to show, or ""."""
    issue = load_issue(db, number)
    if issue is None:
        return "That issue is already gone."
    if number != next_number(db) - 1:
        return "Only the newest issue can be undone."
    if issue.get("posted_early"):
        return "This issue is already on the website, so it can't be undone."
    if issue.get("draft_id"):
        status = email_status(issue["draft_id"])
        if status is None:
            return "Buttondown isn't answering right now. Try again in a few minutes."
        if status not in ("draft", "deleted"):
            return "This issue has already been sent, so it can't be undone."
        if status == "draft":
            buttondown("DELETE", f"/{issue['draft_id']}")
    row = db.execute("SELECT id FROM issues WHERE number = ?", (number,)).fetchone()
    db.execute("UPDATE stories SET issue_id = NULL WHERE issue_id = ?", (row["id"],))
    db.execute("DELETE FROM issues WHERE id = ?", (row["id"],))
    db.commit()
    return ""


def send_issue(db, number: int) -> str:
    """Email a saved issue to every subscriber. Returns a problem to show, or ""."""
    issue = load_issue(db, number)
    if issue is None or not issue.get("draft_id"):
        return "This issue has no email draft yet. Create the draft first."
    status = email_status(issue["draft_id"])
    if status in SENT:
        update_issue(db, number, emailed=True)
        return ""  # a second click: it is already on its way
    if status is None:
        return "Buttondown isn't answering right now, so nothing was sent. Try again in a few minutes."
    if status != "draft":
        return "The email draft is gone from Buttondown. Go back and create it again."
    buttondown(
        "PATCH", f"/{issue['draft_id']}", json={"status": "about_to_send"},
        headers={"X-Buttondown-Live-Dangerously": "true"},  # their way of confirming a real send
    )
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    db.execute("UPDATE issues SET sent_at = ? WHERE number = ?", (now, number))
    update_issue(db, number, emailed=True, sent_at=now)
    return ""


# Buttondown

SENT = ("sent", "about_to_send", "in_flight", "scheduled", "throttled", "resending")


def buttondown(method: str, path: str = "", timeout: int = 20, headers: dict | None = None, **kw) -> requests.Response:
    key = os.environ.get("BUTTONDOWN_API_KEY")
    if not key:
        raise RuntimeError("BUTTONDOWN_API_KEY is not set")
    r = requests.request(
        method, f"https://api.buttondown.com/v1/emails{path}",
        headers={"Authorization": f"Token {key}", **(headers or {})}, timeout=timeout, **kw,
    )
    r.raise_for_status()
    return r


def email_status(draft_id: str) -> str | None:
    """draft, sent and so on; "deleted" if it's gone; None if Buttondown can't be reached."""
    try:
        return buttondown("GET", f"/{draft_id}", timeout=6).json().get("status")
    except requests.HTTPError as exc:
        return "deleted" if exc.response.status_code == 404 else None
    except (requests.RequestException, RuntimeError, ValueError):
        return None


def buttondown_draft(db, issue: dict) -> None:
    """Create the draft email and remember its id."""
    # The first line keeps Buttondown's editor from reformatting the text if someone edits the draft there.
    body = "<!-- buttondown-editor-mode: plaintext -->\n" + to_markdown(issue)
    r = buttondown("POST", json={"subject": issue["subject"], "body": body, "status": "draft"})
    update_issue(db, issue["number"], draft_id=r.json().get("id", ""))

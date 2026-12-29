"""The web app: the public site at / and the password-protected editor at /editor."""

import hmac
import io
import json
import os
import secrets
import time
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from functools import wraps
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import requests
from flask import Flask, abort, g, redirect, render_template, request, session, url_for

from newsletter.config import load_config
from newsletter.db import connect as open_db
from newsletter.issue import (
    NothingToSave, buttondown_draft, draft_sections, email_status, emailed, finalize, headline_end, links_for, load_issue,
    next_number, post_now, public_issues, send_issue, to_markdown, undo_save,
)

HOSTED = bool(os.environ.get("VERCEL"))

app = Flask(__name__)
def _secret_key():
    """SECRET_KEY if set; otherwise a key derived from the password and database address, which stays the same across servers."""
    if os.environ.get("SECRET_KEY"):
        return os.environ["SECRET_KEY"]
    base = (os.environ.get("EDITOR_PASSWORD") or "") + "|" + (os.environ.get("DATABASE_URL") or "")
    if base == "|":
        return secrets.token_hex(32)
    return hmac.new(b"newsletter-session", base.encode(), "sha256").hexdigest()


app.secret_key = _secret_key()
app.config.update(SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_SECURE=HOSTED, PERMANENT_SESSION_LIFETIME=timedelta(days=30))

CFG = load_config()
TZ = ZoneInfo(CFG.get("timezone", "America/New_York"))
TABS = [("pending", "Queue"), ("held", "Held"), ("filtered", "Filtered out"), ("rejected", "Rejected")]


def connect():
    """One database connection per request, closed when the request ends."""
    if "db" not in g:
        g.db = open_db()
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


@app.after_request
def safety_headers(response):
    """Stop other sites from showing these pages inside their own."""
    response.headers.setdefault("Content-Security-Policy", "frame-ancestors 'none'; base-uri 'none'; object-src 'none'")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return response


@app.context_processor
def inject():
    # On the live site the fetch button needs a GitHub token. Without one it would only show an error, so it is hidden.
    return {"cfg": CFG, "can_fetch": not HOSTED or bool(os.environ.get("GITHUB_TOKEN"))}


app.template_filter("headline_end")(headline_end)


@app.template_filter("longdate")
def longdate(value: str | None) -> str:
    if not value:
        return ""
    d = datetime.fromisoformat(value[:10])
    if len(value) > 10 and (when := datetime.fromisoformat(value)).tzinfo:
        d = when.astimezone(TZ)  # an evening here is already tomorrow in UTC
    return f"{d:%B} {d.day}, {d.year}"


@app.template_filter("localtime")
def localtime(value: str | None) -> str:
    """UTC timestamp text from the database, shown in the newsletter's time zone."""
    if not value:
        return ""
    d = datetime.fromisoformat(value.replace(" ", "T")[:19]).replace(tzinfo=timezone.utc).astimezone(TZ)
    return f"{d:%B} {d.day}, {d:%I:%M %p}".replace(" 0", " ")


# Public site

@app.route("/")
def home():
    return render_template("site/index.html", issues=public_issues(connect(), CFG))


@app.route("/issues/<int:number>/")
def public_issue(number: int):
    issue = next((i for i in public_issues(connect(), CFG) if i["number"] == number), None)
    if issue is None:
        abort(404)
    return render_template("site/issue.html", issue=issue)


@app.errorhandler(404)
def not_found(_exc):
    return render_template("site/404.html"), 404


@app.errorhandler(405)
def wrong_method(_exc):
    """Reached by reloading a page that only makes sense after a button press."""
    return redirect(url_for("queue") if request.path.startswith("/editor") else url_for("home"))


@app.errorhandler(500)
def broken(_exc):
    if request.headers.get("X-Requested-With") == "fetch":
        return {"ok": False, "error": "That didn't save. Try again in a minute."}, 500
    return render_template("site/500.html"), 500


# Editor login

def editor_password() -> str | None:
    return os.environ.get("EDITOR_PASSWORD")


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if editor_password() is None and not HOSTED:
            return view(*args, **kwargs)  # running on your own computer with no password set
        if not session.get("editor"):
            if request.headers.get("X-Requested-With") == "fetch":
                return {"ok": False, "error": "You were logged out, so that didn't save. Reload the page and log in."}, 401
            # Send people back to the page they were on, not to a button's own address.
            back = request.path if request.method == "GET" else urlsplit(request.referrer or "").path
            return redirect(url_for("login", next=back))
        return view(*args, **kwargs)

    return wrapped


def visitor() -> str:
    """A code standing in for the visitor's internet address, so the address itself isn't stored."""
    address = request.headers.get("X-Real-Ip") if HOSTED else request.remote_addr
    return hmac.new(app.secret_key.encode(), (address or "").encode(), "sha256").hexdigest()[:20]


def too_many_tries(db) -> bool:
    """10 wrong passwords in 15 minutes from one place, or 200 in an hour from everywhere."""
    def ago(**kw):
        return (datetime.now(timezone.utc) - timedelta(**kw)).strftime("%Y-%m-%d %H:%M:%S")

    db.execute("DELETE FROM login_failures WHERE at < ?", (ago(hours=1),))
    db.commit()
    here = db.execute("SELECT COUNT(*) AS n FROM login_failures WHERE who = ? AND at >= ?", (visitor(), ago(minutes=15))).fetchone()["n"]
    return here >= 10 or db.execute("SELECT COUNT(*) AS n FROM login_failures").fetchone()["n"] >= 200


@app.route("/editor/login", methods=["GET", "POST"])
def login():
    error = ""
    if request.method == "POST" and too_many_tries(connect()):
        error = "Too many wrong passwords. Wait 15 minutes and try again."
    elif request.method == "POST":
        expected = editor_password()
        given = request.form.get("password", "")
        if expected and hmac.compare_digest(given.encode(), expected.encode()):
            session.permanent = True
            session["editor"] = True
            target = request.args.get("next", "")
            return redirect(target if target.startswith("/editor") else url_for("queue"))
        time.sleep(1)  # slows down guessing
        db = connect()
        db.execute("INSERT INTO login_failures (who) VALUES (?)", (visitor(),))
        db.commit()
        error = "That password is not right." if expected else "No editor password has been set up yet."
    return render_template("editor/login.html", error=error)


@app.post("/editor/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# Editor

def counts(db) -> dict:
    rows = db.execute(
        "SELECT status, COUNT(*) AS n FROM stories WHERE issue_id IS NULL AND sort_status != 'new' GROUP BY status"
    ).fetchall()
    return {r["status"]: r["n"] for r in rows}


def last_run(db):
    return db.execute("SELECT * FROM fetch_runs ORDER BY id DESC LIMIT 1").fetchone()


def fetch_running(run) -> bool:
    if not run or run["finished_at"]:
        return False
    started = datetime.fromisoformat(run["started_at"].replace(" ", "T")[:19]).replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - started < timedelta(hours=2)


def page(template: str, **ctx):
    db = connect()
    run = last_run(db)
    return render_template(
        template, counts=counts(db), last_run=run, running=fetch_running(run), **ctx
    )


@app.route("/editor/")
@login_required
def queue():
    status = request.args.get("status", "pending")
    section = request.args.get("section", "")
    if status not in dict(TABS):
        abort(404)
    db = connect()
    sql = "SELECT * FROM stories WHERE status = ? AND issue_id IS NULL AND sort_status != 'new'"
    args = [status]
    if section:
        sql += " AND section = ?"
        args.append(section)
    sql += " ORDER BY COALESCE(relevance, 1) DESC, published DESC, id DESC LIMIT 200"
    rows = db.execute(sql, args).fetchall()
    links = links_for(db, [r["id"] for r in rows], limit=None, preferred=CFG.get("preferred_outlets", []))
    stories = [dict(r, links=links[r["id"]]) for r in rows]
    section_counts = {
        r["section"]: r["n"]
        for r in db.execute(
            """SELECT section, COUNT(*) AS n FROM stories WHERE status = ? AND issue_id IS NULL
               AND sort_status != 'new' GROUP BY section""",
            (status,),
        )
    }
    total = section_counts.get(section, 0) if section else sum(section_counts.values())
    waiting = db.execute("SELECT COUNT(*) AS n FROM stories WHERE sort_status = 'new' AND status != 'merged'").fetchone()["n"]
    return page(
        "editor/queue.html", stories=stories, status=status, section=section, tabs=TABS,
        section_counts=section_counts, waiting=waiting, total=total,
    )


def story_problem(story, fields: dict, status: str | None) -> str:
    """Why a change to a story can't be saved, or "" if it can."""
    if story["status"] == "merged":
        return "This story was just combined with another one about the same thing. Reload the page to see it."
    if story["issue_id"]:
        return "This story is already in a saved issue."
    if "section" in fields and fields["section"] not in CFG["sections"]:
        return "Pick a section first."
    if "headline" in fields and not fields["headline"]:
        return "The headline is empty."
    if status == "approved":
        if not (fields.get("summary", story["summary"]) or "").strip():
            return "Write a summary before approving this story."
        if fields.get("section", story["section"]) not in CFG["sections"]:
            return "Pick a section first."
    return ""


@app.post("/editor/story/<int:story_id>")
@login_required
def update_story(story_id: int):
    db = connect()
    story = db.execute("SELECT * FROM stories WHERE id = ?", (story_id,)).fetchone()
    if not story:
        abort(404)
    fields = {k: request.form[k].strip() for k in ("headline", "summary", "section") if k in request.form}
    status = request.form.get("status")
    problem = story_problem(story, fields, status)
    if problem:
        if request.headers.get("X-Requested-With") == "fetch":
            return {"ok": False, "error": problem}, 400
        return page("editor/log.html", message=problem, log="")
    if status in ("pending", "approved", "held", "rejected"):
        fields["status"] = status
        if status != "approved":
            fields["position"] = None
    if any(k in fields for k in ("headline", "summary", "section")):
        fields["sort_status"] = "edited"  # so a later re-sort never overwrites the editor's wording
    if fields:
        sets = ", ".join(f"{k} = ?" for k in fields)
        db.execute(f"UPDATE stories SET {sets}, updated_at = CURRENT_TIMESTAMP WHERE id = ?", [*fields.values(), story_id])
        db.commit()
    if request.headers.get("X-Requested-With") == "fetch":
        return {"ok": True}
    return redirect(request.referrer or url_for("queue"))


@app.post("/editor/fetch")
@login_required
def run_fetch():
    repo, token = os.environ.get("GITHUB_REPO"), os.environ.get("GITHUB_TOKEN")
    if not repo and os.environ.get("VERCEL_GIT_REPO_SLUG"):
        repo = f'{os.environ.get("VERCEL_GIT_REPO_OWNER")}/{os.environ["VERCEL_GIT_REPO_SLUG"]}'
    if repo and token:
        try:
            r = requests.post(
                f"https://api.github.com/repos/{repo}/actions/workflows/fetch.yml/dispatches",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
                json={"ref": os.environ.get("GITHUB_BRANCH", "main")},
                timeout=20,
            )
        except requests.RequestException:
            return page("editor/log.html", message="GitHub isn't answering right now. Try again in a few minutes.", log="")
        message = (
            "The fetch has started. It runs on GitHub's free servers and usually takes 10 to 60 minutes. "
            "Sorted stories show up in the queue as they are done."
            if r.status_code == 204
            else f"GitHub did not start the fetch (status {r.status_code}). Check GITHUB_TOKEN."
        )
        return page("editor/log.html", message=message, log="")
    if HOSTED:
        return page("editor/log.html", message="Fetching from here needs GITHUB_TOKEN to be set.", log="")
    buf = io.StringIO()
    with redirect_stdout(buf):
        from newsletter import pipeline

        pipeline.run()
    return page("editor/log.html", message="Fetch finished.", log=buf.getvalue())


@app.route("/editor/fetches")
@login_required
def fetches():
    runs = connect().execute("SELECT * FROM fetch_runs ORDER BY id DESC LIMIT 15").fetchall()
    return page("editor/fetches.html", runs=runs)


@app.route("/editor/issue")
@login_required
def issue():
    db = connect()
    return page(
        "editor/issue.html", sections=draft_sections(db, CFG), number=next_number(db),
        today=longdate(datetime.now(TZ).isoformat()),
    )


@app.post("/editor/issue/move/<int:story_id>/<direction>")
@login_required
def move(story_id: int, direction: str):
    db = connect()
    for sec in draft_sections(db, CFG):
        ids = [s["id"] for s in sec["stories"]]
        if story_id not in ids:
            continue
        i = ids.index(story_id)
        j = i - 1 if direction == "up" else i + 1
        if 0 <= j < len(ids):
            ids[i], ids[j] = ids[j], ids[i]
        db.executemany("UPDATE stories SET position = ? WHERE id = ?", [(p, sid) for p, sid in enumerate(ids)])
        db.commit()
    return redirect(url_for("issue") + f"#s{story_id}")


@app.post("/editor/issue/finalize")
@login_required
def finalize_issue():
    db = connect()
    subject = request.form.get("subject", "").strip()
    intro = request.form.get("intro", "").strip()
    if not subject:
        return redirect(url_for("issue"))
    try:
        data = finalize(db, CFG, subject, intro)
    except NothingToSave:  # a double click or a reload: the first one already saved it
        return redirect(url_for("sent"))
    make_draft(db, data)
    return redirect(url_for("saved_issue", number=data["number"]))


def make_draft(db, data: dict) -> None:
    try:
        buttondown_draft(db, data)
    except (requests.RequestException, RuntimeError, ValueError) as exc:
        print(f"Buttondown draft for issue {data['number']} failed: {exc}")  # the saved page offers another try


@app.route("/editor/sent/<int:number>")
@login_required
def saved_issue(number: int):
    data = load_issue(connect(), number)
    if data is None:
        return redirect(url_for("sent"))
    # Issues saved before draft ids were kept have none, and theirs went out long ago.
    has_draft = bool(data.get("draft_id")) or bool(data.get("posted_early"))
    db = connect()
    return page(
        "editor/done.html", issue=data, has_draft=has_draft, markdown=to_markdown(data), sent=has_draft and emailed(db, data),
        can_undo=number == next_number(db) - 1 and not data.get("posted_early"),
    )


@app.post("/editor/sent/<int:number>/send")
@login_required
def send_now(number: int):
    try:
        problem = send_issue(connect(), number)
    except requests.HTTPError as exc:
        print(f"Sending issue {number} failed: {exc.response.text[:500]}")
        problem = "Buttondown wouldn't send this email. Nothing went out. Message Aum."
    except requests.RequestException:
        problem = "Buttondown didn't answer. Open this issue on the Sent page to see whether it went out before trying again."
    if problem:
        return page("editor/log.html", message=problem, log="")
    return redirect(url_for("saved_issue", number=number))


@app.post("/editor/sent/<int:number>/draft")
@login_required
def retry_draft(number: int):
    db = connect()
    data = load_issue(db, number)
    if data and (not data.get("draft_id") or email_status(data["draft_id"]) == "deleted"):
        make_draft(db, data)
    return redirect(url_for("saved_issue", number=number))


@app.post("/editor/sent/<int:number>/undo")
@login_required
def undo_issue(number: int):
    try:
        problem = undo_save(connect(), number)
    except requests.RequestException:
        problem = "Buttondown isn't answering right now. Try again in a few minutes."
    if problem:
        return page("editor/log.html", message=problem, log="")
    return redirect(url_for("issue"))


@app.route("/editor/sent")
@login_required
def sent():
    db = connect()
    delay = timedelta(days=CFG["archive_delay_days"])
    issues = []
    for r in db.execute("SELECT * FROM issues WHERE sent_at IS NOT NULL ORDER BY number DESC").fetchall():
        n = db.execute("SELECT COUNT(*) AS n FROM stories WHERE issue_id = ?", (r["id"],)).fetchone()["n"]
        public = datetime.fromisoformat(r["sent_at"]) + delay
        body = json.loads(r["body"])
        out = emailed(db, body)
        on_site = body.get("posted_early", False) or (public <= datetime.now(timezone.utc) and out is not False)
        no_draft = not body.get("draft_id") and not on_site
        state = "No draft yet" if no_draft else {True: "Sent", False: "Draft, not sent yet", None: "Not known right now"}[out]
        issues.append(dict(
            r, stories=n, public_on=public.date().isoformat(), on_site=on_site, state=state,
            can_undo=r["number"] == next_number(db) - 1 and not on_site and (no_draft or out is False),
        ))
    return page("editor/sent.html", issues=issues)


@app.post("/editor/sent/<int:number>/post")
@login_required
def post_issue_now(number: int):
    post_now(connect(), number)
    return redirect(url_for("sent"))

"""Checks for the editor and the daily fetch. Run: python -m pytest tests
Uses a throwaway SQLite file, or an empty Postgres database if TEST_DATABASE_URL is set."""

import json
import os
import time

import pytest

for name in ("DATABASE_URL", "BUTTONDOWN_API_KEY", "GITHUB_TOKEN", "EDITOR_PASSWORD", "VERCEL"):
    os.environ.pop(name, None)

from newsletter import db as dbmod, fetch, issue, pipeline, sort  # noqa: E402
from newsletter.config import load_config  # noqa: E402
from web import app as web  # noqa: E402

PG = os.environ.get("TEST_DATABASE_URL")
AJAX = {"X-Requested-With": "fetch"}


@pytest.fixture
def db(tmp_path, monkeypatch):
    if PG:
        monkeypatch.setenv("DATABASE_URL", PG)
    else:
        monkeypatch.setattr(dbmod, "DATA", tmp_path)
    d = dbmod.connect()
    for t in ("items", "stories", "issues", "fetch_runs", "login_failures"):
        d.execute(f"DELETE FROM {t}")
    d.commit()
    yield d
    d.close()


@pytest.fixture
def site(db):
    return web.app.test_client()


@pytest.fixture
def mail(monkeypatch):
    """A stand-in for Buttondown."""
    box = {"status": "draft", "calls": [], "down": False}

    class R:
        status_code = 200
        def __init__(self, data): self.data = data
        def json(self): return self.data

    def call(method, path="", timeout=20, headers=None, **kw):
        if box["down"]:
            raise issue.requests.ConnectionError("down")
        box["calls"].append((method, path, kw))
        if method == "PATCH":
            box["status"] = kw["json"]["status"]
        return R({"id": "em_1", "status": box["status"]})

    monkeypatch.setattr(issue, "buttondown", call)
    return box


def story(db, status="approved", headline="Court rules", summary="A court ruled.", section="Courts", sort_status="sorted"):
    sid = db.insert("INSERT INTO stories (headline, summary, section, status, sort_status, relevance, published) VALUES (?,?,?,?,?,3,'2026-12-20')",
                    (headline, summary, section, status, sort_status))
    db.execute("INSERT INTO items (story_id, source, source_type, outlet, title, url, canonical_url) VALUES (?,?,?,?,?,?,?)",
               (sid, "s", "news", "Reuters", headline, f"https://x.com/a_({sid})", f"x.com/{sid}"))
    db.commit()
    return sid


def get(db, sid):
    row = dict(db.execute("SELECT * FROM stories WHERE id = ?", (sid,)).fetchone())
    db.commit()
    return row


# Editor

def test_pages_open(site, db):
    for s in ("pending", "held", "rejected", "filtered"):
        story(db, s)
    for path in ("/", "/editor/", "/editor/?status=held", "/editor/?section=Courts", "/editor/issue", "/editor/sent", "/editor/fetches", "/editor/login"):
        assert site.get(path).status_code == 200, path


def test_save_twice_makes_one_issue(site, db, mail):
    sid = story(db)
    r = site.post("/editor/issue/finalize", data={"subject": "One"}, follow_redirects=True)
    assert b"saved but not sent yet" in r.data
    r = site.post("/editor/issue/finalize", data={"subject": "One"}, follow_redirects=True)
    assert r.status_code == 200 and db.execute("SELECT COUNT(*) AS n FROM issues").fetchone()["n"] == 1
    db.commit()
    assert get(db, sid)["issue_id"]
    assert site.get("/editor/issue/finalize").status_code == 302


def test_undo_puts_stories_back(site, db, mail):
    sid = story(db)
    site.post("/editor/issue/finalize", data={"subject": "One"})
    assert b"Draft, not sent yet" in site.get("/editor/sent").data
    site.post("/editor/sent/1/undo")
    assert get(db, sid)["issue_id"] is None and mail["calls"][-1][0] == "DELETE"
    assert b"Court rules" in site.get("/editor/issue").data


def test_send_button_sends_once(site, db, mail):
    story(db)
    site.post("/editor/issue/finalize", data={"subject": "One"})
    r = site.post("/editor/sent/1/send", follow_redirects=True)
    assert b"has been sent" in r.data and b"Send to all" not in r.data
    site.post("/editor/sent/1/send")
    assert sum(c[0] == "PATCH" for c in mail["calls"]) == 1
    assert b"already been sent" in site.post("/editor/sent/1/undo").data


def test_send_when_buttondown_is_down(site, db, mail):
    story(db)
    site.post("/editor/issue/finalize", data={"subject": "One"})
    mail["down"] = True
    assert b"nothing was sent" in site.post("/editor/sent/1/send").data
    assert b"isn't answering" in site.get("/editor/sent/1").data or b"isn&#39;t answering" in site.get("/editor/sent/1").data


def test_sent_issue_cannot_be_undone(site, db, mail):
    sid = story(db)
    site.post("/editor/issue/finalize", data={"subject": "One"})
    mail["status"] = "sent"
    assert b"already been sent" in site.post("/editor/sent/1/undo").data
    assert get(db, sid)["issue_id"] and not any(c[0] == "DELETE" for c in mail["calls"])


def test_buttondown_down_then_retry(site, db, mail):
    story(db)
    mail["down"] = True
    r = site.post("/editor/issue/finalize", data={"subject": "One"}, follow_redirects=True)
    assert b"Create the draft again" in r.data
    assert site.get("/editor/sent").status_code == 200
    mail["down"] = False
    assert b"Create the draft again" not in site.post("/editor/sent/1/draft", follow_redirects=True).data
    site.post("/editor/sent/1/draft")
    assert sum(c[0] == "POST" for c in mail["calls"]) == 1


def test_unsent_issue_stays_off_the_site(site, db, mail):
    story(db)
    site.post("/editor/issue/finalize", data={"subject": "One"})
    issue.update_issue(db, 1, sent_at="2026-01-01T00:00:00+00:00")
    assert site.get("/issues/1/").status_code == 404
    mail["status"] = "sent"
    assert site.get("/issues/1/").status_code == 200


def test_post_now(site, db, mail):
    story(db)
    site.post("/editor/issue/finalize", data={"subject": "One"})
    site.post("/editor/sent/1/post")
    assert b"Issue 1" in site.get("/").data


@pytest.mark.parametrize("data", [
    {"status": "approved", "summary": " "}, {"status": "approved", "headline": ""}, {"status": "approved", "section": ""},
])
def test_incomplete_story_not_approved(site, db, data):
    sid = story(db, "pending")
    r = site.post(f"/editor/story/{sid}", data=data, headers=AJAX)
    assert r.status_code == 400 and r.json["error"] and get(db, sid)["status"] == "pending"


def test_merged_story_not_approved(site, db):
    sid = story(db, "merged")
    assert site.post(f"/editor/story/{sid}", data={"status": "approved"}, headers=AJAX).status_code == 400


def test_edit_saves_without_deciding(site, db):
    sid = story(db, "pending")
    assert site.post(f"/editor/story/{sid}", data={"headline": "New", "summary": "S", "section": "Visas"}, headers=AJAX).json["ok"]
    row = get(db, sid)
    assert (row["headline"], row["status"], row["sort_status"]) == ("New", "pending", "edited")


def test_logged_out(site, db, monkeypatch):
    monkeypatch.setenv("EDITOR_PASSWORD", "test-only")
    sid = story(db, "pending")
    r = site.post(f"/editor/story/{sid}", data={"status": "approved"}, headers=AJAX)
    assert r.status_code == 401 and "logged out" in r.json["error"]
    r = site.post("/editor/issue/finalize", data={"subject": "x"}, headers={"Referer": "http://localhost/editor/issue"})
    assert r.location.endswith("next=/editor/issue")


def test_password_guessing_is_cut_off(site, db, monkeypatch):
    monkeypatch.setenv("EDITOR_PASSWORD", "test-only")
    monkeypatch.setattr(web.time, "sleep", lambda s: None)
    for _ in range(10):
        assert b"not right" in site.post("/editor/login", data={"password": "x"}).data
    assert b"Too many" in site.post("/editor/login", data={"password": "test-only"}).data
    db.execute("DELETE FROM login_failures")
    db.commit()
    assert site.post("/editor/login", data={"password": "test-only"}).status_code == 302


def test_only_web_links_are_shown():
    items = [{"outlet": "A", "source": "s", "source_type": "news", "url": "javascript:alert(1)"}]
    assert issue.best_links(items) == []


def test_copies_only_public_issues(site, db, mail, tmp_path):
    story(db)
    site.post("/editor/issue/finalize", data={"subject": "One"})
    issue.save_copies(db, load_config(), tmp_path / "issues")
    assert not (tmp_path / "issues").exists()
    site.post("/editor/sent/1/post")
    issue.save_copies(db, load_config(), tmp_path / "issues")
    assert "Court rules." in (tmp_path / "issues" / "001.md").read_text(encoding="utf-8")


def test_email_text():
    md = issue.to_markdown({"sections": [{"name": "Courts", "stories": [
        {"headline": "Can AI own a song?", "summary": "The M*A*S*H [case] {{ x }}", "links": [{"outlet": "A_B", "url": "https://x.com/a_(b)"}]}]}]})
    assert "**Can AI own a song?**" in md and "M\\*A\\*S\\*H \\[case\\]" in md and "%28b%29" in md and "{{" not in md
    assert issue.headline_end("He said “no.”") == "He said “no.”" and issue.headline_end("Court rules") == "Court rules."


def test_dates_use_local_time():
    assert web.longdate("2026-12-29T04:10:00+00:00") == "December 28, 2026" and web.longdate("2026-12-29") == "December 29, 2026"


# Daily fetch

ITEMS = [{"title": f"Judge {n} rules on the {n} copyright lawsuit", "url": f"https://n.com/{n}", "snippet": "Text " * 40, "published": time.strftime("%Y-%m-%d"),
          "outlet": n, "source": "s", "source_type": "news"} for n in ("Alpha", "Bravo", "Charlie", "Delta")]


class FakeSorter:
    slow = 0
    on_call = None

    def sort_one(self, st, items, note=""):
        if FakeSorter.on_call:
            FakeSorter.on_call()
        time.sleep(FakeSorter.slow)
        return {"relevant": True, "relevance": 3, "section": "Courts", "headline": st["headline"],
                "summary": "The judge issued a long written decision on Tuesday that sends the whole dispute back to a lower court for trial next spring."}


@pytest.fixture
def fetching(db, monkeypatch):
    FakeSorter.slow, FakeSorter.on_call = 0, None
    monkeypatch.setattr(pipeline, "fetch_all", lambda *a: [dict(i) for i in ITEMS])
    monkeypatch.setattr(sort, "make_sorter", lambda *a: FakeSorter())
    monkeypatch.setattr(sort, "add_article_text", lambda d, items: items)
    return db


def last_log(db):
    row = dict(db.execute("SELECT * FROM fetch_runs ORDER BY id DESC LIMIT 1").fetchone())
    db.commit()
    return row


def test_fetch_and_backup(fetching):
    assert pipeline.due()
    fetching.insert("INSERT INTO fetch_runs (log) VALUES ('')")
    fetching.commit()
    pipeline.run(log=lambda m: None)
    rows = fetching.execute("SELECT * FROM fetch_runs ORDER BY id").fetchall()
    fetching.commit()
    assert rows[0]["log"] == pipeline.UNFINISHED and rows[1]["finished_at"]
    assert not pipeline.due()
    assert fetching.execute("SELECT COUNT(*) AS n FROM stories WHERE status = 'pending' AND sort_status = 'sorted'").fetchone()["n"] == 4


def test_failed_fetch_is_due_again(fetching, monkeypatch):
    monkeypatch.setattr(sort, "make_sorter", lambda *a: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        pipeline.run(log=lambda m: None)
    assert pipeline.FAILED in last_log(fetching)["log"] and pipeline.due()


def test_one_time_limit_for_everything(fetching, monkeypatch):
    cfg = load_config()
    cfg["summarizer"]["max_minutes"] = 1 / 60
    monkeypatch.setattr(pipeline, "load_config", lambda: cfg)
    FakeSorter.slow = 0.6
    pipeline.run(log=lambda m: None)
    assert "Out of time" in last_log(fetching)["log"] and not pipeline.due()


def test_source_retry(monkeypatch):
    calls = []

    class R:
        status_code = 200
        def raise_for_status(self): pass

    def flaky(*a, **k):
        calls.append(1)
        if len(calls) < 3:
            raise fetch.requests.ConnectionError("x")
        return R()

    monkeypatch.setattr(fetch.requests, "get", flaky)
    monkeypatch.setattr(fetch.time, "sleep", lambda s: None)
    assert fetch.get("https://x") and len(calls) == 3


@pytest.mark.skipif(not PG, reason="needs Postgres")
def test_survives_dropped_connections(fetching):
    """Cut every connection while each story is being summarized."""
    import psycopg

    def cut():
        with psycopg.connect(PG, autocommit=True) as c:
            c.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE pid <> pg_backend_pid() AND datname = current_database()")

    FakeSorter.on_call = cut
    pipeline.run(log=lambda m: None)
    FakeSorter.on_call = None
    assert pipeline.FAILED not in last_log(fetching)["log"]
    assert fetching.execute("SELECT COUNT(*) AS n FROM stories WHERE sort_status = 'sorted'").fetchone()["n"] == 4


@pytest.mark.skipif(not PG, reason="needs Postgres")
def test_dropped_connection_mid_ingest(fetching, monkeypatch):
    import psycopg

    real, hits = pipeline.clean_url, []

    def cut_once(url):
        hits.append(1)
        if len(hits) == 3:
            with psycopg.connect(PG, autocommit=True) as c:
                c.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE pid <> pg_backend_pid() AND datname = current_database()")
        return real(url)

    monkeypatch.setattr(pipeline, "clean_url", cut_once)
    pipeline.run(log=lambda m: None)
    assert fetching.execute("SELECT COUNT(*) AS n FROM items").fetchone()["n"] == 4

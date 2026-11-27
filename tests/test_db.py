import sqlite3

import pytest

import daily_run
import server

RESUME = """Jane Doe
Software engineer. Python, FastAPI, SQL, Docker, React and Git.
"""

JOB_DESC = (
    "We are hiring a backend engineer. You will build REST APIs with Python and FastAPI "
    "and deploy them with Docker on AWS. Experience with Kubernetes is a plus."
)


@pytest.fixture(autouse=True)
def temp_env(tmp_path, monkeypatch):
    """Points the server at a temp DB, temp resume and temp output folders."""
    resume = tmp_path / "resume.txt"
    resume.write_text(RESUME)
    monkeypatch.setattr(server, "DB", tmp_path / "test.db")
    monkeypatch.setattr(server, "RESUME_PATH", resume)
    monkeypatch.setattr(server, "COVER_LETTER_DIR", tmp_path / "cover_letters")
    monkeypatch.setattr(server, "CANDIDATE_NAME", "Jane Doe")
    monkeypatch.setattr(daily_run, "SHORTLIST_DIR", tmp_path / "shortlists")
    server.init_db()
    return tmp_path


def columns(table):
    with sqlite3.connect(server.DB) as conn:
        return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


# ---------- Migration ----------
def test_init_db_creates_tables():
    with sqlite3.connect(server.DB) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"applications", "saved_jobs", "cover_letters"} <= tables
    assert {"status", "notes", "updated_at"} <= columns("applications")


def test_migration_adds_columns_to_old_table(tmp_path, monkeypatch):
    old_db = tmp_path / "old.db"
    with sqlite3.connect(old_db) as conn:
        conn.execute("CREATE TABLE applications (id INTEGER PRIMARY KEY, company TEXT, role TEXT)")
        conn.execute("INSERT INTO applications (company, role) VALUES ('Acme', 'Dev')")
    monkeypatch.setattr(server, "DB", old_db)

    server.init_db()
    server.init_db()  # running twice must be safe

    assert {"status", "notes", "updated_at"} <= columns("applications")
    assert "#1 | Acme | Dev | applied" in server.list_applications()


# ---------- Applications ----------
def test_add_and_list_applications():
    assert server.list_applications() == "No applications saved yet."
    assert server.add_application("Acme", "Backend Dev") == "Saved: Backend Dev at Acme (applied)"
    assert server.list_applications().startswith("#1 | Acme | Backend Dev | applied")


def test_add_application_rejects_unknown_status():
    assert "Invalid status" in server.add_application("Acme", "Dev", status="ghosted")
    assert server.list_applications() == "No applications saved yet."


def test_update_application_status():
    server.add_application("Acme", "Backend Dev")
    msg = server.update_application_status(1, "Interviewing", notes="Round 1 on Friday")
    assert msg == "Updated: Backend Dev at Acme is now 'interviewing'"

    with sqlite3.connect(server.DB) as conn:
        status, notes, updated_at = conn.execute(
            "SELECT status, notes, updated_at FROM applications WHERE id = 1").fetchone()
    assert (status, notes) == ("interviewing", "Round 1 on Friday")
    assert updated_at is not None


def test_update_keeps_notes_when_not_given():
    server.add_application("Acme", "Backend Dev")
    server.update_application_status(1, "interviewing", notes="Keep me")
    server.update_application_status(1, "offer")
    assert server.list_applications().endswith("| offer | " +
        sqlite3.connect(server.DB).execute("SELECT applied_on FROM applications").fetchone()[0] +
        " | Keep me")


def test_update_rejects_bad_status_and_unknown_id():
    server.add_application("Acme", "Backend Dev")
    assert "Invalid status" in server.update_application_status(1, "hired")
    assert "No application with id 99" in server.update_application_status(99, "offer")


def test_pipeline_summary_counts_every_status():
    server.add_application("A", "Dev")
    server.add_application("B", "Dev")
    server.add_application("C", "Dev", status="interviewing")
    server.update_application_status(2, "rejected")

    summary = server.get_pipeline_summary()
    assert summary["applications"] == {
        "saved": 0, "applied": 1, "interviewing": 1, "offer": 0, "rejected": 1, "withdrawn": 0,
    }
    assert summary["total_applications"] == 3
    assert summary["shortlisted_jobs"] == 0


# ---------- Shortlist ----------
def test_save_job_scores_and_skips_duplicates():
    msg = server.save_job("job-1", "Backend Engineer", "Acme", "Bengaluru", "https://x", JOB_DESC)
    assert msg.startswith("Saved: Backend Engineer at Acme (score:")
    assert "already saved" in server.save_job("job-1", "Backend Engineer", "Acme", description=JOB_DESC)

    job = server.get_saved_job("job-1")
    # job skills: rest, python, fastapi, docker, aws, kubernetes -> resume has 3 of 6
    assert job["score"] == 50


def test_same_job_with_new_job_id_is_a_duplicate():
    # JSearch returns a different job_id for the same posting on each request
    server.save_job("id-from-monday", "Backend Engineer", "Acme", description=JOB_DESC)
    msg = server.save_job("id-from-tuesday", " backend engineer ", "ACME", description=JOB_DESC)
    assert "already saved" in msg
    assert server.get_saved_job("id-from-tuesday") is None


def test_save_job_without_resume_stores_no_score(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "RESUME_PATH", tmp_path / "missing.pdf")
    msg = server.save_job("job-2", "Dev", "Acme", description=JOB_DESC)
    assert "Resume not found" in msg
    assert server.get_saved_job("job-2")["score"] is None


# ---------- Cover letters ----------
def test_draft_cover_letter(temp_env):
    server.save_job("abc==", "Backend Engineer", "Acme Corp", "Pune", "https://x", JOB_DESC)
    out = server.draft_cover_letter("abc==")

    path = temp_env / "cover_letters" / "acme-corp_abc.md"
    assert path.exists()
    assert str(path) in out
    letter = server.create_cover_letter("abc==")["letter"]
    assert len(letter.split()) < 250
    assert "Backend Engineer" in letter and "Acme Corp" in letter
    assert "Docker, FastAPI and Python" in letter
    assert letter.rstrip().endswith("Jane Doe")

    listing = server.list_cover_letters()
    assert listing.count("[abc==]") == 1  # re-drafting replaces, doesn't duplicate


def test_cover_letter_without_name_uses_placeholder(monkeypatch):
    monkeypatch.setattr(server, "CANDIDATE_NAME", "")
    server.save_job("j1", "Dev", "Acme", description=JOB_DESC)
    assert server.create_cover_letter("j1")["letter"].rstrip().endswith("[Your Name]")


def test_rest_and_api_read_naturally():
    assert server.skill_list(["api", "python", "rest"]) == "Python and REST APIs"


def test_draft_cover_letter_unknown_job():
    assert "No saved job with id nope" in server.draft_cover_letter("nope")
    assert server.list_cover_letters() == "No cover letters drafted yet."


# ---------- Errors ----------
def test_search_without_api_key(monkeypatch):
    monkeypatch.setattr(server, "RAPIDAPI_KEY", None)
    assert "RAPIDAPI_KEY is not set" in server.search_jobs("python developer")


def test_match_resume_missing_file(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "RESUME_PATH", tmp_path / "nope.pdf")
    result = server.match_resume(JOB_DESC)
    assert "Resume not found" in result["error"]


# ---------- Daily run (API mocked) ----------
RUN = {"n": 0}


def fake_jobs(*args, **kwargs):
    RUN["n"] += 1
    return [
        {"job_id": "good" if RUN["n"] == 1 else "good-new-id", "job_title": "Python Dev", "employer_name": "Acme",
         "job_apply_link": "https://apply/good",
         "job_description": "Build services in Python and FastAPI with SQL and Docker."},
        {"job_id": "weak", "job_title": "Java Dev", "employer_name": "Beta",
         "job_apply_link": "https://apply/weak",
         "job_description": "Java, Kubernetes, GraphQL and MongoDB."},
    ]


def test_daily_run_shortlists_and_skips_duplicates(monkeypatch, temp_env):
    RUN["n"] = 0
    monkeypatch.setattr(daily_run, "fetch_jobs", fake_jobs)
    monkeypatch.setattr(daily_run, "LOG_DIR", temp_env / "logs")
    monkeypatch.setenv("DAILY_QUERIES", "python developer")
    monkeypatch.setenv("MIN_SCORE", "60")

    assert daily_run.main() == 0
    assert daily_run.main() == 0  # second run: same job, new job_id -> duplicate, no new letter

    shortlist = next((temp_env / "shortlists").glob("shortlist_*.md")).read_text()
    assert "Python Dev" in shortlist and "Java Dev" not in shortlist
    assert "already saved" in shortlist
    assert "cover_letters/acme_good.md" in shortlist
    assert server.get_saved_job("weak") is None
    assert server.get_saved_job("good-new-id") is None
    assert len(list((temp_env / "cover_letters").glob("*.md"))) == 1
    with sqlite3.connect(server.DB) as conn:
        assert conn.execute("SELECT COUNT(*) FROM applications").fetchone()[0] == 0  # never applies


def test_shortlist_escapes_pipes_in_titles(temp_env):
    rows = [{"title": "Dev | Remote", "company": "A|B", "score": 90, "apply_link": "",
             "cover_letter": None, "new": True}]
    cfg = {"queries": ["q"], "location": "India", "min_score": 60}
    text = daily_run.write_shortlist(rows, cfg, "2026-01-01").read_text()
    assert "| 90 | Dev \\| Remote | A\\|B |" in text

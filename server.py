import os
import re
import sqlite3
from pathlib import Path

import httpx
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP
from pypdf import PdfReader

# ---------- Config ----------
BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

DB = BASE_DIR / "jobs.db"
COVER_LETTER_DIR = BASE_DIR / "cover_letters"
RESUME_PATH = Path(os.getenv("RESUME_PATH", BASE_DIR / "resume.pdf"))
RAPIDAPI_KEY = os.getenv("RAPIDAPI_KEY")
CANDIDATE_NAME = os.getenv("CANDIDATE_NAME", "").strip()

STATUSES = ["saved", "applied", "interviewing", "offer", "rejected", "withdrawn"]

SKILLS = [
    "python", "javascript", "typescript", "react", "next.js", "node.js",
    "fastapi", "sql", "mysql", "mongodb", "sqlite", "aws", "docker",
    "rest", "api", "llm", "rag", "mcp", "langchain", "git", "java",
    "redux", "tailwind", "postgresql", "kubernetes", "graphql",
]

# How each skill is written in cover letters
SKILL_NAMES = {
    "python": "Python", "javascript": "JavaScript", "typescript": "TypeScript",
    "react": "React", "next.js": "Next.js", "node.js": "Node.js", "fastapi": "FastAPI",
    "sql": "SQL", "mysql": "MySQL", "mongodb": "MongoDB", "sqlite": "SQLite", "aws": "AWS",
    "docker": "Docker", "rest": "REST", "api": "API", "llm": "LLMs", "rag": "RAG",
    "mcp": "MCP", "langchain": "LangChain", "git": "Git", "java": "Java", "redux": "Redux",
    "tailwind": "Tailwind", "postgresql": "PostgreSQL", "kubernetes": "Kubernetes",
    "graphql": "GraphQL",
}

mcp = FastMCP("job-hunt-copilot")


class JobSearchError(Exception):
    """JSearch could not be reached or returned an error. The message is user-facing."""


class ResumeError(Exception):
    """The resume file is missing or unreadable. The message is user-facing."""


# ---------- Database ----------
def connect():
    return sqlite3.connect(DB)


def add_missing_columns(conn, table: str, columns: dict[str, str]):
    # SQLite has no "ADD COLUMN IF NOT EXISTS", so check the existing columns first
    existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    for name, definition in columns.items():
        if name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")


def init_db():
    with connect() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS applications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                company TEXT NOT NULL,
                role TEXT NOT NULL,
                status TEXT DEFAULT 'applied',
                applied_on TEXT DEFAULT CURRENT_DATE
            )
        """)
        add_missing_columns(conn, "applications", {
            "status": "TEXT DEFAULT 'applied'",
            "applied_on": "TEXT",
            "notes": "TEXT",
            "updated_at": "TEXT",
        })
        conn.execute("""
            CREATE TABLE IF NOT EXISTS saved_jobs (
                job_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                company TEXT NOT NULL,
                city TEXT,
                apply_link TEXT,
                description TEXT,
                score INTEGER,
                status TEXT DEFAULT 'saved',
                saved_on TEXT DEFAULT CURRENT_DATE
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS cover_letters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT NOT NULL UNIQUE,
                company TEXT NOT NULL,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                path TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)


# ---------- Resume helpers ----------
def read_resume() -> str:
    if not RESUME_PATH.exists():
        raise ResumeError(
            f"Resume not found at {RESUME_PATH}. Set RESUME_PATH in .env to your resume (.pdf or .txt)."
        )
    try:
        if RESUME_PATH.suffix.lower() == ".pdf":
            reader = PdfReader(RESUME_PATH)
            text = "\n".join(page.extract_text() or "" for page in reader.pages)
        else:
            text = RESUME_PATH.read_text()
    except Exception as e:
        raise ResumeError(f"Could not read resume at {RESUME_PATH}: {e}") from e
    if not text.strip():
        raise ResumeError(f"Resume at {RESUME_PATH} has no extractable text (is it a scanned PDF?).")
    return text


def extract_skills(text: str) -> set[str]:
    text = text.lower()
    return {
        s for s in SKILLS
        if re.search(r"(?<![a-z])" + re.escape(s) + r"(?![a-z])", text)
    }


def score_job(job_description: str, resume_skills: set[str]) -> dict:
    job_skills = extract_skills(job_description)
    if not job_skills:
        return {"score": 0, "matched": [], "missing": [],
                "note": "No known skills found in the job description."}
    matched = resume_skills & job_skills
    missing = job_skills - resume_skills
    score = round(len(matched) / len(job_skills) * 100)
    return {"score": score, "matched": sorted(matched), "missing": sorted(missing)}


# ---------- Application logic ----------
def check_status(status: str) -> str:
    status = status.strip().lower()
    if status not in STATUSES:
        raise ValueError(f"Invalid status '{status}'. Use one of: {', '.join(STATUSES)}.")
    return status


def set_application_status(application_id: int, status: str, notes: str | None = None) -> str:
    status = check_status(status)
    with connect() as conn:
        row = conn.execute(
            "SELECT company, role FROM applications WHERE id = ?", (application_id,)
        ).fetchone()
        if row is None:
            raise ValueError(f"No application with id {application_id}. Use list_applications to see ids.")
        conn.execute(
            """UPDATE applications
               SET status = ?, notes = COALESCE(?, notes), updated_at = CURRENT_TIMESTAMP
               WHERE id = ?""",
            (status, notes, application_id),
        )
    return f"Updated: {row[1]} at {row[0]} is now '{status}'"


def pipeline_counts() -> dict[str, int]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT LOWER(status), COUNT(*) FROM applications GROUP BY LOWER(status)"
        ).fetchall()
    counts = {s: 0 for s in STATUSES}
    for status, n in rows:
        counts[status or "unknown"] = counts.get(status or "unknown", 0) + n
    return counts


# ---------- Job search logic ----------
def fetch_jobs(query: str, location: str = "India", date_posted: str = "week",
               limit: int = 10) -> list[dict]:
    if not RAPIDAPI_KEY:
        raise JobSearchError(
            "RAPIDAPI_KEY is not set. Add your JSearch key from rapidapi.com to .env."
        )
    try:
        resp = httpx.get(
            "https://jsearch.p.rapidapi.com/search-v2",
            headers={
                "X-RapidAPI-Key": RAPIDAPI_KEY,
                "X-RapidAPI-Host": "jsearch.p.rapidapi.com",
            },
            params={
                "query": f"{query} in {location}",
                "date_posted": date_posted,
                "num_pages": 1,
                "country": "in",
            },
            timeout=30,
        )
    except httpx.TimeoutException:
        raise JobSearchError("JSearch timed out after 30s. Try again in a minute.")
    except httpx.HTTPError as e:
        raise JobSearchError(f"Could not reach JSearch: {e}")

    if resp.status_code in (401, 403):
        raise JobSearchError(
            "JSearch rejected the API key (HTTP %d). Check RAPIDAPI_KEY in .env and that "
            "you are subscribed to JSearch on RapidAPI." % resp.status_code
        )
    if resp.status_code == 429:
        raise JobSearchError("JSearch rate limit or monthly quota reached (HTTP 429). Try again later.")
    if resp.status_code >= 400:
        raise JobSearchError(f"JSearch returned HTTP {resp.status_code}: {resp.text[:200]}")

    try:
        data = resp.json().get("data") or {}
    except ValueError:
        raise JobSearchError("JSearch returned a response that isn't JSON.")
    jobs = data.get("jobs", []) if isinstance(data, dict) else data
    return jobs[:limit]


# ---------- Shortlist logic ----------
def insert_saved_job(job_id: str, title: str, company: str, city: str = "",
                     apply_link: str = "", description: str = "",
                     score: int | None = None) -> bool:
    """Returns True if the job was new, False if it was already saved.
    JSearch gives the same posting a different job_id on each request, so a job with the
    same title and company as a saved one also counts as a duplicate."""
    with connect() as conn:
        same = conn.execute(
            "SELECT 1 FROM saved_jobs WHERE LOWER(TRIM(title)) = ? AND LOWER(TRIM(company)) = ?",
            (title.strip().lower(), company.strip().lower()),
        ).fetchone()
        if same:
            return False
        cur = conn.execute(
            """INSERT OR IGNORE INTO saved_jobs
               (job_id, title, company, city, apply_link, description, score)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (job_id, title, company, city, apply_link, description, score),
        )
    return cur.rowcount > 0


def get_saved_job(job_id: str) -> dict | None:
    with connect() as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM saved_jobs WHERE job_id = ?", (job_id,)).fetchone()
    return dict(row) if row else None


# ---------- Cover letter logic ----------
def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60] or "job"


def skill_list(skills: list[str]) -> str:
    names = [SKILL_NAMES.get(sk, sk) for sk in skills]
    if "rest" in skills and "api" in skills:  # "REST and API" reads badly
        names.remove(SKILL_NAMES["api"])
        names[names.index("REST")] = "REST APIs"
    return ", ".join(names[:-1]) + f" and {names[-1]}" if len(names) > 1 else names[0]


def job_highlight(description: str, skills: list[str], title: str) -> str | None:
    # First short, clean sentence of the posting that mentions a matched skill
    sentences = re.split(r"(?<=[.!?])\s+|\n+", description)
    for s in sentences:
        s = s.strip(" -•*\t")
        words = len(s.split())
        if (8 <= words <= 30 and extract_skills(s) & set(skills)
                and ":" not in s[:25] and title.lower() not in s.lower()):
            return s.rstrip(".")
    return None


def build_cover_letter(job: dict, match: dict, name: str) -> str:
    skills = match["matched"][:6]
    where = f" in {job['city']}" if job.get("city") else ""
    lines = [f"Dear {job['company']} hiring team,", ""]
    lines.append(f"I'm applying for the {job['title']} role{where}.")

    if skills:
        lines.append(
            f"My resume shows hands-on work with {skill_list(skills)}, "
            "all of which your posting asks for."
        )
        highlight = job_highlight(job.get("description") or "", skills, job["title"])
        if highlight:
            lines += ["", f'You mention: "{highlight}." That matches what I work on today.']
    else:
        lines.append("I'd like to bring my engineering experience to your team.")

    lines += [
        "",
        "I'd welcome a short call to walk through relevant projects. My resume is attached.",
        "",
        "Thanks,",
        name,
    ]
    return "\n".join(lines)


def create_cover_letter(job_id: str) -> dict:
    job = get_saved_job(job_id)
    if job is None:
        raise ValueError(f"No saved job with id {job_id}. Save it first with save_job.")
    resume_text = read_resume()
    match = score_job(job.get("description") or "", extract_skills(resume_text))
    letter = build_cover_letter(job, match, CANDIDATE_NAME or "[Your Name]")

    COVER_LETTER_DIR.mkdir(exist_ok=True)
    path = COVER_LETTER_DIR / f"{slugify(job['company'])[:40]}_{slugify(job_id)[:24]}.md"
    notes = (
        f"\n\n---\n_Draft for {job['title']} at {job['company']} · score {job.get('score')} · "
        f"matched: {', '.join(match['matched']) or 'none'} · "
        f"missing: {', '.join(match['missing']) or 'none'}. Edit before sending._\n"
    )
    path.write_text(letter + notes)

    with connect() as conn:
        conn.execute(
            """INSERT INTO cover_letters (job_id, company, title, content, path)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(job_id) DO UPDATE SET
                 content = excluded.content, path = excluded.path,
                 created_at = CURRENT_TIMESTAMP""",
            (job_id, job["company"], job["title"], letter, str(path)),
        )
    return {"path": str(path), "letter": letter, "words": len(letter.split())}


def get_cover_letter_path(job_id: str, title: str = "", company: str = "") -> str | None:
    # Falls back to title + company because JSearch changes job_ids between requests
    with connect() as conn:
        row = conn.execute(
            """SELECT path FROM cover_letters
               WHERE job_id = ? OR (LOWER(TRIM(title)) = ? AND LOWER(TRIM(company)) = ?)
               ORDER BY job_id = ? DESC LIMIT 1""",
            (job_id, title.strip().lower(), company.strip().lower(), job_id),
        ).fetchone()
    return row[0] if row else None


# ---------- Application tools ----------
@mcp.tool()
def add_application(company: str, role: str, status: str = "applied") -> str:
    """Save a job application the user has submitted.
    status: saved, applied, interviewing, offer, rejected, withdrawn."""
    try:
        status = check_status(status)
    except ValueError as e:
        return str(e)
    with connect() as conn:
        conn.execute(
            "INSERT INTO applications (company, role, status, updated_at) "
            "VALUES (?, ?, ?, CURRENT_TIMESTAMP)",
            (company, role, status),
        )
    return f"Saved: {role} at {company} ({status})"


@mcp.tool()
def list_applications() -> str:
    """List all job applications the user has saved, with their id, status and notes."""
    with connect() as conn:
        rows = conn.execute(
            "SELECT id, company, role, status, applied_on, notes FROM applications ORDER BY id"
        ).fetchall()
    if not rows:
        return "No applications saved yet."
    return "\n".join(
        f"#{i} | {c} | {r} | {s} | {d}" + (f" | {n}" if n else "")
        for i, c, r, s, d, n in rows
    )


@mcp.tool()
def update_application_status(application_id: int, status: str, notes: str = "") -> str:
    """Change the status of an application (use the #id from list_applications).
    status: saved, applied, interviewing, offer, rejected, withdrawn.
    notes is optional, e.g. 'Recruiter call on Friday'."""
    try:
        return set_application_status(application_id, status, notes or None)
    except ValueError as e:
        return str(e)


@mcp.tool()
def get_pipeline_summary() -> dict:
    """Count applications per status (saved, applied, interviewing, offer, rejected,
    withdrawn), plus how many jobs are on the shortlist."""
    counts = pipeline_counts()
    with connect() as conn:
        shortlisted = conn.execute("SELECT COUNT(*) FROM saved_jobs").fetchone()[0]
    return {"applications": counts, "total_applications": sum(counts.values()),
            "shortlisted_jobs": shortlisted}


# ---------- Job search tools ----------
@mcp.tool()
def search_jobs(query: str, location: str = "India", date_posted: str = "week") -> str:
    """Search live job openings from LinkedIn, Indeed, Glassdoor and more.
    date_posted: all, today, 3days, week, month."""
    try:
        jobs = fetch_jobs(query, location, date_posted)
    except JobSearchError as e:
        return f"Job search failed: {e}"
    if not jobs:
        return "No jobs found."
    return "\n\n".join(
        f"[{j.get('job_id')}] {j['job_title']} at {j['employer_name']} "
        f"({j.get('job_city') or 'N/A'})\n"
        f"Apply: {j.get('job_apply_link')}\n"
        f"Description: {(j.get('job_description') or '')[:1500]}"
        for j in jobs
    )


# ---------- Resume matching tools ----------
@mcp.tool()
def match_resume(job_description: str) -> dict:
    """Match the user's resume against a job description and return a score.
    The resume is read automatically from a local file on the user's machine,
    so the user never needs to upload or paste it. Only pass the job description.
    Always use this tool when the user asks to match, score or compare their resume."""
    try:
        resume_skills = extract_skills(read_resume())
    except ResumeError as e:
        return {"score": 0, "error": str(e)}
    return score_job(job_description, resume_skills)


# ---------- Shortlist tools ----------
@mcp.tool()
def save_job(job_id: str, title: str, company: str, city: str = "",
             apply_link: str = "", description: str = "") -> str:
    """Save a job from search_jobs results to the shortlist.
    Use the job_id shown in square brackets in the search results.
    Duplicates are skipped automatically. The resume match score is computed and stored."""
    match = match_resume(description) if description else {}
    score = None if "error" in match else match.get("score")
    if not insert_saved_job(job_id, title, company, city, apply_link, description, score):
        return f"Skipped: {title} at {company} is already saved."
    note = f" (no score: {match['error']})" if "error" in match else ""
    return f"Saved: {title} at {company} (score: {score}){note}"


@mcp.tool()
def list_saved_jobs(min_score: int = 0) -> str:
    """List shortlisted jobs, highest match score first. Optionally filter by min_score."""
    with connect() as conn:
        rows = conn.execute(
            """SELECT job_id, title, company, score, status, apply_link
               FROM saved_jobs WHERE IFNULL(score, 0) >= ?
               ORDER BY score DESC""",
            (min_score,),
        ).fetchall()
    if not rows:
        return "No saved jobs yet."
    return "\n".join(
        f"[{jid}] {t} at {c} | score {s} | {st} | {link}"
        for jid, t, c, s, st, link in rows
    )


# ---------- Cover letter tools ----------
@mcp.tool()
def draft_cover_letter(job_id: str) -> str:
    """Draft a short cover letter (under 250 words) for a saved job, using the skills
    that match the user's resume. Saves it to cover_letters/ and returns the text.
    Use the job_id from list_saved_jobs. It is a draft: the user should edit it before sending."""
    try:
        result = create_cover_letter(job_id)
    except (ValueError, ResumeError) as e:
        return str(e)
    return f"Saved to {result['path']} ({result['words']} words):\n\n{result['letter']}"


@mcp.tool()
def list_cover_letters() -> str:
    """List all drafted cover letters with the job and file path."""
    with connect() as conn:
        rows = conn.execute(
            "SELECT job_id, title, company, path, created_at FROM cover_letters ORDER BY created_at DESC"
        ).fetchall()
    if not rows:
        return "No cover letters drafted yet."
    return "\n".join(f"[{jid}] {t} at {c} | {p} | {d}" for jid, t, c, p, d in rows)


if __name__ == "__main__":
    init_db()
    mcp.run()

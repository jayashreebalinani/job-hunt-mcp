import sqlite3
from mcp.server.fastmcp import FastMCP
from pathlib import Path
import os
import httpx
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent / ".env")

mcp = FastMCP("job-hunt-copilot")
DB = Path(__file__).resolve().parent / "jobs.db"

def init_db():
    with sqlite3.connect(DB) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS applications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                company TEXT NOT NULL,
                role TEXT NOT NULL,
                status TEXT DEFAULT 'applied',
                applied_on TEXT DEFAULT CURRENT_DATE
            )
        """)

@mcp.tool()
def add_application(company: str, role: str, status: str = "applied") -> str:
    """Save a job application the user has submitted."""
    with sqlite3.connect(DB) as conn:
        conn.execute(
            "INSERT INTO applications (company, role, status) VALUES (?, ?, ?)",
            (company, role, status),
        )
    return f"Saved: {role} at {company} ({status})"

@mcp.tool()
def list_applications() -> str:
    """List all job applications the user has saved, with their status."""
    with sqlite3.connect(DB) as conn:
        rows = conn.execute(
            "SELECT company, role, status, applied_on FROM applications"
        ).fetchall()
    if not rows:
        return "No applications saved yet."
    return "\n".join(f"{c} | {r} | {s} | {d}" for c, r, s, d in rows)


@mcp.tool()
def search_jobs(query: str, location: str = "India", date_posted: str = "week") -> str:
    """Search live job openings from LinkedIn, Indeed, Glassdoor and more. date_posted: all, today, 3days, week, month."""
    resp = httpx.get(
        "https://jsearch.p.rapidapi.com/search-v2",
        headers={
            "X-RapidAPI-Key": os.getenv("RAPIDAPI_KEY"),
            "X-RapidAPI-Host": "jsearch.p.rapidapi.com",
        },
        params={"query": f"{query} in {location}", "date_posted": date_posted, "num_pages": 1, "country": "in"},
    )
    resp.raise_for_status()
    jobs = resp.json().get("data", {}).get("jobs", [])[:10]
    if not jobs:
        return "No jobs found."
    return "\n\n".join(
        f"{j['job_title']} at {j['employer_name']} ({j.get('job_city') or 'N/A'})\nApply: {j.get('job_apply_link')}"
        for j in jobs
    )

if __name__ == "__main__":
    init_db()
    mcp.run()
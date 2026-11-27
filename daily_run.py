"""Daily job hunt: search, score, shortlist and draft cover letters.

Never applies to anything. It only saves jobs and writes drafts for you to review.
Run manually with:  ./venv/bin/python daily_run.py
"""
import logging
import os
import sys
from datetime import date

from server import (
    BASE_DIR, JobSearchError, ResumeError,
    create_cover_letter, extract_skills, fetch_jobs, get_cover_letter_path,
    init_db, insert_saved_job, read_resume, score_job,
)

LOG_DIR = BASE_DIR / "logs"
SHORTLIST_DIR = BASE_DIR / "shortlists"

log = logging.getLogger("daily_run")


# ---------- Config ----------
def load_config() -> dict:
    queries = [q.strip() for q in os.getenv("DAILY_QUERIES", "").split(",") if q.strip()]
    if not queries:
        raise ValueError("DAILY_QUERIES is not set. Add e.g. DAILY_QUERIES=python developer,react developer to .env.")
    try:
        min_score = int(os.getenv("MIN_SCORE", "60"))
    except ValueError:
        raise ValueError(f"MIN_SCORE must be a number, got '{os.getenv('MIN_SCORE')}'.")
    return {
        "queries": queries,
        "location": os.getenv("DAILY_LOCATION", "India"),
        "date_posted": os.getenv("DAILY_DATE_POSTED", "today"),
        "min_score": min_score,
    }


def setup_logging(today: str):
    LOG_DIR.mkdir(exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[
            logging.FileHandler(LOG_DIR / f"daily_{today}.log"),
            logging.StreamHandler(sys.stdout),
        ],
        force=True,  # importing mcp installs its own handler; replace it
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)


# ---------- Steps ----------
def collect_jobs(cfg: dict) -> tuple[list[dict], int]:
    """Runs every query; returns unique jobs and the number of failed queries."""
    jobs, seen, failed = [], set(), 0
    for query in cfg["queries"]:
        try:
            results = fetch_jobs(query, cfg["location"], cfg["date_posted"])
        except JobSearchError as e:
            log.error("Search failed for '%s': %s", query, e)
            failed += 1
            continue
        log.info("Search '%s' in %s: %d jobs", query, cfg["location"], len(results))
        for j in results:
            if j.get("job_id") and j["job_id"] not in seen:
                seen.add(j["job_id"])
                jobs.append(j)
    return jobs, failed


def shortlist(jobs: list[dict], resume_skills: set[str], min_score: int) -> list[dict]:
    rows = []
    for j in jobs:
        match = score_job(j.get("job_description") or "", resume_skills)
        title, company = j.get("job_title", "?"), j.get("employer_name", "?")
        if match["score"] < min_score:
            log.info("  skip  %3d  %s at %s", match["score"], title, company)
            continue

        is_new = insert_saved_job(
            j["job_id"], title, company, j.get("job_city") or "",
            j.get("job_apply_link") or "", j.get("job_description") or "", match["score"],
        )
        letter_path = None
        if is_new:
            try:
                letter_path = create_cover_letter(j["job_id"])["path"]
            except (ValueError, ResumeError) as e:
                log.error("  cover letter failed for %s: %s", j["job_id"], e)
        else:
            letter_path = get_cover_letter_path(j["job_id"], title, company)

        log.info("  %s  %3d  %s at %s", "NEW " if is_new else "dup ", match["score"], title, company)
        rows.append({
            "title": title, "company": company, "score": match["score"],
            "apply_link": j.get("job_apply_link") or "", "cover_letter": letter_path,
            "new": is_new,
        })
    return sorted(rows, key=lambda r: r["score"], reverse=True)


def cell(text: str) -> str:
    # A "|" inside a job title would split the Markdown table row
    return text.replace("|", "\\|")


def write_shortlist(rows: list[dict], cfg: dict, today: str):
    SHORTLIST_DIR.mkdir(exist_ok=True)
    path = SHORTLIST_DIR / f"shortlist_{today}.md"
    new = sum(r["new"] for r in rows)
    lines = [
        f"# Job shortlist · {today}",
        "",
        f"Queries: {', '.join(cfg['queries'])} · Location: {cfg['location']} · "
        f"Min score: {cfg['min_score']} · {len(rows)} matches ({new} new)",
        "",
        "Nothing has been applied to. Review each job and cover letter before applying.",
        "",
    ]
    if rows:
        lines += ["| Score | Title | Company | Apply | Cover letter | |",
                  "|---:|---|---|---|---|---|"]
        for r in rows:
            apply = f"[Apply]({r['apply_link']})" if r["apply_link"] else "-"
            letter = f"`{os.path.relpath(r['cover_letter'], BASE_DIR)}`" if r["cover_letter"] else "-"
            title, company = cell(r["title"]), cell(r["company"])
            lines.append(f"| {r['score']} | {title} | {company} | {apply} | {letter} | "
                         f"{'new' if r['new'] else 'already saved'} |")
    else:
        lines.append("_No jobs met the minimum score today._")
    path.write_text("\n".join(lines) + "\n")
    return path


def main() -> int:
    today = date.today().isoformat()
    setup_logging(today)
    try:
        cfg = load_config()
    except ValueError as e:
        log.error("%s", e)
        return 1
    log.info("Daily run started: %s", cfg)

    init_db()
    try:
        resume_skills = extract_skills(read_resume())
    except ResumeError as e:
        log.error("%s", e)
        return 1
    log.info("Resume skills: %s", ", ".join(sorted(resume_skills)) or "none found")

    jobs, failed = collect_jobs(cfg)
    if failed == len(cfg["queries"]):
        log.error("All searches failed; no shortlist written.")
        return 1

    rows = shortlist(jobs, resume_skills, cfg["min_score"])
    path = write_shortlist(rows, cfg, today)
    log.info("Done: %d jobs checked, %d matches, %d new. Shortlist: %s",
             len(jobs), len(rows), sum(r["new"] for r in rows), path)
    return 0


if __name__ == "__main__":
    sys.exit(main())

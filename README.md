# Job Hunt Copilot

A local MCP server that turns Claude Desktop into a job-search assistant. Ask Claude in plain English to find live jobs, score them against your resume, shortlist the good ones, draft cover letters and track your applications. A daily script does the searching and shortlisting for you every morning.

Everything runs on your Mac. Your resume never leaves it: matching is done locally with keyword skills, and cover letters come from a template, so no paid LLM API is needed. **Nothing ever applies to a job automatically.** You review and apply yourself.

## Architecture

```
┌──────────────────┐   MCP (stdio)   ┌──────────────────────────┐   HTTPS   ┌─────────────────┐
│  Claude Desktop  │ ◄─────────────► │  server.py (FastMCP)     │ ────────► │ JSearch API     │
│  (you chat here) │                 │  10 tools                │           │ (RapidAPI)      │
└──────────────────┘                 │                          │           │ LinkedIn, Indeed│
                                     │  resume.pdf ──► skills   │           │ Glassdoor, ...  │
┌──────────────────┐   imports       │                          │           └─────────────────┘
│  daily_run.py    │ ──────────────► │  SQLite: jobs.db         │
│  (launchd 10:00) │                 │  cover_letters/*.md      │
└──────────────────┘                 └──────────────────────────┘
```

- **MCP server (`server.py`)**: exposes tools to Claude Desktop over stdio. The logic lives in plain functions (`fetch_jobs`, `score_job`, `insert_saved_job`, `create_cover_letter`, ...) that the tools and `daily_run.py` both call.
- **SQLite (`jobs.db`)**: three tables. `applications` holds jobs you've applied to and their status. `saved_jobs` is your shortlist with match scores. `cover_letters` holds the drafts. The schema is created and migrated automatically at startup.
- **JSearch**: a RapidAPI service that aggregates job boards. Used by `search_jobs` and the daily run.
- **Claude Desktop**: the chat UI. Claude decides which tools to call from what you ask.

## Tools

| Tool | What it does | Try asking Claude |
|---|---|---|
| `search_jobs(query, location, date_posted)` | Live job search (up to 10 results) | "Find Python developer jobs in Bengaluru posted this week" |
| `match_resume(job_description)` | Scores your resume against a job (0–100), with matched and missing skills | "How well does my resume match the second job?" |
| `save_job(job_id, title, company, ...)` | Adds a job to your shortlist and stores its score. Duplicates are skipped | "Save the Acme and Globex jobs to my shortlist" |
| `list_saved_jobs(min_score)` | Shows your shortlist, best match first | "Show my saved jobs that scored at least 70" |
| `draft_cover_letter(job_id)` | Writes a short (<250 words) cover letter from your matched skills and saves it to `cover_letters/` | "Draft a cover letter for the Acme job" |
| `list_cover_letters()` | Lists drafted letters and their file paths | "Which cover letters have I drafted?" |
| `add_application(company, role, status)` | Records an application you submitted | "I applied to Acme for Backend Engineer today" |
| `list_applications()` | Lists applications with their `#id`, status and notes | "Show my applications" |
| `update_application_status(application_id, status, notes)` | Moves an application through the pipeline | "Move #3 to interviewing, note: round 1 on Friday" |
| `get_pipeline_summary()` | Counts per status, plus the shortlist size | "How is my job hunt going?" |

Statuses: `saved`, `applied`, `interviewing`, `offer`, `rejected`, `withdrawn`.

## Setup

Requires macOS and Python 3.10+.

```bash
cd job-hunt-copilot
python3 -m venv venv
./venv/bin/pip install -r requirements.txt

cp .env.example .env
# then edit .env:
#   RAPIDAPI_KEY   - subscribe to JSearch on rapidapi.com (the free tier is enough) and copy your key
#   RESUME_PATH    - absolute path to your resume (.pdf or .txt)
#   CANDIDATE_NAME - your name, used to sign cover letters
```

Check that it works:

```bash
./venv/bin/python -m pytest      # 19 tests, uses a temp DB, no API calls
```

### Connect Claude Desktop

Open Claude Desktop → **Settings → Developer → Edit Config**, and add the server to `claude_desktop_config.json`. Use absolute paths, and point `command` at the venv's Python:

```json
{
  "mcpServers": {
    "job-hunt-copilot": {
      "command": "/ABSOLUTE/PATH/TO/job-hunt-copilot/venv/bin/python",
      "args": ["/ABSOLUTE/PATH/TO/job-hunt-copilot/server.py"]
    }
  }
}
```

Fully quit Claude Desktop (⌘Q) and reopen it. The tools appear under the 🔨 / tools icon in a new chat. **Restart Claude Desktop after every change to `server.py` or `.env`**, because it only loads the server at startup.

## Daily automation

`daily_run.py` runs this pipeline:

1. Search JSearch for each query in `DAILY_QUERIES` (comma-separated) in `DAILY_LOCATION`.
2. Score each job against your resume.
3. Save jobs scoring at least `MIN_SCORE` (default 60). Jobs already on your shortlist are skipped. A job counts as already saved if it has the same title and company, because JSearch gives the same posting a new id on each request.
4. Draft a cover letter for each newly saved job.
5. Write `shortlists/shortlist_<date>.md` with title, company, score, apply link and cover letter path, best match first.

It logs to `logs/daily_<date>.log`. **It never applies to anything.**

Each query uses one JSearch request; the free tier allows about 200 a month. Two queries a day is about 60 a month.

Run it once by hand first:

```bash
./venv/bin/python daily_run.py
```

### Schedule it every day at 10:00 (launchd)

A sample agent is in [`launchd/com.jobhunt.daily.plist`](launchd/com.jobhunt.daily.plist). Edit the paths in it if your project isn't at `/Users/thejeshchowdary/Desktop/FDE/job-hunt-copilot`, then:

```bash
mkdir -p logs
cp launchd/com.jobhunt.daily.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.jobhunt.daily.plist

# run it right now to test, then check the output
launchctl kickstart -k gui/$(id -u)/com.jobhunt.daily
cat logs/launchd.err.log; ls shortlists/
```

If the Mac is asleep at 10:00, the job runs when it wakes. To stop the schedule:

```bash
launchctl bootout gui/$(id -u)/com.jobhunt.daily
rm ~/Library/LaunchAgents/com.jobhunt.daily.plist
```

> **Desktop folder permission:** macOS blocks background jobs from reading `~/Desktop`, `~/Documents` and `~/Downloads` unless they're allowed. If `logs/launchd.err.log` shows `Operation not permitted`, either move the project (and your resume) to a folder like `~/code/`, or give Python Full Disk Access: **System Settings → Privacy & Security → Full Disk Access → +**, then press ⌘⇧G and add the real Python binary, `readlink -f venv/bin/python`.

## Demo script

A sample Claude Desktop conversation covering the whole flow:

> **You:** Find FastAPI developer jobs in India posted this week.
>
> **Claude:** *(calls `search_jobs`)* I found 10 openings. The strongest-looking ones are: React.js Python FastAPI Developer at Nav Through Solutions (Bengaluru), Python Developer Agentic AI & MCP at Innova ESI (Secunderabad), …
>
> **You:** Score the top three against my resume.
>
> **Claude:** *(calls `match_resume` three times)* Nav Through: 100 (matched FastAPI, Python, React, REST). Innova ESI: 75 (missing Docker, LangChain). …
>
> **You:** Save the two best ones.
>
> **Claude:** *(calls `save_job` twice)* Saved both to your shortlist with scores 100 and 75.
>
> **You:** Draft a cover letter for the Innova ESI job.
>
> **Claude:** *(calls `draft_cover_letter`)* Here's the draft, saved to `cover_letters/innova-esi-private-limited_….md` (88 words): *Dear Innova ESI Private Limited hiring team, I'm applying for the Python Developer Agentic AI & MCP role…* Want me to tighten anything before you send it?
>
> **You:** I applied to Innova ESI today.
>
> **Claude:** *(calls `add_application`)* Recorded: Python Developer Agentic AI & MCP at Innova ESI (applied).
>
> **You:** They called me back. Move it to interviewing, with a note that the first round is Monday.
>
> **Claude:** *(calls `list_applications`, then `update_application_status`)* Updated #3: now *interviewing*, note "First round Monday".
>
> **You:** How's my pipeline looking?
>
> **Claude:** *(calls `get_pipeline_summary`)* 3 applications: 2 applied, 1 interviewing. 9 jobs on your shortlist.

## Project layout

```
server.py              MCP server: tools + shared logic
daily_run.py           daily search → score → shortlist → cover letters
tests/test_db.py       pytest suite (temp DB, JSearch mocked)
launchd/               sample launchd agent
.env.example           every setting, documented
jobs.db                your data (git-ignored)
cover_letters/         drafted letters (git-ignored)
shortlists/            daily shortlists (git-ignored)
logs/                  daily logs (git-ignored)
```

## Troubleshooting

- **The tools don't show up in Claude Desktop:** check that the config paths are absolute and that `venv/bin/python server.py` starts without errors, then fully quit and reopen Claude Desktop. Server logs are in `~/Library/Logs/Claude/mcp-server-job-hunt-copilot.log`.
- **"RAPIDAPI_KEY is not set" or "rejected the API key":** check `.env`, and that you're subscribed to JSearch (not only signed up to RapidAPI).
- **"HTTP 429":** you've hit the JSearch rate limit or monthly quota.
- **"Resume not found" or "no extractable text":** check `RESUME_PATH`. Scanned PDFs have no text layer; export a text PDF or use a `.txt` file.

## Future improvements

- **Better matching:** match with embeddings or an LLM instead of a fixed keyword list, weigh required against nice-to-have skills, and use years of experience.
- **LLM-written cover letters:** an optional mode that sends your resume and the job to Claude for a tailored letter, keeping the template as the free fallback.
- **Link shortlist and applications:** apply from a saved job in one step, carrying the job id, link and cover letter into `applications`.
- **Notifications:** a macOS notification or email when the daily run finds jobs above, say, 85.
- **Follow-up reminders:** flag applications stuck in `applied` for more than 14 days.
- **More sources and filters:** salary, remote-only, company blocklist, and other APIs beyond JSearch.
- **Configurable skills:** load `SKILLS` from a file so non-developers can use it.
- **Dashboard:** a small web view of the pipeline and the score distribution.

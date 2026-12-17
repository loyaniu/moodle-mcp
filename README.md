[![MseeP.ai Security Assessment Badge](https://mseep.net/pr/loyaniu-moodle-mcp-badge.png)](https://mseep.ai/app/loyaniu-moodle-mcp)

# Moodle-MCP

> A Model Context Protocol (MCP) server implementation that provides capabilities to interact with Moodle LMS.

This is a fork of [loyaniu/moodle-mcp](https://github.com/loyaniu/moodle-mcp) without the course
catalogue / self-enrolment tools. Instead of downloading course files to disk, it reads them and
returns their contents, so it also works as a remote MCP server.

## Features

The server exposes the following tools.

### Courses & content

| Tool | Description |
| --- | --- |
| `get_my_courses` | Get all courses the current user is enrolled in |
| `get_course_content` | Get a course's sections (with summaries) and activities (with dates, restrictions, files and short descriptions) |
| `get_activity_details` | Full description of any activity, even when it is not shown on the course page; for quizzes also time limit, attempts allowed, grading method, access rules, your attempts and best grade |
| `search_course_materials` | Search across all course materials by query string |
| `get_course_announcements` | Get announcements from course news forums, optionally filtered by course ID |
| `get_recent_activity` | Get recent activity and updates across courses since a given time |

### Course files

| Tool | Description |
| --- | --- |
| `list_course_files` | List a course's files with module IDs, names, types, sizes and dates; `readable` marks the ones `read_course_file` can open |
| `read_course_file` | Return a file's text (PDF, .docx, .pptx with MathType equations, .xlsx/.xlsm, HTML, subtitles, plain text, source code) or the image itself, or PDF pages as images, without saving anything to disk |
| `download_course_file` | *(HTTP server only)* Issue a single-use, 5-minute HTTPS link to a course file's original bytes (up to 25 MiB) for editing, filling in, converting or saving |

### Assignments & deadlines

| Tool | Description |
| --- | --- |
| `get_assignments` | Get assignments for courses, optionally filtered by course IDs |
| `get_assignment_status` | Get submission and grading status for a specific assignment |
| `get_upcoming_deadlines` | Get upcoming assignment deadlines across all courses, sorted by due date |
| `get_overdue_assignments` | Get unsubmitted assignments past their due date, most overdue first |
| `get_actionable_tasks` | Get a prioritized list of tasks needing action, sorted by urgency |
| `analyze_assignment` | Analyze an assignment: status, requirements, materials, progress, deadline |
| `extract_assignment_requirements` | Extract requirements, deliverables, constraints, and evaluation criteria from an assignment |
| `find_relevant_materials` | Find course content relevant to an assignment, ranked by relevance |
| `decompose_task` | Break an assignment into subtasks with effort, dependencies, and critical path |
| `create_implementation_plan` | Build a step-by-step plan with timeline, resources, milestones, and risks |

### Grades & progress

| Tool | Description |
| --- | --- |
| `get_grades` | Get a grade overview for all courses, or detailed grades for one course |
| `get_course_progress` | Get progress and completion for one course or all courses |
| `get_course_health` | Health check for a course: progress, grades, unsubmitted and overdue counts |
| `get_study_load` | Analyze assignment distribution by week to identify heavy weeks |

### Aggregated overviews

| Tool | Description |
| --- | --- |
| `get_upcoming_events` | Get upcoming events from Moodle |
| `semester_dashboard` | Combined overview of courses, upcoming deadlines, and grades |
| `daily_briefing` | Daily summary of overdue count, today's deadlines, recent grades, events, and tasks |
| `weekly_review` | Weekly summary of submitted/graded counts, deadlines, overdue count, and progress |
| `ask_moodle` | Ask a natural language question and have it routed to the right data sources |

## Setup Instructions

### Method 1: Using `uvx` (recommended)

Go to Claude > Settings > Developer > Edit Config > claude_desktop_config.json to include the following

```json
{
  "mcpServers": {
    "moodle-mcp": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/yeyueww/moodle-mcp", "moodle-mcp"],
      "env": {
        "MOODLE_URL": "https://{your-moodle-url}/webservice/rest/server.php",
        "MOODLE_TOKEN": "{your-moodle-token}"
      }
    }
  }
}
```

Restart Claude after changing the config or updating the server, so it picks up the new tools.

### Method 2: From a local clone, using the `mcp` CLI

1. Clone this repository and create your own `.env` file from `.env.example`
2. Run `uv sync` to install the dependencies, including the MCP CLI tools
3. Run `uv run mcp install main.py -f .env` to add the moodle-mcp server to the Claude app

## Authentication

moodle-mcp needs a Moodle web service token for the `Moodle mobile web service`.

### If your site has a token page

1. Navigate to your Moodle token management page `https://{your-moodle-url}/user/managetoken.php`
2. Use the token with `Moodle mobile web service` in the `Service` column
3. Add this token to your `.env` file, or to the `env` block of your Claude config

### If it does not (SSO-only sites): `moodle-mcp-login`

Many SSO/OIDC sites hide the token page, and sending a password to `/login/token.php` can lock
your account there. `moodle-mcp-login` gets the token the way the Moodle app does: it opens
`/admin/tool/mobile/launch.php`, you sign in through the site's normal login, and Moodle answers
with `moodlemobile://token=...`. The token is checked and saved, with mode 600, to
`MOODLE_TOKEN_FILE` (default `~/.config/moodle-mcp/token.json`). The private token that comes
with it, which can open a web session, is not saved.

```sh
# Browser (any login, MFA included): open the printed link, sign in, then paste the
# moodlemobile://token=... link from the browser console (F12 > Console).
moodle-mcp-login --site https://{your-moodle-url}

# Or sign in from the terminal: fills in the SSO login form like a browser would.
# The password is typed at a hidden prompt, used once and never saved.
moodle-mcp-login --site https://{your-moodle-url} --sso
```

`--sso` follows the redirects to the SSO page, submits its login form and the OIDC form that
posts back to Moodle. It only sends the password over https, never re-sends it to another host
on a redirect, and tries once: a wrong password is reported, not retried, so it does not add to
an account lockout. It cannot get past a CAPTCHA or MFA; use the browser method then.

The server re-reads the token file when it changes, so a new login needs no restart. When the
token expires, tools answer that it is invalid or expired and ask for `moodle-mcp-login` again.

### Automatic sign-in (optional)

On a server you control, set `MOODLE_SSO_USERNAME` and `MOODLE_SSO_PASSWORD` and moodle-mcp
signs in by itself, with the same SSO flow as `--sso`, whenever the token is missing or expired.
The new token goes to `MOODLE_TOKEN_FILE`, whose folder must be writable by the server;
`MOODLE_TOKEN` is ignored in this mode. To avoid locking the account:

- Only one sign-in runs at a time; calls that hit the expired token together share it.
- A rejected sign-in (wrong password, a CAPTCHA) is recorded in `login-state.json` next to the
  token file and never retried with the same credentials, not even after a restart. Changing
  the username or password allows a new try.
- Any other failure waits 15 minutes before the next try, and there is at most one sign-in every
  5 minutes.

The password then lives in the server's environment: keep the env file readable by root only.

## Configuration

| Variable | Required | Description |
| --- | --- | --- |
| `MOODLE_URL` | yes | Your Moodle REST endpoint, `https://{your-moodle-url}/webservice/rest/server.php` |
| `MOODLE_TOKEN` | one of these | Your Moodle web service token |
| `MOODLE_TOKEN_FILE` | one of these | The token file `moodle-mcp-login` writes (default `~/.config/moodle-mcp/token.json`). Used when `MOODLE_TOKEN` is not set |
| `MOODLE_SSO_USERNAME` | no | With `MOODLE_SSO_PASSWORD`, turns on automatic sign-in (see above) |
| `MOODLE_SSO_PASSWORD` | no | The SSO password for automatic sign-in |
| `MOODLE_MCP_TIMEZONE` | no | Time zone for dates and for what counts as today and this week, as an IANA name. Default `Asia/Taipei` |
| `MOODLE_MCP_CACHE` | no | In-process caching for read-only Moodle API calls (per-function TTL) and fetched file bytes. Enabled by default; set to `0`, `false` or `off` to disable |
| `MOODLE_MCP_FILE_CACHE_MB` | no | Total memory budget in MiB for the in-process fetched file byte LRU cache (default `64`, 10-minute TTL; `0` disables) |
| `MOODLE_MCP_DEBUG_DIR` | no | Save the raw Moodle API responses there as JSON files, for debugging. Unset by default, so nothing is written to disk |

Requests send the token in the POST body, not the URL, so it stays out of proxy and access logs. Read-only Moodle API responses are cached in memory per token with function-specific TTLs (bounded to 512 entries), and fetched course file bytes are cached in a 64 MiB LRU (10-minute TTL) so paging through a document does not re-download it.

## Reading course files

`read_course_file` fetches a file from Moodle's `/webservice/pluginfile.php` into memory with token
authentication (the Moodle mobile web service allows this) and returns its contents. Nothing is
written to disk.

- PDFs and slides: pick pages with `pages`, 1-based, such as `3`, `2-5` or `1,4,7-`. Other text: start
  from a character with `offset`. `max_chars` defaults to 60,000 (at most 140,000), and the result
  header says how to fetch the rest.
- Text files are decoded as UTF-8, then Big5 (cp950) and GB18030.
- Images are resized to at most 1568 px on the long edge and 1 MiB.
- Limits: 25 MiB per file and 60 seconds to fetch it. Redirects and files on other hosts are refused,
  and tokens are never returned.
- `as_images=true` returns PDF pages as images instead (up to 5 per call, 1568 px JPEG, at most
  400 KiB each and 1.5 MB per call), for scanned PDFs, formulas, diagrams and slide layouts. Even
  in text mode, textless/scanned PDF pages automatically attach rendered images of the first up to
  3 blank pages (unless `offset > 0`), with a note showing how to view the rest via `pages=...`
  and `as_images=true`. Claude connectors accept text and image tool results only: a PDF returned
  as a binary resource is refused, and file transfers need a connector listed in the Connectors
  Directory.
- PowerPoint (`.pptx`) slides extract embedded MathType (MTEF 5) equations as `$...$` LaTeX (falling
  back to shape alt text when unavailable) as well as picture alt text (`[Image] ...`).
- Supported: PDF, `.docx` (including Office Math equations), `.pptx`, `.xlsx`/`.xlsm` spreadsheets,
  HTML web pages, subtitles (`.srt`, `.vtt`, `.sbv`, `.ass`, `.ssa`, `.lrc`), images, and plain text
  or source code. Not supported: legacy `.doc`/`.ppt`/`.xls`, audio, video and archives.

## Downloading course files (HTTP server)

The Streamable HTTP server is installed with the package as the `moodle-mcp-http` command
(also `python -m moodle_mcp.serve_http` or `uvicorn moodle_mcp.serve_http:app`). It needs
`MOODLE_URL` and a token as above, plus `MCP_BEARER_TOKEN` (a random secret of at least 32
characters that Claude sends as `Authorization: Bearer <secret>`), `MCP_PUBLIC_HOST` (the public
hostname) and optionally `MCP_PORT` (default `8000`). It listens on `127.0.0.1` only, behind an
HTTPS reverse proxy:

```sh
pip install git+https://github.com/yeyueww/moodle-mcp
MCP_BEARER_TOKEN=... MCP_PUBLIC_HOST=moodle-mcp.example.com moodle-mcp-http
```

When running the HTTP server, `download_course_file` is registered
in addition to the stdio tools so Claude's code sandbox can fetch a file's original bytes (for
example to edit a `.docx`, fill in a form, or convert a file) without sending the MCP bearer token:

- **How it works:** `download_course_file` resolves the file on Moodle and returns an HTTPS
  `/download/<token>` URL valid for 5 minutes and **single-use** (at most 64 outstanding links at a
  time, 25 MiB file limit). The token is consumed on the first `GET` even if the fetch fails (`HEAD`
  returns the headers without consuming it). Before streaming the bytes, the server re-checks Moodle
  access, user identity, file size and modification time.
- **Allowlist & reverse proxy:** Claude's code sandbox must be allowed to reach your server's
  domain (`MCP_PUBLIC_HOST`) under **Settings > Capabilities** (network egress allowlist) in
  claude.ai, and your reverse proxy must forward `/download/` as well as `/mcp` to `moodle-mcp-http`.
- **Logs & privacy:** Because the URL itself is the credential, treat download links as secrets and
  note that reverse proxy (and HTTP server) access logs will contain the single-use tokens in
  `/download/<token>` paths; restrict access to those logs or redact `/download/`.

## Development

Run the offline test suite (Moodle API calls and file transfers are mocked; no account is needed):

```sh
uv run pytest
```

For available Moodle API functions, please refer to the [official documentation](https://docs.moodle.org/dev/Web_service_API_functions).

# ENVIRONMENT — what a session needs to work on this repo

No secret values appear in this file. Names and sources only.

## The app itself (Brett's laptop, Windows)

- Python 3.9+ (`py run.py`). **Zero third-party packages** — a hard product
  rule. Node is *not* needed for the app; only for Claude Code and the film.
- Runtime data lives in `data/` (gitignored): `data/*.db` for the copilot,
  `data/draftroom.db` for the draft room, `data/backups/` for draft autosaves.
- Everything the app learns (ESPN cookies, league id, pulled rosters,
  matchup history, weekly projections) is in the SQLite `meta`/tables on
  the laptop. Nothing of it is in the repo.

### Environment variables (names only)

| Name | Read by | Value comes from |
|---|---|---|
| `FFDRAFT_DB` | `app/db.py` | Optional. Path to the copilot DB. Default `data/league.db` under the repo. Tests, smoke seeds and `scripts/stress_draftroom.py` set it to a temp file. |
| `DRAFTROOM_DB` | `draftroom/app.py` | Optional. Path to the draft-room DB. Default `data/draftroom.db`. |
| `PORT`, `EXPECT_ROWS`, `CHROME`, `NODE_PATH` | `scripts/ui_smoke/*` only | Dev-only knobs for the browser smoke harness (see its README). |
| `FF_ROOT` | `scripts/stress_draftroom.py` only | Optional override of the repo root for the draft-room stress test; defaults to the checkout the script lives in. |

There are no API keys. ESPN access is cookie-based and the cookies are
entered in the app's Data & Setup panel by Brett, stored in his local DB.

## Network hosts the app and tooling reach

From Brett's laptop (all free, no keys):

| Host | Used for |
|---|---|
| `api.sleeper.app` / `api.sleeper.com` | player pool, season + weekly projections, weekly stats, trending adds, NFL state |
| `lm-api-reads.fantasy.espn.com` | ESPN league sync (rosters, FAAB, injury tags, week, matchup history; private league → needs `espn_s2` + `SWID` cookies) |
| `site.api.espn.com` | ESPN scoreboard (Vegas lines / implied totals), ESPN ADP |
| `draftwizard.fantasypros.com` | FantasyPros AAV / projections (pre-draft) |
| `docs.google.com` | optional Google Sheet draft-log sync (pre-draft era) |
| `github.com` | `git pull` |

From a cloud Claude session: **none of the sports hosts are reachable** —
the sandbox egress policy refuses them (connect_rejected). Do not request
them to be allowed; the architecture assumes they're not. Web *search*
works; direct page fetch of sports sites does not. `npm` registry works
(used for `playwright-core` and the Remotion deps in `hype/`).

## Setup for a cloud session (what was actually needed)

```bash
python3 scripts/selftest.py                      # 250 checks, ~40 s, no network needed
python3 -m py_compile app/*.py && node --check web/js/app.js   # quick gate
# UI smoke (optional): see scripts/ui_smoke/README.md
#   PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm i playwright-core@1.49.1 --prefix /tmp/pw
#   Chromium is pre-installed at /opt/pw-browsers/chromium-1194/chrome-linux/chrome
# Film render (optional, ~13 min on 4 cores):
#   cd hype && npm install && see hype/BRIEF.md -> "Render (sandbox)"
```

No setup script was saved on the old account's environment; nothing to
recreate. A fresh container needs only the repo and Python 3.

## Connectors

- **GitHub** — the only one used. The new account must have the GitHub
  connection with access to `crispjb-ui/Fantasy-football` (read + push).
  Branch to work on: `claude/draft-locations-history-uefb9d`.
- Canva, Google Drive, Gmail, Calendar were attached to the old account but
  **never used for this project**. Not needed.
- No MCP servers specific to this repo.

## Git identity and attribution

Commits in this repo end with a `Co-Authored-By: Claude …` line and a
`Claude-Session:` link, added by the harness. Don't hand-write a session
link from a previous account. Never add Brett's email, username, or any
personal details to a tracked file. Laptop paths in docs use
`~\Documents\Fantasy-football`, never a `C:\Users\<name>` path.

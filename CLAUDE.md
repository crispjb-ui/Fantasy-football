# CLAUDE.md — Auction Copilot

**New session? Read `docs/HANDOFF.md` first** — it carries everything from the
previous account's work: people, decisions, season state, lessons. This file
is the binding rulebook; the handoff is the narrative.

## Standing rules (binding)

1. **No dependencies.** Python stdlib + vanilla JS + SQLite only. Dev-only
   tooling (`scripts/ui_smoke/`, `hype/`) may use npm; the app may not.
2. **Branch:** work on `claude/draft-locations-history-uefb9d`. **Never push
   to `claude/fantasy-football-draft-tool-xknzl5`** (stale, contradictory
   data; Brett never authorized it). No `main` exists. No PRs unless asked.
3. **Never commit** `data/*.db`, cookies, API keys, Brett's email or other
   personal details. ESPN cookies live only in his local DB and are never
   echoed to the UI or chat.
4. **One film render in `hype/renders/`**, under 100 MB; add the new one and
   `git rm` the old in the same commit. Previews for chat: `--scale=0.5
   --crf=30`. Verify renders with `npx remotion still`, not ffmpeg.
5. **Every change:** `python3 scripts/selftest.py` must pass (append new
   checks before `srv.shutdown()`); UI changes also get a browser smoke run
   from `scripts/ui_smoke/`. Commit with an imperative subject and a body
   that says *why*; push the same turn.
6. **The app only advises.** It never writes to ESPN. Keep it that way.
7. **Brett's screenshot beats everything** — the app's data, projections,
   and any web search. Read every number on it before answering.
8. **Web-search summaries blend seasons.** Never report an injury, IR move
   or transaction as current without a second signal (his screenshot, the
   day of week, the opponent on his screen). Sports sites are blocked for
   direct fetch from the sandbox; don't request them.
9. **Injury status:** ESPN's tag gates ESPN's IR slot; Sleeper's is news.
   The app stores both; don't conflate them in advice either.
10. **Keeper math is price-only:** next year's cost = this year's price +
    $15, max 2 keepers, max 1 per position. The 2026 auction prices are NOT
    in the repo; say so rather than estimate. 2021–2025 prices are in
    `app/draft_history.py`.
11. **Lineup advice:** decision first, then reasoning with numbers — usage,
    matchup, weather, game script, recent actuals. Projections tie-break.
    Check the standings before characterizing his position.
12. **Variance rule:** chase ceiling only as a real underdog. At ~50% take
    expected value.
13. **A one-line complaint from Brett about the app is a bug report.** Find
    the cause in code before explaining the behavior away.
14. **Windows/PowerShell** for every command you give him (`py run.py`).
15. Address him as Brett. No email, no laptop paths, in anything you write.

## Where things are (short map)

- `docs/HANDOFF.md` narrative + decisions · `docs/ENVIRONMENT.md` hosts, env
  var names, connectors · `docs/SCHEDULED_TASKS.md` (none for this repo)
- `GUIDE.md` user guide (§5 = weekly in-season routine) · `DRAFT_NIGHT.md`
  draft-night runbook · `STRATEGY_2026.md` what wins this league
- `app/` server, valuation, recommendations, ESPN sync, data sources (see
  Architecture below) · `web/js/app.js` the whole UI
- `scripts/selftest.py` the test suite · `scripts/ui_smoke/` browser checks
- `hype/` the anniversary film (`BRIEF.md`, `src/data.ts` league facts,
  `renders/film-v18.mp4`)
- `draftroom/` the league's shared draft board

---

Fantasy-football auction draft + season-management copilot for one specific
league. Local web app, **zero dependencies**: Python 3.9+ stdlib only, vanilla
JS frontend (no build step), SQLite storage. Do not add pip/npm dependencies —
"clone and `python3 run.py`" is a hard product requirement (draft-night
reliability on any laptop).

## League rules (drive all the math — do not change casually)

- 10 teams, ESPN **standard non-PPR** scoring, $500 auction budgets ($5,000 league-wide)
- 15 roster spots (QB/RB/RB/WR/WR/TE/FLEX/DST/K + 6 bench) + 1 IR slot
- Keepers: max 2 per team, max **1 per position**, cost = last year's price + $15
- $200 season-long FAAB waiver budget
- The room historically **overpays elite players** (modeled as `elite_premium`)

All of this lives in `app/config.py` (`LEAGUE` dict); runtime overrides merge
in via the SQLite `meta` table (`db.get_config()`).

## Commands

```bash
python3 run.py                    # start app on http://127.0.0.1:8175 (auto-opens browser)
python3 run.py --no-open --port N # headless/dev
FFDRAFT_DB=/tmp/x.db python3 ...  # point at a scratch database
python3 scripts/selftest.py       # THE test suite: 267 end-to-end checks, exits non-zero on failure
```

Always run `scripts/selftest.py` after changes; it boots a real server on a
scratch DB and exercises every endpoint in dependency order (sections build on
earlier state — appending new checks at the end is safest). There are no other
test frameworks. `python3 -m py_compile app/*.py && node --check web/js/app.js`
is the quick syntax gate.

## Architecture

```
run.py                 entry point; seeds sample data on first run; starts auto-refresh thread
app/
  config.py            league constants, ESPN scoring weights, volatility priors
  db.py                SQLite schema + helpers; meta key/value store; consensus rebuild
  scoring.py           raw stat projections -> ESPN standard points (games=1 for weekly DST tiers)
  valuation.py         points -> VORP -> auction $ -> tiers -> expected prices -> live draft state
  recommendations.py   draft-room brains (bid advice, buy list, game plan, stash) + lineup optimizer + waivers
  strategy.py          last-year import, temperament calibration, keeper advisor, trade finder/analyzer, blueprints, archive
  analytics.py         win probability, playoff-odds Monte Carlo, preseason snapshot + scorecard
  mock.py              simulated auction (AI nominations + bidding)
  espn.py              ESPN league sync (cookie-based read-only)
  data_sources.py      all external fetchers + CSV/Google Sheet parsers + sample purge
  sample_data.py       bundled ~200-player demo pool (id prefix "smpl:")
  server.py            stdlib HTTP server; ROUTES dict maps (method, path) -> handler
web/
  index.html, css/style.css, js/app.js   single-page UI, hand-rolled (no framework)
scripts/selftest.py    the test suite
data/                  runtime SQLite DB + draft backups (gitignored)
```

### Key patterns

- **fetch/apply split**: every external fetcher is a thin `fetch_x()` (urllib)
  over a pure `apply_x(payload)`. Tests call `apply_*` with fixtures — network
  is unavailable in the dev sandbox (egress policy blocks sports APIs), so
  **never assume you can hit live endpoints from here**. Live-service drift is
  patched by asking the user to run at home and report errors.
- **Valuation pipeline** (`_valued_pool()` in server.py): `db.all_players()` →
  `valuation.compute_values()` (VORP → dollars → blend with market AAV →
  tiers → expected price/edge/target range/floor/ceiling) →
  `valuation.draft_state()` (budgets, max bids, inflation, per-position price
  heat, `expected_live`). Recomputed per request — it's fast (~500 players);
  don't add caching complexity.
- **Consensus projections**: `proj_sources` table holds per-source points;
  `db.rebuild_consensus()` writes the (accuracy-weighted) mean into
  `players.points` and source disagreement into `proj_sigma`. Any new
  projection source must write to `proj_sources` and call `rebuild_consensus()`.
- **Roster source switch**: pre-draft/draft state comes from `picks`
  (auction log, keepers are picks with `is_keeper=1`); in-season, once ESPN
  sync has run, `meta.roster_source == "espn"` flips waivers/lineup/trades to
  the `rosters` table (see `_espn_rosters_active()` in server.py).
- **meta table** is the junk drawer: config overrides, sheet/espn settings,
  trending, vegas, byes, playoff SOS, league schedule, records, briefing,
  snapshots (`preseason_{season}`), source weights, mock/roster flags.
- **Frontend**: one global `S` state object; `setView()` uses a render
  generation token (`stale(gen)`) so slow async renders can't clobber the
  current tab — thread `gen` through any new view. Always `esc()` interpolated
  strings. New views: add to `VIEWS`, `setView()`, write `renderX(gen)`.
- **Player IDs**: Sleeper numeric ids for live data; `smpl:*` (sample) and
  `csv:*` never contain spaces. Cross-source matching goes through
  `data_sources.norm_name()` (+position); ESPN adds `espn_id` mapping and
  D/ST nickname matching.

## Gotchas

- `sample_data` players are purged on a successful Sleeper refresh
  (`_purge_sample_players`) unless referenced by picks; the sample also
  registers as a `proj_sources` voice and must be deleted there too.
- Sheet sync is **source of truth** for non-keeper picks: reconcile adds,
  updates, and *removes* manual picks missing from the sheet.
- K/DST VORP is deliberately damped (`position_value_mult`) — projections
  overstate their edge; real rooms pay $1–3.
- Market AAV blending requires ≥40 priced players, else a tiny sample scales
  to garbage (a single $62 AAV once became a $5,000 value — that's why).
- `scoring.score_dst` takes `games` (17 season / 1 weekly) because ESPN
  points-allowed tiers are per-game.
- Monte Carlo / mock bidding must stay deterministic-ish for tests: seed RNGs
  from state (see `mock._rng`), never `random()` bare in tested paths.
- Auction invariants the server enforces: price ≥ $1, no double-draft,
  max bid = budget − (open slots − 1), keeper rules (2/team, 1/position).
- Draft auto-backup writes JSON to `<db dir>/backups/` every 10th pick and
  must never raise into a live draft.

## Verification workflow used so far

1. `python3 scripts/selftest.py` (all 267 must pass).
2. UI smoke via Playwright: `scripts/ui_smoke/` (README there) — seed a
   scratch DB into ESPN-live state, boot the server, drive the Lineup and
   History views, assert zero page errors, screenshot.
3. Commit to `claude/draft-locations-history-uefb9d` and push. Do not
   create PRs unless asked.

## Branch state (Nov 2026)

- **`claude/draft-locations-history-uefb9d` is the live branch** — the app,
  the hype film (`hype/renders/film-v18.mp4`), the record book, everything.
  There is no `main`; clone with `--branch` or you may land elsewhere.
- `claude/fantasy-football-draft-tool-xknzl5` is stale (merged into the
  live branch in Oct 2026). It still carries a contradictory draft-venue
  entry (Baltimore 2008 as a live draft) and an old film render. Nothing
  should be built on it.
- The repo is ~410 MB packed because every film render (v11–v18, ~90 MB
  each) is in history; `--depth 1` clones are the norm.

## In-season state (what the app does now)

ESPN sync (Data & Setup) is the source of truth once configured: rosters,
FAAB, ESPN's injury tags (they gate the IR slot — Sleeper's news-driven
status does not), the current NFL week, and league matchup history for
the record book. Waivers rank on the week's matchup projections once
fetched (season totals are a tiebreaker only), with a 'This wk' column,
heat-floored FAAB bids, and injured-starter replacements tagged. The Lineup
tab's streaming panel answers "who do I pick up at X for week N" with its
own week control, Vegas implied totals and last-3 actuals. With ESPN live
there is no manual transaction ledger — ESPN is the ledger. The History tab
carries the record book and, under it, the league-median what-if
(`analytics.median_titles`, `/api/median_titles`): each regular-season week
every team also plays the league median, seeds come from the combined record
(points-for breaks ties), and the bracket is replayed on the scores teams really
posted. It checks itself by replaying the real seeds against the plaque and
flags any season where that doesn't reproduce the real champion.

## Product philosophy

The app recommends; it never acts on the user's ESPN account (read-only by
design — write APIs are fragile/ToS-gray). Advice must always say *why* in
plain language (tier scarcity, market edge, rival demand). Draft-room speed
matters more than anything: keyboard-first, no confirmation dialogs on the
hot path, undo instead. The user is an expert player — err toward showing the
number and the reasoning, not hiding complexity.

# HANDOFF — League UNC Auction Copilot

Written 2026-11-30 for a fresh Claude session on a new account with **no
access to the previous conversation**. Everything that session knew and that
matters is here or in the files this document points to. Read this, then
`CLAUDE.md`, then `GUIDE.md` §5 — in that order.

---

## 1. What this repo is

Three things live here, all for one fantasy-football league (**League UNC**,
10 teams, founded 2006, ESPN since 2007, standard non-PPR auction with keepers):

| Part | Where | What it does |
|---|---|---|
| **Auction Copilot** | `run.py`, `app/`, `web/` | Brett's private draft + season tool. Zero dependencies (Python stdlib + vanilla JS + SQLite). Values players, runs the auction with him, then in-season: ESPN-synced rosters, weekly-ranked waivers, lineup/streaming, trade evaluator, keeper advisor, playoff odds, league record book. |
| **League Draft Room** | `draftroom/` | A separate app the whole league uses on draft night (shared board, phones on Wi-Fi, no values shown). Runbook: `DRAFT_NIGHT.md`. |
| **20th-anniversary hype film** | `hype/` | A Remotion film shown at the 2026 draft. Source in `hype/src/`, photos in `hype/public/photos/`, creative brief in `hype/BRIEF.md`, the single committed render in `hype/renders/`. |

Plus reference data: `app/draft_history.py` (every auction 2021–2025),
`app/league_history.py` (standings 2007–2025), `app/trade_ledger.py`,
`app/rosters_2025.py`, `STRATEGY_2026.md` (what wins this league, from data).

The product philosophy, league rules, and architecture are in `CLAUDE.md`.
Don't duplicate them here.

## 2. Branches — and the one never to push to

- **`claude/draft-locations-history-uefb9d` — the live branch.** Everything
  current is here: app, draft room, film v18, record book, this document.
  Work here. **There is no `main`.** Clone with
  `git clone --depth 1 --branch claude/draft-locations-history-uefb9d …` or a
  bare clone may land on the wrong branch.
- **`claude/fantasy-football-draft-tool-xknzl5` — stale, do not push to it.**
  It was the original app branch. Another session put overlapping venue
  edits on it in Aug 2026; those were merged *into* the live branch
  (commit `333d8b4`) and the live branch won every conflict. The stale branch
  still carries a contradictory draft-venue entry (Baltimore 2008 as a live
  draft) and an old film render. Brett never authorized pushing to it, and
  nothing should be built on it. He may delete it on GitHub; that's his call.
- No CI, no GitHub Actions, no deploy. Pushing the live branch triggers
  nothing. The app runs on Brett's laptop from a `git pull`.
- The repo is ~410 MB packed because film renders (~90 MB each, v11 → v18)
  are all in history. `--depth 1` is the normal clone. A render can never
  exceed GitHub's 100 MB file limit; the convention is **one render in
  `hype/renders/` — add the new one, `git rm` the old one, same commit.**

## 3. People, and how Brett works

- **Brett Crisp** — the user. Manager of **Drug Runner. Corp.** (2017 champion).
  Refer to him as Brett. Never put his email or other personal details in a
  file. He runs the app on a **Windows laptop in PowerShell** (`py run.py`);
  the sandbox is Linux, so give him PowerShell commands.
- **James Farmer** — the commissioner, nickname **"Curry"** (hence his 2008
  team "Curry's Sauce"). Six titles. 2026 team name "Face Seis". The 2024
  Vegas draft doubled as his bachelor party (everyone wore Steph Curry
  jerseys). Hosted the 2026 draft at his house in Lothian, MD on Aug 28.
- The other managers, their teams, cities and history: `hype/src/data.ts`
  (`MANAGERS`, `LOCATIONS`, `NAME_HISTORY`, `CHAMPIONS`, `ALL_TIME`) and
  `app/league_history.py`. Kevin Criscitiello ("poop shoot"), Brett Link
  ("Power Fade"), Omar Nagji, Ned Wellman ("The Very Sharp Harpoons"),
  Justin Singer, Brian Byrd ("Angry Byrds"), Brian Lesesne ("Peaches, Inc."),
  Rob Parker ("Grrrrrreat Expectations").

**How he likes to work**

- He sends **phone screenshots** of ESPN (roster, matchup, players list,
  standings) and asks a short question. The screenshot is the ground truth —
  it beats the app's data and beats anything a web search returns. Read
  every number on it before answering.
- He wants **a decision, stated first, with the reasoning and the numbers**
  — "deep analysis, not grazing ESPN rankings." Projections alone don't
  satisfy him; usage, matchup, weather, game script, and recent actuals do.
  Hedging annoys him; a wrong call corrected plainly does not.
- He corrects fast and expects the correction absorbed without ceremony
  ("you're right, Kittle isn't on IR"). Don't grovel; fix it and move on.
- He asks the same operational question more than once ("how do I start the
  copilot from PowerShell") — answer it in full each time, three lines of
  commands, no lecture.
- He is an expert player. Show the number and the why; don't hide complexity.
- Humor register for league stuff (team names, the film) is **crude and
  insider** — "Pee In Your Anus" is a real historical team name. Clever puns
  fell flat; personal razz ("Facechelor Party", "Saquon My Face") landed.
- When the app shows him something wrong, he says so in one line ("the nfl
  week should update automatically", "I shouldn't have to log any
  transactions", "why is it telling me to drop my TE?"). Each of those was a
  real bug or design flaw and each got fixed the same day. Treat his
  one-liners as bug reports.
- He said he's moving Claude accounts; the repo is the only carrier. That's
  why this file exists.

## 4. Where things stand (2026-11-30)

**Done and on the live branch**

- 2026 draft happened Aug 28 at Farmer's. Draft room + copilot were hardened
  and stress-tested for it (`DRAFT_NIGHT.md`, commit `134ecb0`). Film v18
  was the final cut (`fc71e9d`).
- In-season tooling, all built from Brett's complaints in Sep–Nov:
  ESPN sync that persists its settings and survives the sample purge;
  waivers ranked on the week's matchup projections with heat-floored bids;
  the real NFL week everywhere; no manual ledger when ESPN is live; drop
  candidates position-relative and never a sole starter; ESPN's injury tag
  (not Sleeper's) gates the IR slot; every team's FAAB shown; a streaming
  panel on Lineup for any position/week with Vegas totals and last-3
  actuals; a league record book from every ESPN season's matchups.
- Draft venues in the film fully confirmed (see Decisions). Two photos Brett
  supplied in Aug are in `hype/public/photos/` (`2012-4.jpg`, `2024-4.jpg`).
- **League-median what-if** (Dec 10): History tab, under the record book. Titles by
  manager under median scoring, season-by-season champion changes, and each team's
  top-half weeks. Built because Brett asked for median-scoring title counts and for
  his and Omar's top-5 weeks; both need the weekly scores that only his laptop has.
  Never seen with real data: seasons where replaying the real seeds doesn't match
  the plaque get a warning mark, which will show where a year's playoff format
  (team count, seeding rule, divisions) differs from the assumptions.
  **2008 is the known gap.** Brett's 2008 scoreboard screenshots show ESPN recorded
  no score that year for an idle team: the two first-round byes in week 14 (Rob,
  Byrd) and the two round-1 losers in week 15 (Omar, Farmer). Later seasons show
  points on the Bye line. The simulation never invents a score: an unrecorded game
  is followed both ways, the season counts only if every path crowns the same
  team, and otherwise the row lists each possible champion with its condition.
  On Brett's real data 2008 comes out as Link about 71%, Rob about 29% (real champion:
  Singer). Rob wins only if Byrd scores 91 or less in week 14 and Farmer tops 87 in
  week 15. It is not counted in the simulated title tally.
- Selftest: 274 checks, all green. UI smoke harness in `scripts/ui_smoke/`.

**Season state (as of Week 12, Nov 26–29)**

- Drug Runner. Corp. **6-5**, 4th in a four-way tie at 6-5, two games back of
  Singer (8-3). **Highest points-for in the league (1212.4)** — that's the
  tiebreaker and he holds it over Omar, Link, Ned. He was unlucky, not bad.
- Week 12 vs Rob Parker (3-8). **Week 13 at Brett Link** (a direct playoff
  competitor). Week 14 at Peaches. Regular season is 14 weeks. The ESPN
  Playoffs tab shows the format; the app's playoff-odds sim had him at 94%
  in Week 9.
- **FAAB: $153 of $200 left, 6th in waiver priority.** Brett was told to spend
  it — it is worth nothing after the regular season.
- Roster (Week 12): QB Josh Allen · RB James Cook (kept at $94), Ashton
  Jeanty, Breece Hall (back from a quad injury), Jacory Croskey-Merritt (back
  from IR, groin), Tony Pollard, Ray Davis (Cook handcuff) · WR Parker
  Washington, Christian Watson (broken rib, playing), Tetairoa McMillan,
  Jameson Williams · TE George Kittle (only TE) · K Jason Sanders, Tyler
  Bass · D/ST Broncos · IR TreVeyon Henderson. Jordan Love was a one-week
  bye fill-in for Allen and was dropped. Xavier Worthy was dropped.
- Jameson Williams and Henderson were the designated drops for weeks.

**Waiting on — all from Brett, all by hand**

1. **The 2026 auction prices.** Not in the repo and never confirmed loaded in
   his local copilot. Without them the Keepers and Trades tabs can't compute
   2027 keeper costs (= 2026 price + $15, one keeper per position, two per
   team). Source: ESPN → League → Draft Recap, or the draft room's results
   CSV, imported via Data & Setup. This gap has bitten twice (Drake London in
   Sept, Bucky Irving in Nov).
2. A screenshot of the **record book** after he pulls it (History tab →
   Pull ESPN matchup history). Built Nov 2; never seen with his real data.
3. Whether he ever ran the full **Refresh everything → ESPN sync → Fetch
   week N** routine the way GUIDE §5 describes. Every "the app is wrong"
   report so far traced back to a step not run or to a real bug — check
   which before changing code.

**Next, in order**

1. Finish the regular season: Weeks 13 and 14 lineups on request (he'll send
   screenshots), FAAB spend-down, playoff lineups.
2. Get the 2026 auction prices into the copilot (import, or build the ESPN
   draft-recap pull — `mDraftDetail` view carries `bidAmount`; the sync
   already has the cookies; `espn.py` shows the pattern). Then the keeper
   advisor works league-wide for the January keeper decisions.
3. January: GUIDE §6 end-of-season routine; keeper decisions (max 2, one
   per position; Watson and Parker Washington were both cheap 2026 buys and
   are the likely value keepers — verify prices first; Cook at $109 is not).
4. Offseason: scoring-accuracy scorecard, preseason snapshot, 2027 strategy
   refresh from six drafts instead of five.

## 5. How the work actually gets done

**What a cloud session can reach**

- The GitHub repo (clone, commit, push). No CI exists.
- Web search (summaries only). **Sports sites are blocked for direct fetch**
  by the sandbox egress policy — rotowire, cbssports, fantasypros, espn,
  sleeper, nfl.com all refuse. Search result summaries work and are usually
  enough, but see "hard lessons" about them blending seasons.
- A Chromium at `/opt/pw-browsers/chromium` for
  the UI smoke harness and `/opt/pw-browsers/chromium_headless_shell-1194/…`
  for Remotion renders (see `hype/BRIEF.md` → Render).

**What it cannot reach**

- **Brett's laptop, his browser, his ESPN session, his local copilot
  database.** The Claude browser extension does not bridge into a cloud
  session. Anything that needs his live league state goes through him:
  he sends a screenshot, or runs the app and reports.
- ESPN/Sleeper APIs from the sandbox. All `fetch_*` functions are tested
  through their pure `apply_*` halves with fixtures. Live-service drift is
  found by Brett running at home and pasting the error.
- His ESPN cookies. They live in his local SQLite `meta` table, never in the
  repo, never in chat. The Data & Setup panel never echoes them back.

**Steps only Brett does by hand**

- `git pull` + `py run.py` on the laptop; Data & Setup → Refresh everything,
  ESPN Sync now, Fetch week N projections, Vegas lines, Usage.
- All ESPN actions: lineups, claims, IR moves, trades. The app only advises
  (read-only by design — see `CLAUDE.md`).
- Importing the 2026 draft prices.
- Deleting the stale branch on GitHub, if he wants to.

## 6. Things learned the hard way

**Sources and facts**

- **Web-search summaries blend NFL seasons.** A "George Kittle placed on IR"
  result was from 2025; it was reported to Brett as current and he caught it
  ("he's not on the IR"). Before stating any injury/transaction as current:
  cross-check against Brett's screenshot, the day of week, and the opponent
  (SF's Week 2 opponent on his screen was Miami; the article said Saints —
  that settled it). Say which season a source is from when unsure.
- **ESPN's injury tag and Sleeper's differ.** Sleeper marks players Out off
  the news; ESPN keeps Q until the official report. Only ESPN's tag opens
  ESPN's IR slot. The app now stores ESPN's tag per roster entry and gates
  IR eligibility on it, showing "Out per the news but ESPN still lists him
  Q" as pending. (Breece Hall, Week 4.)
- **Check the standings before describing his position.** He was called a
  "1st-place team" in Week 12 when he was 6-5 in a four-way tie. He sent the
  standings. Don't assume.
- **Keeper value is a function of price only** (2026 price + $15, one per
  position). "He's young, he'd be a keeper" is not an argument. The 2026
  prices aren't on file — say so rather than guess.
- **Projections are league-scored but can be stale.** ESPN's projection on a
  back who just ran for 110 can be the highest on the bench and still be a
  sit (Pollard at Jacksonville: fewest rushing yards allowed in the league).
  Matchup, usage, weather and game script decide; projections tie-break.
- **Buffalo in late November:** rain + 15–25 mph wind. Bench the kicker,
  start the running back, keep Allen (his legs are weather-proof).

**App bugs that were really there (all fixed)**

- The ESPN setup panel never restored saved settings, and a re-sync from the
  blank panel sent `league_id=""`, which *overwrote* the saved id. Blank now
  means keep.
- An ESPN sync run before the first Sleeper refresh matched rosters to the
  bundled sample players by name; the refresh purged them and every real
  player looked like a free agent. The purge now remaps rosters first.
- Waivers ranked on preseason season totals; the lineup tab defaulted to
  Week 1; drop candidates compared raw weekly points across positions (a
  7-point TE below a 9-point K) with no rule protecting a sole starter —
  it told him to drop Kittle, his only TE. Hall's direct replacement ranked
  7th at $0–2 the week Hall went down because a stale preseason number
  dragged him down. All addressed Sep 29 (commits `e463fa2`…`221ce94`).
- "Free agents who beat your starters" compared on season-pace estimates
  when weekly data wasn't loaded and claimed a D/ST beat the Jets right
  after the Jets scored 17. Now suppressed until weekly projections exist.
- The streaming panel followed the Lineup tab's week box (scrolled
  off-screen), so "how do I see week 7 QBs" had no visible answer. It has
  its own week now.
- A polaroid caption with no width stretched the film's polaroids sideways
  into a white void (pre-existing since v11). Pinned to the photo width.
- Playwright's bundled ffmpeg can't decode h264; verify renders with
  `npx remotion still` and a box-structure check, not ffmpeg.

**Process**

- The scratchpad is wiped between containers. Anything worth keeping goes
  in the repo (that's why `scripts/ui_smoke/` exists).
- `SendUserFile` caps at 30 MiB; the 1080p film is ~93 MB. Send a preview
  (`--scale=0.5 --crf=30` ≈ 22 MB) and point him at the GitHub blob page
  for the master.
- `pkill -f "port NNNN"` matches its own shell and exits 144 — harmless.
- In the selftest, the sample-purge test deletes unreferenced `smpl:*`
  players; later tests that reuse fixtures must pick players that still
  exist (see the record-book tests for the pattern).
- `/api/players` hides already-drafted players — resolve test ids from the
  DB, not that endpoint.
- The test-suite count in `CLAUDE.md` drifts; it's 274 as of Dec 10, 2026.

## 7. Decisions log (every correction, preference and call)

Chronological. "B:" = Brett said it.

**Hype film / league history (Aug 5)**
1. B: 2011 Las Vegas was the **first live draft**. 2007–2010 were online
   (nobody travelled). The "Baltimore 2008" entry was wrong and is gone.
2. B: 2013 Atlanta; 2014 Washington DC; 2015 Washington DC (confirmed, no
   question mark). 2016 Atlanta — B: "we had two ATL drafts", confirmed with
   "no question needed". Every live-era venue is now confirmed.
3. Correction (mine): Omar, not Lesesne, won 2015 — so the 2016 room was
   Omar's pick ("sent everyone back to Atlanta"). Lesesne's picks were 2013
   (Atlanta) and 2017 (Vegas).
4. B: the 2024 Vegas photo is **Curry's bachelor party**, everyone in Steph
   Curry jerseys. B: "James the commish" — Curry = James Farmer. Farmer won
   2023 and picked his own bachelor party as the 2024 draft.
5. Photo ordering preference: the Sauté draft-room shot leads the 2012 burst
   so the room establishes the venue before the receipt punchline.
6. Render convention: one render in `hype/renders/`, drop the previous.
   v15 → v16 in this conversation; other sessions went to v18 (Aug 26, "the
   leader's toast, Taylor on the ledger"). `hype/BRIEF.md` is the creative
   reference; its "still waiting on" list may be stale.
7. Team-name razz for Farmer: B rejected clever puns twice ("better than
   that"); the ones that fit the league's register were "Facechelor Party",
   "The House Always Faces", "Saquon My Face", "Six Rings, One Face".

**Trades and roster (Sep–Nov)**
8. Decline Link's Stribling-for-Watson offer (Watson had just scored 29.7 on
   Brett's bench; Link was buying the breakout). Watson finished the early
   season as a top-2 WR.
9. Kevin's "WR for RB" shop: right shape for Brett (RB-deep, WR-thin).
   Target Drake London; offer Henderson (+ Pollard if pushed); ask for the
   Steelers D/ST as a throw-in; **don't** take Mike Evans, **don't** give
   Jeanty, **don't** sell Hall hurt. B then asked about keeper value — see 10.
10. B: "did you account for all WRs' future keeper value?" — No, and the
    correction stands as a rule: keeper value = 2026 price + $15 under the
    one-per-position rule; London would be blocked from Brett's WR keeper
    slot by a cheap Watson/Washington regardless. 2026 prices needed.
11. Bucky Irving (Nov 17): 2025 price $125 (Singer); 2026 price not stored;
    Kevin can't keep him at that money either → rental, price accordingly.
12. Breece Hall off IR (Oct 22): don't drop anyone to activate a 37%-to-play
    back; the clean move was **swap Croskey-Merritt (on NFL IR) into the IR
    slot** — B did it ("I was able to move JCM to IR and Hall to bench").
    Decision rule for Hall vs Pollard that week: Hall if active at 11:30 ET
    Sunday, Pollard default.
13. Week 9 (Nov 5): bench Parker Washington (rain in Baltimore, Jags −9
    with a rookie QB opposite) for Jameson Williams (16+ in four straight,
    highest total on the slate). Watson with a broken rib: no designation →
    Watson, Q → Hall at 1:00.
14. Week 12 (Nov 26): Jeanty in for Croskey-Merritt (first week back, 3-man
    backfield); Hall holds FLEX over Williams; Pollard sits at Jacksonville
    (fewest rushing yards allowed; held him to 33 in Week 10); Sanders over
    Bass (Buffalo wind); keep Allen over any streamer (Deshaun Watson 19.9
    was the only candidate; rejected). B: "Jeanty or Pollard today" → Jeanty.
15. B: "$153 FAAB, spend it" was my advice; he hasn't confirmed acting on it.

**App behavior (each one a Brett one-liner that became a change)**
16. "I don't see where the free agents synced" → settings persistence +
    sample-purge remap (Sep 29).
17. "the waiver targets aren't the same ones in ESPN" → weekly ranking.
18. "I shouldn't have to log any transactions" → ledger hidden when ESPN live.
19. "the nfl week should update automatically" → ESPN sync stamps the week.
20. "why is it telling me to drop my TE? he's #2 and the only one I have" →
    position-relative drops + sole-starter protection.
21. "Hall is not on the IR, he's questionable" → ESPN tag gates IR.
22. "$$ spent is also wrong, people have spent waiver dollars" → full
    league FAAB table (the "richest rival $200" was a max, and correct).
23. "could you double check the free agents who beat [Jets D]?" → stale
    comparison suppressed. "I need next week projections, not preseason
    average" / "I don't see a way to view week 7" → streaming panel with its
    own week control, in-panel fetch, bye shortcuts.
24. "What is the single highest and lowest week score all time?" → record
    book (History tab). The answer itself is still unknown; it appears when
    he pulls it.
25. B asked whether the webapp would make the screenshot analysis easier:
    yes for numbers (sync → Waivers/Lineup/Trades), no for news. Both.

**Process preferences**
26. Commit and push each change; no PRs unless asked; never push to the
    stale branch; no email/personal details in files.
27. He asked three times how to start the copilot from PowerShell — the
    answer is in §9 below; give it in full every time.
28. He wanted GitHub "completely up to date" before changing accounts — the
    smoke harness moved into the repo and `CLAUDE.md` was corrected then.

## 8. What does NOT come across, and where it lives instead

| Lost with the old account | Where it lives now |
|---|---|
| This conversation (Aug 5 → Nov 30) | This file; `git log` on the live branch (commit bodies are detailed). |
| Scheduled tasks | None belonged to this repo — see `docs/SCHEDULED_TASKS.md`. |
| Published artifacts / Claude Docs | None were created for this project. |
| Generated preview films (`film-v15-preview.mp4`, `film-v16-preview.mp4`), verification stills | Derivable: `hype/BRIEF.md` → Render, plus `--scale=0.5 --crf=30` for a preview. Master is `hype/renders/film-v18.mp4`. |
| Browser smoke scripts and seed scripts | `scripts/ui_smoke/` (README there). |
| Brett's uploaded photos (Sauté 2012, Vegas 2024) | `hype/public/photos/2012-4.jpg`, `2024-4.jpg`, captioned in `hype/src/data.ts`. |
| Brett's ESPN screenshots | Not stored (they contain his league view). The facts they established are in §4 and §7. |
| Connectors (GitHub via the old account) | The new account needs its own GitHub connection to `crispjb-ui/Fantasy-football` — see `docs/ENVIRONMENT.md`. |
| Brett's local copilot DB, ESPN cookies, draft-night data | On his laptop only, by design. Never in the repo. |

## 9. Commands Brett uses (give these verbatim when asked)

```powershell
cd ~\Documents\Fantasy-football
git pull
py run.py                          # copilot -> http://127.0.0.1:8175
py draftroom\run_draftroom.py      # draft room -> :8300 (draft night only)
```
Fresh machine:
```powershell
git clone --depth 1 --branch claude/draft-locations-history-uefb9d https://github.com/crispjb-ui/Fantasy-football.git ~\Documents\Fantasy-football
```
`py` not found → `python`. In the app, in-season order: Data & Setup →
Refresh everything → ESPN Sync now; Lineup → Fetch week N projections →
Vegas lines → Usage. The streaming panel and Waivers follow the synced week.
ESPN cookies: dev tools → Application → Cookies → `espn_s2` and `SWID`
(with braces); the League ID is in the URL.

## 10. Backlog / ideas not started

- ESPN draft-recap import (`mDraftDetail`, `bidAmount`) so auction prices
  land in the copilot every year without CSVs.
- FLEX-aware "upgrades over" on Waivers (today it compares to the weakest
  at the same position, which understates an RB who would start at FLEX).
- Delete the stale branch on GitHub (Brett's call).
- `GUIDE.md` §1–4 still describe the pre-draft flow; §5 was updated for the
  ESPN-live ledger change. A fuller pass after the season.

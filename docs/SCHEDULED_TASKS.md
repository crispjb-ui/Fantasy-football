# SCHEDULED TASKS — manifest

Audited 2026-11-30 against the old account's full Routines list (13
routines, enabled and completed). **None of them belong to this repository.**
They are all other projects on the same account (a CRM's agent loops, a
farming-game claim reminder, a data-pipeline check, a daily comments
reminder) and must not be recreated here.

So there is nothing to recreate for this repo. This file exists so a new
session doesn't go looking.

## If Brett wants one (never asked for; recorded in case)

The one routine that would fit this project is an in-season reminder.
Create it only if he asks. Steps, for the new account:

1. Brett (by hand): make sure the new account's GitHub connector can reach
   `crispjb-ui/Fantasy-football`, and that a cloud environment exists for
   the repo (Settings → Environments). No extra network hosts are needed —
   the reminder can't reach ESPN/Sleeper from the cloud anyway (see
   `docs/ENVIRONMENT.md`), so it must not promise live data.
2. Claude: create the routine with `create_trigger` (or Settings →
   Routines), fresh session per fire, notifications push on, email off.
3. Suggested definition:
   - **Name:** `League UNC: Tuesday waiver nudge`
   - **Schedule (UTC):** `0 23 * * 2` — Tuesday 6 pm ET (waivers process
     Wednesday night; he reviews Tuesday evening per `GUIDE.md` §5).
   - **Prompt:** "Read docs/HANDOFF.md §4 and §9 in crispjb-ui/Fantasy-football
     (branch claude/draft-locations-history-uefb9d). In under 8 lines, remind
     Brett to run the Tuesday routine from GUIDE.md §5 (git pull → py run.py →
     Data & Setup → Refresh everything → ESPN Sync now → Waivers tab) and to
     spend remaining FAAB before the regular season ends. Do not fetch sports
     sites (blocked). Do not change the repo. End the turn so the message is
     delivered."
   - **Ends:** after the fantasy regular season (Week 14, mid-December);
     delete it then.

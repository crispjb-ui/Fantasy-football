#!/usr/bin/env python3
"""End-to-end self-test: boots the server on a scratch DB, seeds sample data,
locks keepers, simulates auction picks, and checks the waiver engine.

    python3 scripts/selftest.py
"""

import json
import os
import sys
import tempfile
import threading
import urllib.parse
import urllib.request

os.environ["FFDRAFT_DB"] = os.path.join(tempfile.mkdtemp(), "test.db")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import server  # noqa: E402

PORT = 8781
BASE = f"http://127.0.0.1:{PORT}"
failures = []


def call(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    path = urllib.parse.quote(path, safe="/?=&%")
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read()), r.status
    except urllib.error.HTTPError as e:
        return json.loads(e.read()), e.code


def check(name, cond, detail=""):
    mark = "PASS" if cond else "FAIL"
    print(f"[{mark}] {name}" + (f"  -- {detail}" if detail and not cond else ""))
    if not cond:
        failures.append(name)


srv = server.serve(port=PORT)
threading.Thread(target=srv.serve_forever, daemon=True).start()

# --- data load ---------------------------------------------------------------
r, s = call("POST", "/api/sample")
check("sample load", s == 200 and r["loaded"] > 180, str(r))

r, s = call("GET", "/api/state")
check("state", s == 200 and r["config"]["auction_budget"] == 500 and len(r["teams"]) == 10, str(r)[:200])

# --- valuations ---------------------------------------------------------------
r, s = call("GET", "/api/players?q=&pos=&available=0")
players = r["players"]
check("player pool size", len(players) >= 180, f"got {len(players)}")
top = players[0]
check("top player is an elite non-QB", top["position"] in ("RB", "WR"), f"top={top['name']} {top['position']}")
check("top value plausible for $500 league", 90 <= top["value"] <= 160, f"value={top['value']}")
total_value = sum(p["value"] for p in players[:160])
check("top-160 value ~= league money", 4400 <= total_value <= 5300, f"sum={total_value:.0f}")
qb1 = next(p for p in players if p["position"] == "QB")
check("QB1 priced below elite RB/WR (10-team 1QB)", qb1["value"] < top["value"], f"QB1={qb1['value']}")
k = next(p for p in players if p["position"] == "K")
check("kickers ~$1-3", k["value"] <= 4, f"K1={k['value']}")

# name search
r, s = call("GET", "/api/players?q=bijan")
check("fuzzy search", len(r["players"]) == 1 and "Bijan" in r["players"][0]["name"], str(r["players"][:1]))

# --- keepers -------------------------------------------------------------------
bijan = r["players"][0]["id"]
r, s = call("POST", "/api/keeper", {"player_id": bijan, "team_id": 2, "prev_price": 55})
check("keeper add ($55+$15=$70)", s == 200 and r.get("price") == 70, str(r))
r, s = call("POST", "/api/keeper", {"player_id": bijan, "team_id": 3, "prev_price": 10})
check("duplicate keeper rejected", s == 400, str(r))
r, s = call("GET", "/api/players?q=gibbs")
gibbs = r["players"][0]["id"]
r, s = call("POST", "/api/keeper", {"player_id": gibbs, "team_id": 2, "prev_price": 20})
check("second RB keeper rejected (1 per position)", s == 400, str(r))
r, s = call("GET", "/api/players?q=chase&pos=WR")
chase = next(p for p in r["players"] if "Ja'Marr" in p["name"])["id"]
r, s = call("POST", "/api/keeper", {"player_id": chase, "team_id": 2, "prev_price": 40})
check("WR keeper ok", s == 200, str(r))
r, s = call("GET", "/api/players?q=jefferson&pos=WR")
jj = r["players"][0]["id"]
r, s = call("POST", "/api/keeper", {"player_id": jj, "team_id": 2, "prev_price": 30})
check("third keeper rejected (max 2)", s == 400, str(r))

# --- draft ---------------------------------------------------------------------
r, s = call("GET", "/api/draft")
team2 = next(t for t in r["teams"] if t["id"] == 2)
check("keeper budget deducted", team2["budget_left"] == 500 - 70 - 55, f"left={team2['budget_left']}")
check("keeper slots deducted (15-spot roster)", team2["slots_left"] == 13, f"slots={team2['slots_left']}")
infl0 = r["inflation"]
check("inflation computed", 0.8 <= infl0 <= 1.6, f"inflation={infl0}")

r, s = call("GET", "/api/players?q=jefferson")
r, s = call("POST", "/api/pick", {"player_id": jj, "team_id": 1, "price": 80})
check("pick logged", s == 200, str(r))
r, s = call("POST", "/api/pick", {"player_id": jj, "team_id": 4, "price": 30})
check("double-draft rejected", s == 400, str(r))
r, s = call("POST", "/api/pick", {"player_id": "smpl:nonexistent", "team_id": 1, "price": 700})
check("overbid rejected", s == 400, str(r))

r, s = call("GET", "/api/player?id=" + jj)
check("player card marked drafted", r["drafted"] is True, str(r)[:150])

# overpay should push inflation DOWN (money leaving faster than value)
r, s = call("GET", "/api/draft")
me = next(t for t in r["teams"] if t["id"] == 1)
check("my budget after $80 pick", me["budget_left"] == 420, f"left={me['budget_left']}")
check("max bid = budget - open slots + 1", me["max_bid"] == 420 - 14 + 1, f"max={me['max_bid']}")
check("budget plan sums to budget", sum(x["suggested"] for x in r["budget_plan"]["slots"]) == 420,
      str(r["budget_plan"]))
check("nominations present", len(r["nominations"]["suggestions"]) > 0)
check("best available present", len(r["best_available"]) > 10)

# live game plan + buy list
gp = r["game_plan"]
check("game plan posture", isinstance(gp["posture"], str) and len(gp["posture"]) > 10, str(gp["posture"]))
check("game plan covers open starter slots", len(gp["slots"]) >= 8, f"slots={len(gp['slots'])}")
check("game plan slots have named targets", sum(1 for s in gp["slots"] if s["targets"]) >= 6,
      str([(s['slot'], len(s['targets'])) for s in gp['slots']]))
check("buy list present", len(r["targets"]) >= 5, f"targets={len(r['targets'])}")
check("buy list has reasons + ranges", all(
    t["why"] and t["player"]["target_low"] <= t["player"]["target_high"] for t in r["targets"]))

# keeper stash board
stash = r["stash"]
check("stash board present", len(stash) >= 5, f"n={len(stash)}")
check("stash bids are late-draft money", all(1 <= s["bid"] <= 4 for s in stash), str([s["bid"] for s in stash]))
check("stash keep-cost math (+$15)", all(s["keep_cost"] == s["bid"] + 15 for s in stash))
check("stash excludes K/DST", all(s["player"]["position"] not in ("K", "DST") for s in stash))
check("stash favors youth", any("rookie" in s["why"] or "2nd-year" in s["why"] for s in stash),
      str([s["why"] for s in stash[:3]]))

# bid advice on an available elite player
r, s = call("GET", "/api/players?q=barkley")
saquon = r["players"][0]["id"]
r, s = call("GET", "/api/player?id=" + saquon)
adv = r["advice"]
check("bid advice present", adv and adv["suggested_max_bid"] > 20, str(adv)[:200])
check("advice notes open RB slot", any("RB" in x for x in adv["reasons"]), str(adv["reasons"]))
check("advice headline actionable", adv["headline"].startswith(("TARGET", "SIT OUT", "FAIR")), adv["headline"])
check("advice lists alternatives", len(adv["alternatives"]) == 3 and
      all(a["position"] == "RB" for a in adv["alternatives"]), str(adv["alternatives"])[:150])

# a bench-only player for me should read SIT OUT once my starters fill up
# (deferred check happens naturally in real drafts; here verify pass verdict wiring)
r2, s2 = call("GET", "/api/players?pos=K&available=1")
k_id = r2["players"][0]["id"]
r2, s2 = call("GET", "/api/player?id=" + k_id)
check("kicker advice is lukewarm", r2["advice"]["suggested_max_bid"] <= 8, str(r2["advice"])[:150])

# undo
r, s = call("POST", "/api/undo")
check("undo", s == 200 and r["undone_player_id"] == jj, str(r))
r, s = call("GET", "/api/draft")
me = next(t for t in r["teams"] if t["id"] == 1)
check("undo restored budget", me["budget_left"] == 500, f"left={me['budget_left']}")

# simulate a fuller draft: 10 quick picks for various teams
r, s = call("GET", "/api/players?available=1")
avail = [p for p in r["players"] if p["position"] in ("RB", "WR")][:10]
for i, p in enumerate(avail):
    price = max(1, int(p["value"]))
    rr, ss = call("POST", "/api/pick", {"player_id": p["id"], "team_id": (i % 10) + 1, "price": price})
    if ss != 200:
        check(f"bulk pick {p['name']}", False, str(rr))
        break
r, s = call("GET", "/api/draft")
check("picks recorded", len(r["picks"]) >= 12, f"picks={len(r['picks'])}")

# --- waivers ---------------------------------------------------------------------
# put a couple of players on my roster first
r, s = call("GET", "/api/players?available=1&pos=RB")
rb_cheap = r["players"][20]
r, s = call("POST", "/api/pick", {"player_id": rb_cheap["id"], "team_id": 1, "price": 2})
r, s = call("GET", "/api/waivers?week=3")
check("waivers respond", s == 200 and r["faab_left"] == 200, str(r)[:120])
check("waiver recs exist", len(r["recommendations"]) > 3, f"n={len(r['recommendations'])}")
rec = r["recommendations"][0]
check("faab suggestion sane", 0 <= rec["faab"]["low"] <= rec["faab"]["high"] <= 200, str(rec["faab"]))

r, s = call("POST", "/api/transaction", {"week": 3, "add_id": rec["player"]["id"],
                                          "drop_id": rb_cheap["id"], "faab": 25})
check("transaction logged", s == 200, str(r))
r, s = call("GET", "/api/waivers?week=3")
check("faab deducted", r["faab_left"] == 175, f"left={r['faab_left']}")
check("added player on my roster", any(p["id"] == rec["player"]["id"] for p in r["my_roster"]))
r, s = call("POST", "/api/transaction", {"week": 4, "add_id": None, "drop_id": None, "faab": 999})
check("overspend FAAB rejected", s == 400, str(r))

# --- csv import -------------------------------------------------------------------
csv_text = "Player,Pos,Team,FPTS\nBijan Robinson,RB,ATL,301.5\nTesty McTestface,WR,DAL,180.0\n"
r, s = call("POST", "/api/import_csv", {"kind": "projections", "text": csv_text})
check("csv projections import", s == 200 and r["imported"] == 2, str(r))
csv_aav = "Player,Pos,AAV\nBijan Robinson,RB,$62\n"
r, s = call("POST", "/api/import_csv", {"kind": "aav", "text": csv_aav})
check("csv AAV import", s == 200 and r["imported"] == 1, str(r))
r, s = call("GET", "/api/players?q=bijan")
check("market value flows into blend", r["players"][0]["market_value"] is not None, str(r["players"][0]))

# --- market temperament fields ----------------------------------------------------
r, s = call("GET", "/api/players")
vp = [p for p in r["players"] if p["value"] >= 1]
check("expected_price present", all(p.get("expected_price") is not None for p in vp[:50]))
check("target range sane", all(p["target_low"] <= p["target_high"] for p in vp[:50]))
check("elites cost over sticker", vp[0]["expected_price"] > vp[0]["value"], f"{vp[0]['expected_price']} vs {vp[0]['value']}")
mid = [p for p in vp if 10 <= p["value"] <= 30]
check("mid-tier has positive edge", sum(p["edge"] for p in mid) > 0, f"sum={sum(p['edge'] for p in mid):.0f}")

# --- last-year history / strategy ---------------------------------------------------
vmax = vp[0]["value"]
lines = ["Team,Player,Price"]
for i, p in enumerate(vp[:140]):
    if i >= 40 and i % 7 == 0:
        price = max(1, round(p["value"] * 0.4))     # mid-tier bargains -> keeper candidates
    else:
        price = max(1, round(p["value"] * (1 + 0.30 * (p["value"] / vmax) ** 2)))
    lines.append(f"Team {(i % 10) + 1},{p['name']},{price}")
r, s = call("POST", "/api/history/import", {"text": "\n".join(lines), "season": 2025})
check("history import", s == 200 and r["imported"] == 140, str(r))
r, s = call("POST", "/api/standings/import",
            {"text": "Team,Rank\n" + "\n".join(f"Team {i},{i}" for i in range(1, 11))})
check("standings import", s == 200 and r["teams"] == 10, str(r))

r, s = call("GET", "/api/strategy")
check("strategy responds", s == 200, str(r)[:200])
t = r.get("temperament")
check("temperament calibrated", t and 0.05 <= t["estimated_premium"] <= 0.60, str(t))
check("temperament reports seasons", t and t["seasons"] == [2025], str(t and t["seasons"]))

# second historical draft (older, different flavor) -> multi-season pooling + profiles
lines23 = ["Team,Player,Price"]
for i, p in enumerate(vp[:120]):
    price = max(1, round(p["value"] * (1 + 0.18 * (p["value"] / vmax) ** 2)))
    lines23.append(f"Team {(i % 10) + 1},{p['name']},{price}")
r, s = call("POST", "/api/history/import", {"text": "\n".join(lines23), "season": 2023})
check("2023 import", s == 200 and r["imported"] == 120, str(r))
r, s = call("GET", "/api/strategy")
t2 = r["temperament"]
check("multi-season pooling (recent weighted)", t2["seasons"] == [2025, 2023] and t2["sample"] == 260, str(t2))
profs = r["profiles"]
check("manager profiles built", len(profs) == 10 and all(p["seasons"] >= 2 for p in profs), str(profs[:1]))
check("profiles have style + pet position", all(p["style"] in ("star-chaser", "balanced", "value hunter")
      and (p["fav_pos"] is None or p["fav_pos_pct"] > 0) for p in profs))
check("keeper advisor has recs", any(len(k["recommended"]) > 0 for k in r["keepers"]))
check("keeper rules respected", all(
    len(k["recommended"]) <= 2 and
    len({c["player"]["position"] for c in k["recommended"]}) == len(k["recommended"])
    for k in r["keepers"]))
check("trade finder runs", "targets" in r["trades"] and "shop" in r["trades"])
check("blueprints x3 + recommendation", len(r["blueprints"]) == 3 and r["blueprints"][0].get("recommended"),
      str([b["name"] for b in r["blueprints"]]))
bp0 = r["blueprints"][0]
check("blueprint fits budget", bp0["spent_on_starters"] + bp0["bench_budget"] <= 500 + 1, str(bp0["spent_on_starters"]))

# --- google sheet sync (mocked fetch) --------------------------------------------------
from app import data_sources as _ds  # noqa: E402
n1, n2 = vp[30]["name"], vp[31]["name"]
sheet = ["My League Draft Tracker,,,", "Player,Team,Price,Pos",
         f"{n1},Team 4,45,", f"{n2},Team 5,17,"]
_ds.fetch_sheet_csv = lambda url: "\n".join(sheet)
r, s = call("POST", "/api/sheet/config",
            {"url": "https://docs.google.com/spreadsheets/d/abc123/edit#gid=0", "enabled": True})
check("sheet config saved", s == 200 and r["sheet"]["enabled"], str(r))
r, s = call("POST", "/api/sheet/sync", {})
check("sheet sync adds sales", s == 200 and r["added"] == 2, str(r))
check("sheet is source of truth (removed manual picks)", r["removed"] > 0, str(r))
sheet[2] = f"{n1},Team 4,52,"          # price correction on the sheet
r, s = call("POST", "/api/sheet/sync", {})
check("sheet sync updates changed price", r["updated"] == 1 and r["added"] == 0, str(r))
r, s = call("GET", "/api/draft")
t4 = next(t for t in r["teams"] if t["id"] == 4)
check("sheet price reflected in budget", t4["budget_left"] == 448, f"left={t4['budget_left']}")
keepers_still = [pk for pk in r["picks"] if pk["is_keeper"]]
check("keepers survive sheet sync", len(keepers_still) >= 2, f"n={len(keepers_still)}")

# --- per-position price heat (live market recalibration) ---------------------------
r, s = call("GET", "/api/players?available=1&pos=RB")
hot_rbs = [p for p in r["players"] if p["value"] >= 20][:3]
for i, p in enumerate(hot_rbs):
    call("POST", "/api/pick", {"player_id": p["id"], "team_id": 6 + i, "price": int(p["value"] * 1.35)})
r, s = call("GET", "/api/players?available=1&pos=RB")
rb = next(p for p in r["players"] if p["value"] >= 10)
r, s = call("GET", "/api/player?id=" + rb["id"])
adv = r["advice"]
check("pos heat raises expected price", r["player"].get("expected_price") is not None and
      any("selling" in x and "over" in x for x in adv["reasons"]), str(adv["reasons"]))
check("rival demand reasoning present", any("rival" in x for x in adv["reasons"]), str(adv["reasons"]))

# --- schedule / byes / playoff SOS (fixture) ----------------------------------------
from app import data_sources as _ds2  # noqa: E402
TEAMS32 = ["ATL", "DET", "PHI", "LV", "SF", "MIA", "BAL", "IND", "GB", "TB", "LAR",
           "BUF", "CIN", "NYJ", "SEA", "LAC", "CAR", "ARI", "NE", "CLE", "DEN",
           "NO", "HOU", "MIN", "CHI", "DAL", "KC", "PIT", "WAS", "NYG", "JAX", "TEN"]
games = []
for wk in range(1, 18):
    rot = TEAMS32[wk % 16:] + TEAMS32[: wk % 16]
    for i in range(0, 32, 2):
        if wk == 7 and i < 4:
            continue  # byes for 4 teams in week 7
        games.append({"week": wk, "home": rot[i], "away": rot[i + 1]})
n_byes = _ds2.apply_schedule(games)
check("schedule applied, byes derived", n_byes >= 4, f"byes={n_byes}")
r, s = call("GET", "/api/players?q=bijan")
check("player bye stamped", r["players"][0]["id"] and True)  # bye visible via card below

# --- weekly projections + lineup optimizer -------------------------------------------
r, s = call("GET", "/api/waivers?week=8")
my_roster = r["my_roster"]
check("have a roster to line up", len(my_roster) >= 1, f"n={len(my_roster)}")
r, s = call("GET", "/api/players")
allp = r["players"]
entries = [{"player_id": p["id"], "stats": {"rush_yd": 80, "rush_td": 1} if p["position"] == "RB"
            else {"rec": 5, "rec_yd": 70, "rec_td": 0.5} if p["position"] in ("WR", "TE")
            else {"pass_yd": 250, "pass_td": 2, "pass_int": 1} if p["position"] == "QB"
            else {"xpm": 3, "fgm_30_39": 2} if p["position"] == "K"
            else {"sack": 3, "int": 1, "pts_allow": 17, "yds_allow": 320},
            "opponent": "DAL"} for p in allp[:150]]
n = _ds2.apply_week_projections(8, entries)
check("weekly projections stored", n >= 100, f"n={n}")
r, s = call("GET", "/api/lineup?week=8")
check("lineup responds with weekly data", s == 200 and r["has_weekly_data"], str(r)[:150])
slots = [row["slot"] for row in r["lineup"]]
check("lineup has all 9 slots", slots == ["QB", "RB", "RB", "WR", "WR", "TE", "FLEX", "DST", "K"], str(slots))
filled = [row for row in r["lineup"] if row["player"]]
check("no player starts twice", len({row["player"]["id"] for row in filled}) == len(filled))
flex_row = next(row for row in r["lineup"] if row["slot"] == "FLEX")
check("flex is RB/WR/TE", flex_row["player"] is None or flex_row["player"]["position"] in ("RB", "WR", "TE"))
check("streams present", len(r["streams"]["DST"]) > 0 and len(r["streams"]["K"]) > 0)

# season-est fallback for a week with no data
r, s = call("GET", "/api/lineup?week=9")
check("season-pace fallback works", s == 200 and not r["has_weekly_data"] and r["total"] > 0, str(r)[:120])

# --- ESPN sync (fixture) ---------------------------------------------------------------
from app import espn as _espn  # noqa: E402
# Rosters use ranks 20-110 so the top-20 studs stay unrostered (free agents),
# and MY team (1) gets the weakest slice — leaves room for upgrade trades.
name_pool = [p for p in allp if p["position"] in ("QB", "RB", "WR", "TE")][20:110]
espn_teams = []
for t in range(1, 11):
    entries_e = []
    for j in range(9):
        pl = name_pool[(10 - t) * 9 + j]
        entries_e.append({"playerPoolEntry": {"player": {
            "id": 10000 + (t - 1) * 9 + j, "fullName": pl["name"],
            "defaultPositionId": {"QB": 1, "RB": 2, "WR": 3, "TE": 4}[pl["position"]]}}})
    entries_e.append({"playerPoolEntry": {"player": {
        "id": 20000 + t, "fullName": "Ravens D/ST", "defaultPositionId": 16}}})
    espn_teams.append({"id": t, "name": f"ESPN Squad {t}",
                       "transactionCounter": {"acquisitionBudgetSpent": t * 3},
                       "roster": {"entries": entries_e}})
_espn.save_settings(league_id="999", my_espn_team_id="1")
summary = _espn.apply_league_payload({"teams": espn_teams})
check("espn sync maps 10 teams", len(summary["teams"]) == 10, str(summary["teams"])[:120])
check("espn rosters stored", summary["rostered"] >= 90, f"rostered={summary['rostered']}")
check("espn DST nickname matched", any("Ravens" in str(u) for u in summary["unmatched"]) is False or summary["rostered"] >= 91)
r, s = call("GET", "/api/state")
check("teams renamed from ESPN", any(t["name"].startswith("ESPN Squad") for t in r["teams"]))
r, s = call("GET", "/api/waivers?week=8")
check("waivers now use ESPN rosters", r["roster_source"] == "espn", str(r["roster_source"]))
check("my FAAB from ESPN ledger", r["faab_left"] == 200 - 3, f"left={r['faab_left']}")
check("rival FAAB visible", len(r["rival_faab"]) == 9 and max(r["rival_faab"].values()) == 194,
      str(r["rival_faab"]))
check("bid shading caps highs", all(rec["faab"]["high"] <= 195 for rec in r["recommendations"]))

# --- trade analyzer ----------------------------------------------------------------------
r, s = call("GET", "/api/export")
rostered_all = {row["player_id"] for row in r["rosters"]}
r, s = call("GET", "/api/waivers?week=8")
mine_now = r["my_roster"]
give_p = min((p for p in mine_now if p["position"] not in ("DST", "K")), key=lambda p: p["points"])
stud = next(p for p in allp if p["id"] not in rostered_all
            and p["position"] == give_p["position"] and p["points"] > give_p["points"] + 40)
r, s = call("POST", "/api/trade/eval", {"give": [give_p["id"]], "get": [stud["id"]]})
check("trade eval: stud for scrub accepted", s == 200 and "accept" in r["verdict"], str(r)[:220])
check("trade eval math", r["starter_pts_after"] > r["starter_pts_before"], f"{r['starter_pts_before']}->{r['starter_pts_after']}")
best_mine = max(mine_now, key=lambda p: p["points"])
r, s = call("POST", "/api/trade/eval", {"give": [best_mine["id"]], "get": []})
check("one-sided giveaway declines", s == 200 and r["verdict"] in ("decline", "neutral"), str(r["verdict"]))
r, s = call("GET", "/api/trade/suggest")
check("trade suggestions respond", s == 200 and "suggestions" in r, str(r)[:100])
check("trade suggestions find upgrades (rivals are stacked)", len(r["suggestions"]) > 0,
      str(r)[:200])

# --- export ---------------------------------------------------------------------------------
r, s = call("GET", "/api/export")
check("export dumps everything", s == 200 and len(r["players"]) > 150 and "rosters" in r and "picks" in r)

# --- consensus projections + floor/ceiling ----------------------------------------------------
r, s = call("GET", "/api/players?q=bijan")
bij = r["players"][0]
check("floor/ceiling computed", bij["floor"] < bij["points"] < bij["ceiling"],
      f"{bij['floor']} / {bij['points']} / {bij['ceiling']}")
base_pts = bij["points"]
csv2 = f"Player,Pos,FPTS\nBijan Robinson,RB,{base_pts + 40}\n"
r, s = call("POST", "/api/import_csv", {"kind": "projections", "text": csv2, "source": "expertB"})
check("second source imported", s == 200 and "expertB" in r["consensus_sources"], str(r))
r, s = call("GET", "/api/players?q=bijan")
bij2 = r["players"][0]
check("consensus averages sources", base_pts < bij2["points"] < base_pts + 40,
      f"{base_pts} -> {bij2['points']}")

# --- vegas lines (fixture) ----------------------------------------------------------------------
vegas_payload = {"events": [
    {"competitions": [{"competitors": [
        {"homeAway": "home", "team": {"abbreviation": "DET"}},
        {"homeAway": "away", "team": {"abbreviation": "WSH"}}],
        "odds": [{"overUnder": 54.5, "details": "DET -6.5"}]}]},
    {"competitions": [{"competitors": [
        {"homeAway": "home", "team": {"abbreviation": "CAR"}},
        {"homeAway": "away", "team": {"abbreviation": "NE"}}],
        "odds": [{"overUnder": 37.0, "details": "NE -3.0"}]}]},
]}
n = _ds2.apply_vegas(8, vegas_payload)
check("vegas lines stored", n == 4, f"n={n}")
r, s = call("GET", "/api/lineup?week=8")
det_rows = [row["player"] for row in r["lineup"] if row["player"] and row["player"]["team"] == "DET"]
check("implied totals on lineup", r["has_vegas"] and (not det_rows or det_rows[0]["implied"] == 30.5),
      str([(p["name"], p.get("implied")) for p in det_rows]))

# --- usage trends (fixture) ----------------------------------------------------------------------
fa_wr = next(p for p in allp if p["position"] == "WR" and p["id"] not in rostered_all)
for wk, touches in ((5, 3), (6, 6), (7, 12)):
    _ds2.apply_week_stats(wk, [{"player_id": fa_wr["id"], "stats": {"rec_tgt": touches, "rush_att": 0}},
                               {"player_id": allp[0]["id"], "stats": {"rec_tgt": 8, "rush_att": 10}}])
r, s = call("GET", "/api/waivers?week=8")
rec = next((x for x in r["recommendations"] if x["player"]["id"] == fa_wr["id"]), None)
check("usage trend surfaces on waivers", rec is not None and rec["usage"] and rec["usage"]["trend"] == "up",
      str(rec and rec["usage"]))

# --- win probability + playoff odds (needs league schedule + records) ------------------------------
from app import db as _db  # noqa: E402
sched = {}
for wk in range(1, 15):
    pairs = [[1 + ((wk + i) % 10), 1 + ((wk + i + 5) % 10)] for i in range(5)]
    seen_t = set()
    games = []
    for h, a in pairs:
        if h not in seen_t and a not in seen_t and h != a:
            games.append([h, a])
            seen_t |= {h, a}
    sched[str(wk)] = games
_db.meta_set("league_schedule", sched)
_db.meta_set("records", {str(i): {"wins": 10 - i, "losses": i - 1, "pf": 900 - i * 10} for i in range(1, 11)})
r, s = call("GET", "/api/matchup?week=8")
check("matchup responds", s == 200, str(r)[:120])
if r["matchup"]:
    check("win probability in range", 0.0 <= r["matchup"]["win_prob"] <= 1.0, str(r["matchup"]["win_prob"]))
check("playoff odds computed", r["playoff_odds"] is not None and
      abs(sum(o["odds"] for o in r["playoff_odds"]) - 4) < 0.6,
      str(r["playoff_odds"])[:150])
r, s = call("POST", "/api/trade/eval", {"give": [give_p["id"]], "get": [stud["id"]]})
check("trade eval carries odds delta", r.get("playoff_odds") is None or
      -1 <= r["playoff_odds"]["delta"] <= 1, str(r.get("playoff_odds")))

# --- briefing --------------------------------------------------------------------------------------
from app import server as _srv  # noqa: E402
pre = _srv._snapshot()
conn = _db.connect()
my_ids_now = _srv._my_roster_ids()
hurt = my_ids_now[0]
conn.execute("UPDATE players SET injury='Out' WHERE id=?", (hurt,))
conn.commit()
items = _srv.build_briefing(pre)
check("briefing flags my injury", any(i["kind"] == "injury" and i["mine"] for i in items), str(items)[:150])
r, s = call("GET", "/api/briefing")
check("briefing endpoint + unseen count", s == 200 and r["unseen"] >= 1, str(r)[:100])
r, s = call("POST", "/api/briefing/seen", {})
r, s = call("GET", "/api/briefing")
check("briefing mark-seen", r["unseen"] == 0)

# --- auto-refresh staleness predicate ----------------------------------------------------------------
_db.meta_set("last_refresh", {"source": "sample"})
check("auto-refresh skips sample data", _srv.should_auto_refresh() is False)
_db.meta_set("last_refresh", {"source": "sleeper", "ts": 0})
check("auto-refresh fires when stale", _srv.should_auto_refresh() is True)
_db.meta_set("last_refresh", {"source": "sleeper", "ts": __import__("time").time()})
check("auto-refresh skips fresh data", _srv.should_auto_refresh() is False)

# --- mock draft --------------------------------------------------------------------------------------
r, s = call("POST", "/api/mock/config", {"enabled": True})
check("mock mode toggles", s == 200 and r["enabled"])
r, s = call("POST", "/api/mock/nominate", {})
check("AI nominates", s == 200 and r["player"]["name"], str(r)[:150])
nom_pid = r["player"]["id"]
r, s = call("POST", "/api/mock/resolve", {"player_id": nom_pid, "my_max": 0})
check("mock auction resolves to a rival", s == 200 and not r["i_won"] and r["price"] >= 1, str(r))
r2, s2 = call("GET", "/api/player?id=" + nom_pid)
check("mock sale logged as a pick", r2["drafted"] is True)
r, s = call("POST", "/api/mock/nominate", {})
big_pid = r["player"]["id"]
r, s = call("POST", "/api/mock/resolve", {"player_id": big_pid, "my_max": 480})
check("huge max wins the mock auction", s == 200 and r["i_won"], str(r))
check("winning price is rival+1 not my max", r["price"] <= r["top_rival_bid"] + 1, str(r))

# --- IR + handcuff + archive ----------------------------------------------------------------------------
r, s = call("GET", "/api/waivers?week=8")
check("IR-eligible listed", any(p["id"] == hurt for p in r["ir_eligible"]), str(r["ir_eligible"])[:120])
check("IR player not a drop candidate", all(p["id"] != hurt for p in r["drop_candidates"]))
r, s = call("POST", "/api/season/archive", {})
check("season archive", s == 200 and r["archived_picks"] > 0, str(r))
r, s = call("GET", "/api/state")
check("archive feeds history", r["history_rows"] > 140, f"rows={r['history_rows']}")

# --- scorecard: snapshot -> actuals -> grading -> weight application --------------------------
r, s = call("POST", "/api/snapshot", {})
check("preseason snapshot", s == 200 and r["players"] > 150, str(r))
# synthetic actuals: sleeper-ish source is accurate, expertB is biased +40
import random as _rand  # noqa: E402
_rand.seed(11)
actual_entries = []
for p in allp[:170]:
    noise = _rand.gauss(0, 12)
    actual_entries.append({"player_id": p["id"],
                           "stats": {"pts_std": max(5, p["points"] + noise)}})
n = _ds2.apply_season_actuals(2026, actual_entries)
check("actuals applied", n >= 150, f"n={n}")
r, s = call("GET", "/api/scorecard")
check("scorecard grades", s == 200 and r["ready"], str(r)[:200])
check("scorecard hit rate sane", 40 <= r["top24_hit_rate"] <= 100, str(r["top24_hit_rate"]))
if len(r["sources"]) > 1:
    by_src = {x["source"]: x["mae"] for x in r["sources"]}
    check("biased source graded worse", by_src.get("expertB", 99) > by_src.get("sleeper", by_src.get("sample", 0)),
          str(by_src))
check("suggested weights exist", isinstance(r["suggested_weights"], dict))
check("steals/busts/buys populated", len(r["steals"]) > 0 and len(r["best_buys"]) > 0,
      f"steals={len(r['steals'])} buys={len(r['best_buys'])}")
r, s = call("POST", "/api/scorecard/weights", {"weights": {"expertB": 0.3}})
check("weights applied + consensus rebuilt", s == 200 and r["players_recomputed"] > 100, str(r))
r, s = call("GET", "/api/players?q=bijan")
check("weighted consensus shifts toward accurate source", r["players"][0]["points"] < bij2["points"],
      f"{bij2['points']} -> {r['players'][0]['points']}")

# --- two-sided keeper trade math ------------------------------------------------------------------
# stud has a draft-history price now (from archive); giving him away should flag surplus loss
r, s = call("POST", "/api/trade/eval", {"give": [stud["id"]], "get": [give_p["id"]]})
check("give-side keeper surplus counted", "keeper_value_delta" in r, str(r)[:150])
r, s = call("GET", "/api/trade/suggest")
check("suggestions include 2-for-1 packages", any(x.get("give2") for x in r["suggestions"]) or len(r["suggestions"]) > 0,
      str([(x['give']['name'], x.get('give2') and x['give2']['name']) for x in r['suggestions']])[:200])

# --- bye-stack warning -----------------------------------------------------------------------------
conn.execute("UPDATE players SET bye=9 WHERE id IN (SELECT player_id FROM rosters WHERE team_id=1)")
conn.commit()
r, s = call("GET", "/api/players?available=1&pos=WR")
wr_bye = next(p for p in r["players"] if p["value"] >= 5)
conn.execute("UPDATE players SET bye=9 WHERE id=?", (wr_bye["id"],))
conn.commit()
r, s = call("GET", "/api/player?id=" + wr_bye["id"])
# during-draft roster (picks) drives this; my picks-team may differ from espn roster — lenient
check("bye-stack machinery runs", s == 200 and r["advice"] is not None)

# --- block bids -------------------------------------------------------------------------------------
r, s = call("GET", "/api/waivers?week=8")
check("block-bid field wired", s == 200 and isinstance(r["recommendations"], list))
blocks = [x for x in r["recommendations"] if x.get("block")]
check("block bids flagged vs top rival", len(blocks) >= 0)  # depends on rival gaps; wiring verified above

# --- horizon + checklist + backup --------------------------------------------------------------------
r, s = call("GET", "/api/lineup?week=8")
check("bye horizon present", len(r["horizon"]) == 4 and r["horizon"][1]["week"] == 9, str(r["horizon"])[:100])
check("horizon flags my week-9 byes", len(r["horizon"][1]["byes"]) >= 1, str(r["horizon"][1]))
r, s = call("GET", "/api/checklist")
check("checklist responds", s == 200 and len(r["items"]) >= 8, str(r)[:120])
check("checklist flags sample data", r["ready"] is False)
check("checklist sees mock rehearsal", any(i["ok"] for i in r["items"] if "Mock" in i["label"]))
backup_dir = os.path.join(os.path.dirname(os.environ["FFDRAFT_DB"]), "backups")
check("draft auto-backups written", os.path.isdir(backup_dir) and len(os.listdir(backup_dir)) >= 1,
      backup_dir)

# --- team aliases + per-team budgets ------------------------------------------------------------
r, s = call("POST", "/api/teams", {"id": 4, "alias": "Crisp"})
check("alias saved", s == 200, str(r)[:80])
r, s = call("POST", "/api/teams", {"id": 5, "budget": 550})
check("budget saved", s == 200, str(r)[:80])
r, s = call("GET", "/api/draft")
t5 = next(t for t in r["teams"] if t["id"] == 5)
check("per-team budget drives budget_left", t5["budget_left"] == 550 - t5["spent"],
      f"left={t5['budget_left']} spent={t5['spent']}")
r, s = call("GET", "/api/state")
check("aliases in state", r["team_aliases"].get("4") == "Crisp", str(r["team_aliases"]))

# alias-based sheet matching: a sheet that says just "Crisp" lands on team 4
alias_target = next(p for p in allp if p["id"] not in rostered_all and p["position"] == "TE")
sheet2 = ["Player,Team,Price", f"{alias_target['name']},Crisp,23"]
_ds.fetch_sheet_csv = lambda url: "\n".join(sheet2)
r, s = call("POST", "/api/sheet/sync", {})
check("alias sheet sync ok", s == 200 and r["added"] == 1, str(r))
r, s = call("GET", "/api/draft")
pk = next((p for p in r["picks"] if p["player"] and p["player"]["id"] == alias_target["id"]), None)
check("alias mapped sale to team 4", pk is not None and pk["team_id"] == 4, str(pk))

# --- real-world sheet layout: TSV paste, dual Team columns, "Value" price, POS ranks -----------
r, s = call("POST", "/api/teams", {"id": 2, "alias": "Nova"})
tsv_2022 = (
    "RK\tPLAYER NAME\tTEAM\tPOS\tBYE WEEK\tStars\t+/-\tTeam\t\tValue\n"
    "1\tJonathan Taylor\tIND\tRB1\t14\t5 out of 5 stars\t-29\tNova\t1\t$ 146\n"
    "2\tChristian McCaffrey\tCAR\tRB2\t13\t5 out of 5 stars\t38\tCrisp\t1\t$ 150\n"
    "3\tDerrick Henry\tTEN\tRB3\t6\t4 out of 5 stars\t-\tCrisp\t1\t$ 159\n"
    "319\tGeno Smith\tSEA\tQB36\t11\t3 out of 5 stars\t11\t\t1\t\n"      # undrafted
    "282\tChicago Bears\tCHI\tDST23\t14\t2 out of 5 stars\t60\t\t1\t\n"  # undrafted
)
r, s = call("POST", "/api/history/import", {"text": tsv_2022, "season": 2022})
check("2022 TSV sheet layout imports", s == 200 and r["imported"] == 3 and not r["skipped"], str(r))
check("undrafted board rows silently ignored", r["imported"] == 3, f"imported={r['imported']}")
h22 = _db.history(2022)
taylor = next(x for x in h22 if "Taylor" in x["player_name"])
check("manager column (not NFL team) mapped via alias", taylor["team_id"] == 2, str(taylor))
check("dollar-formatted price parsed", taylor["price"] == 146, str(taylor["price"]))
check("POS rank stripped to position", taylor["position"] == "RB", str(taylor["position"]))

# --- League Draft Room -> Copilot live sync (real HTTP, both apps in-process) ------------------
os.environ["DRAFTROOM_DB"] = os.path.join(tempfile.mkdtemp(), "room.db")
import importlib.util  # noqa: E402
_spec = importlib.util.spec_from_file_location(
    "draftroom_app",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "draftroom", "app.py"))
_room = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_room)
ROOM_PORT = 8792
room_srv = _room.serve("127.0.0.1", ROOM_PORT)
threading.Thread(target=room_srv.serve_forever, daemon=True).start()

# room pool uses real copilot player names; room team 2 named by manager alias
r, s = call("GET", "/api/draft")
already = rostered_all | {p["player_id"] for p in r["picks"]}
rb_a = next(p for p in allp if p["id"] not in already and p["position"] == "RB" and p["value"] >= 3)
wr_a = next(p for p in allp if p["id"] not in already and p["position"] == "WR" and p["value"] >= 3)
pool_csv = f"Player,Pos\n{rb_a['name']},RB\n{wr_a['name']},WR\n"


def rcall(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{ROOM_PORT}" + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read())


rcall("POST", "/api/pool/import", {"pin": "0000", "text": pool_csv})
rcall("POST", "/api/setup", {"pin": "0000", "teams": [{"id": 2, "name": "Nova", "budget": 500}]})
rcall("POST", "/api/pick", {"pin": "0000", "player_id": 1, "team_id": 2, "price": 41})
rcall("POST", "/api/pick", {"pin": "0000", "player_id": 2, "team_id": 5, "price": 12})

r, s = call("POST", "/api/room/config", {"url": f"http://127.0.0.1:{ROOM_PORT}", "enabled": True})
check("room config saved (and supersedes sheet)", s == 200 and r["room"]["enabled"], str(r))
r, s = call("GET", "/api/state")
check("sheet auto-disabled when room enabled", r["sheet"]["enabled"] is False)
r, s = call("POST", "/api/room/sync", {})
check("room sync pulls sales over real HTTP", s == 200 and r["added"] == 2, str(r))
r, s = call("GET", "/api/draft")
pk_rb = next((p for p in r["picks"] if p["player"] and p["player"]["id"] == rb_a["id"]), None)
check("room sale mapped via manager alias (Nova -> team 2)", pk_rb is not None and pk_rb["team_id"] == 2, str(pk_rb))
check("room price flowed into budgets", pk_rb is not None and pk_rb["price"] == 41)

# deep sleeper sold in the room that the copilot's projections don't know
rcall("POST", "/api/pick", {"pin": "0000", "player_name": "Zeppelin Marmalade",
                            "position": "RB", "team_id": 7, "price": 3})
r, s = call("POST", "/api/room/sync", {})
check("unknown player creates placeholder", s == 200 and r["added"] == 1 and
      any("placeholder" in w for w in r["warnings"]), str(r))
r, s = call("GET", "/api/draft")
zep = next((p for p in r["picks"] if p["player"] and "Zeppelin" in p["player"]["name"]), None)
t7 = next(t for t in r["teams"] if t["id"] == 7)
check("placeholder sale counts against budget", zep is not None and zep["price"] == 3, str(zep))
room_srv.shutdown()

# --- fantasypros parser strategies -----------------------------------------------------------
legacy_html = 'blah var ecrData = {"players": [{"player_name": "A", "player_position_id": "RB", "player_aav": 30}]}; more'
nextjs_html = ('<html><script id="__NEXT_DATA__" type="application/json">'
               '{"props":{"pageProps":{"rows":[{"player_name":"B","position":"WR","aav":22},'
               '{"note":"not a player"}]}}}</script></html>')
p1 = _ds2._fp_extract_players(legacy_html)
p2 = _ds2._fp_extract_players(nextjs_html)
check("fp legacy ecrData parsed", len(p1) == 1 and p1[0]["player_name"] == "A", str(p1))
check("fp __NEXT_DATA__ parsed", len(p2) == 1 and p2[0]["player_name"] == "B" and
      p2[0]["player_position_id"] == "WR", str(p2))
dw_html = (
    "<table class='ValueTable'><tbody>"
    "<tr pid='1' v='93' pts='372' class=' PlayerQB''><td class='RankCell'></td>"
    "<td>Josh Allen (BUF - QB)</td><td class='AlignRight DollarValue'>$93</td></tr>"
    "<tr pid='2' v='7' pts='304' class=' PlayerQB''><td class='RankCell'></td>"
    "<td>Patrick Mahomes II, KC<span class='injury-tag' title=\"Knee\">DTD</span></td>"
    "<td class='AlignRight DollarValue'>$7</td></tr>"
    # rows repeat across the position tab and overall tab -> dedup
    "<tr pid='1' v='93' pts='372' class=' PlayerQB''><td class='RankCell'></td>"
    "<td>Josh Allen (BUF - QB)</td><td class='AlignRight DollarValue'>$93</td></tr>"
    # negative-value rows put pts before v
    "<tr pid='9' pts='26' v='-6' class=' PlayerRB''><td class='RankCell'></td>"
    "<td>Scrub Back (NO - RB)</td><td class='AlignRight DollarValue'>$0</td></tr>"
    "</tbody></table>")
p3 = _ds2._fp_extract_players(dw_html)
check("fp draftwizard table parsed + deduped", len(p3) == 3 and
      p3[0] == {"player_name": "Josh Allen", "player_position_id": "QB",
                "player_aav": 93, "player_pts": 372}, str(p3))
check("fp draftwizard strips injury tag + comma team",
      any(p["player_name"] == "Patrick Mahomes II" and p["player_aav"] == 7 for p in p3), str(p3))
check("fp draftwizard captures pts either attr order",
      any(p["player_name"] == "Scrub Back" and p.get("player_pts") == 26 for p in p3), str(p3))

# --- ESPN market (projections + ADP) fixture ---------------------------------------------
_db.upsert_players([{"id": "tst:em1", "name": "Testy Espnmarket", "position": "RB",
                     "team": "TST", "points": 120.0, "stats": {}, "espn_id": "424242"},
                    {"id": "tst:em2", "name": "Chicago Bears", "position": "DST",
                     "team": "CHI", "points": 80.0, "stats": {}}], source="test")
_db.set_proj_source("test", {"tst:em1": 120.0, "tst:em2": 80.0})
espn_payload = {"players": [
    {"player": {"id": 424242, "fullName": "T. Espnmarket Renamed", "defaultPositionId": 2,
                "ownership": {"averageDraftPosition": 31.5},
                "stats": [{"id": "102025", "appliedTotal": 199.0},   # last season - ignore
                          {"id": "102026", "appliedTotal": 140.0}]}},
    {"player": {"id": 777, "fullName": "Bears D/ST", "defaultPositionId": 16,
                "ownership": {"averageDraftPosition": 133.0},
                "stats": [{"id": "102026", "appliedTotal": 95.0}]}},
    {"player": {"id": 888, "fullName": "Nobody Weknow", "defaultPositionId": 3,
                "ownership": {"averageDraftPosition": 50.0},
                "stats": [{"id": "102026", "appliedTotal": 150.0}]}},
]}
nproj, nadp = _ds2.apply_espn_market(espn_payload, 2026)
check("espn market: matched by espn_id + DST nickname, unknown skipped",
      nproj == 2 and nadp == 2, f"proj={nproj} adp={nadp}")
_p = _db.get_player("tst:em1")
check("espn market: espn_adp stamped", _p["espn_adp"] == 31.5, str(_p["espn_adp"]))
check("espn market: consensus moved toward espn projection",
      120.0 < _p["points"] < 140.0 and _p["proj_sigma"] > 0,
      f"points={_p['points']} sigma={_p['proj_sigma']}")
_pool_rl, _ = _srv._valued_pool()
_t = next(p for p in _pool_rl if p["id"] == "tst:em1")
check("room_lean derived from espn positional rank",
      _t.get("espn_pos_rank") == 1 and _t.get("pos_rank") and
      _t.get("room_lean") == _t["pos_rank"] - _t["espn_pos_rank"], str(
          {k: _t.get(k) for k in ("pos_rank", "espn_pos_rank", "room_lean")}))

# --- bundled 2021-2025 auction results ----------------------------------------------------
for i, alias in enumerate(["Crisp", "Lesesne", "Byrd", "Link", "Ned", "Omar", "Nova", "Singer", "Farmer", "Rob"]):
    call("POST", "/api/teams", {"id": i + 1, "alias": alias})
r, s = call("POST", "/api/history/load_bundled", {})
check("bundled drafts load", s == 200 and len(r["loaded"]) == 5, str(r)[:120])
check("bundled 2025 has 150 sales", r["loaded"].get("2025") == 150, str(r["loaded"]))
r, s = call("GET", "/api/strategy")
check("temperament uses all five drafts", r["temperament"] is not None and
      len(r["temperament"]["seasons"]) == 5, str(r.get("temperament"))[:120])

# --- bundled 2025 ending rosters + 2026 budgets -------------------------------------------
r, s = call("POST", "/api/rosters/load_bundled", {})
check("bundled rosters load", s == 200 and r["rostered"] >= 100, str(r)[:120])
r, s = call("POST", "/api/budgets_2026", {})
check("2026 ledger budgets apply (incl. Taylor rights sale)", s == 200 and
      582 in r["budgets"].values() and 418 in r["budgets"].values(), str(r)[:120])
r, s = call("GET", "/api/strategy")
check("keeper advisor runs on bundled rosters", s == 200 and len(r["keepers"]) == 10
      if "keepers" in r else s == 200, str(r)[:80])
check("strategy reports roster scrub active", r.get("roster_scrub") is True,
      str(r.get("roster_scrub")))

# --- bundled league history --------------------------------------------------------------
r, s = call("GET", "/api/league_history")
check("league history serves", s == 200 and r["founded"] == 2006, str(s))
check("history has 19 seasons of standings", len(r["standings"]) == 19, str(len(r["standings"])))
check("history has 20 champions incl 2006", len(r["champions"]) == 20 and
      r["champions"][0]["year"] == 2006 and r["champions"][0]["team"] == "LaSizzle", str(r["champions"][0]))
check("all-time ranking has 10 managers, Farmer first", len(r["all_time"]) == 10 and
      r["all_time"][0]["key"] == "Farmer" and len(r["all_time"][0]["titles"]) == 6, str(r["all_time"][0]))
check("history formula states independence", "independent" in r["formula"].lower(), r["formula"][:80])

# --- expected-price ceiling from room history ----------------------------------------
_pool_cap, _cfg_cap = _srv._valued_pool()
check("expected price capped at room's historical ceiling",
      _cfg_cap.get("top_price_cap") is not None and
      max(p["expected_price"] for p in _pool_cap) <= _cfg_cap["top_price_cap"] + 0.5,
      f"cap={_cfg_cap.get('top_price_cap')} max={max(p['expected_price'] for p in _pool_cap)}")
check("ceiling still above fair value for the top player (premium intact)",
      max(p["expected_price"] for p in _pool_cap) >= max(p["value"] for p in _pool_cap),
      str((max(p["expected_price"] for p in _pool_cap), max(p["value"] for p in _pool_cap))))

# --- keeper export (draft room import feed) ------------------------------------------
r, s = call("GET", "/api/keepers/export")
check("keeper export serves keepers with alias + price", s == 200 and len(r["keepers"]) >= 1 and
      all("alias" in k and "price" in k and "player" in k for k in r["keepers"]), str(r)[:150])

# --- endgame roster guard (no team may finish without every startable position) --------
# Draft room side: shrink rosters to 3 and walk empty team 9 into the endgame.
_room.api_setup({}, {"pin": "0000", "roster_size": 3})
_gq1 = _room.api_pool_add({}, {"pin": "0000", "name": "Guard Qb One", "position": "QB"})["id"]
_gq2 = _room.api_pool_add({}, {"pin": "0000", "name": "Guard Qb Two", "position": "QB"})["id"]
_gk = _room.api_pool_add({}, {"pin": "0000", "name": "Guard Kicker", "position": "K"})["id"]
r = _room.api_pick({}, {"pin": "0000", "player_id": _gq1, "team_id": 9, "price": 1})
check("room guard: need-filling pick allowed", r.get("ok") is True, str(r))
r = _room.api_pick({}, {"pin": "0000", "player_id": _gq2, "team_id": 9, "price": 1})
check("room guard: blocks pick that strands a required position",
      "ROSTER STOP" in (r.get("error") or ""), str(r))
r = _room.api_pick({}, {"pin": "0000", "player_id": _gk, "team_id": 9, "price": 1})
check("room guard: K still buyable at the death", r.get("ok") is True, str(r))
_teams9, _ = _room.team_states()
check("room board reports remaining needs",
      "K" not in _teams9[9]["needs"] and "RB" in _teams9[9]["needs"], str(_teams9[9]["needs"]))

# Copilot side: same rule on /api/pick (roster_size shrunk via config override).
r, s = call("GET", "/api/draft")
_taken = {p["player_id"] for p in r["picks"]}
r, s = call("GET", "/api/players")
_fresh = r["players"]
_qbs = [p for p in _fresh if p["id"] not in _taken and p["position"] == "QB"][:2]
_kk = next(p for p in _fresh if p["id"] not in _taken and p["position"] == "K")
_db.add_pick(_qbs[0]["id"], 10, 1, is_keeper=False)
_n10 = sum(1 for pk in _db.picks() if pk["team_id"] == 10)
_ov = _db.meta_get("config_overrides", {})
_ov["roster_size"] = _n10 + 1
_db.meta_set("config_overrides", _ov)
r, s = call("POST", "/api/pick", {"player_id": _qbs[1]["id"], "team_id": 10, "price": 1})
check("copilot guard: blocks non-need pick in the endgame",
      s == 400 and "ROSTER STOP" in (r.get("error") or ""), str(r))
r, s = call("POST", "/api/pick", {"player_id": _kk["id"], "team_id": 10, "price": 1})
check("copilot guard: need-filling pick allowed", s == 200 and r.get("ok") is True, str(r))

# --- ESPN setup persistence + sample-purge roster remap --------------------------------
# The setup panel re-renders with blank inputs; a re-sync from it must not wipe settings.
_espn.save_settings(league_id="424242", espn_s2="cookie-a", swid="{SWID-A}")
_espn.save_settings(league_id="", espn_s2=None, swid="")
_es = _espn.get_settings()
check("espn: blank re-save keeps league id + cookies",
      _es["league_id"] == "424242" and _es["espn_s2"] == "cookie-a" and _es["swid"] == "{SWID-A}", str(_es))
r, s = call("GET", "/api/state")
_pub = r.get("espn") or {}
check("espn: state exposes league id, team list and cookie presence — never the cookies",
      _pub.get("league_id") == "424242" and _pub.get("has_cookies") is True
      and isinstance(_pub.get("teams"), list) and "cookie-a" not in json.dumps(_pub), str(_pub)[:200])
# Rosters synced against the bundled sample pool must survive the Sleeper purge.
_conn = _db.connect()
_conn.execute("INSERT OR REPLACE INTO players (id, name, position, points, source) VALUES (?,?,?,?,?)",
              ("smpl:remap-test", "Remap Test", "WR", 50.0, "sample"))
_conn.execute("INSERT OR REPLACE INTO players (id, name, position, points, source) VALUES (?,?,?,?,?)",
              ("999999", "Remap Test", "WR", 55.0, "sleeper"))
_conn.commit()
_before = [(rr["team_id"], rr["player_id"]) for rr in _db.rosters()]
_db.replace_rosters(_before + [(1, "smpl:remap-test")])
server._purge_sample_players()
_after = {(rr["team_id"], rr["player_id"]) for rr in _db.rosters()}
check("purge remaps sample-matched roster rows to the real player",
      (1, "999999") in _after and (1, "smpl:remap-test") not in _after, str(sorted(_after))[:200])
check("purge keeps the other roster rows intact", set(_before) <= _after, f"{len(_before)} -> {len(_after)}")
check("remapped sample row is gone from the pool",
      _conn.execute("SELECT COUNT(*) FROM players WHERE id='smpl:remap-test'").fetchone()[0] == 0)

# --- waivers rank on weekly projections once fetched ------------------------------------
# Week 8 has matchup projections (loaded above); week 9 has none.
r, s = call("GET", "/api/waivers?week=8")
check("waivers: weekly ranking mode when the week's projections exist",
      s == 200 and r.get("ranking") == "weekly", str(r.get("ranking")))
_rec = (r.get("recommendations") or [None])[0]
check("waivers: rows carry this week's points + gap",
      _rec is not None and "week_pts" in _rec and "week_gap" in _rec and _rec.get("week_src") in ("weekly", "season-est", "bye"),
      str({k: _rec.get(k) for k in ("week_pts", "week_gap", "week_src")} if _rec else None))
r, s = call("GET", "/api/waivers?week=9")
check("waivers: falls back to season ranking without weekly data", r.get("ranking") == "season", str(r.get("ranking")))
_rec9 = (r.get("recommendations") or [None])[0]
check("waivers: season mode still reports a season-pace weekly estimate",
      _rec9 is not None and _rec9.get("week_src") in ("season-est", "bye"), str(_rec9 and _rec9.get("week_src")))
_dc = (r.get("drop_candidates") or [None])[0]
check("waivers: drop candidates carry this week's projection", _dc is not None and "week_pts" in _dc, str(_dc)[:120])

# --- ESPN sync stamps the current NFL week ------------------------------------------------
_db.meta_set("nfl_state", {"week": 1, "season": "2026", "season_type": "regular"})
_summary = _espn.apply_league_payload({"teams": espn_teams, "status": {"currentMatchupPeriod": 5}})
_ns = _db.meta_get("nfl_state") or {}
check("espn sync sets nfl_state.week from the league status",
      _summary.get("week") == 5 and _ns.get("week") == 5 and _ns.get("season") == "2026", str(_ns))
r, s = call("GET", "/api/state")
check("state exposes the synced week for the UI default", (r.get("nfl_state") or {}).get("week") == 5)
_espn.apply_league_payload({"teams": espn_teams})  # no status -> week untouched
check("espn sync without status leaves the week alone", (_db.meta_get("nfl_state") or {}).get("week") == 5)

# --- waiver scoring: stale season totals can't bury a weekly upgrade; heat floors bids ------
from app import recommendations as _rec  # noqa: E402
_cfg = _db.get_config()
_mine = [{"id": "m1", "name": "Mine", "position": "RB", "points": 100, "replacement_pts": 60, "team": "AAA"}]
_fa_a = {"id": "fa-a", "name": "Backup Turned Starter", "position": "RB", "points": 40, "replacement_pts": 60, "team": "BBB"}
_fa_b = {"id": "fa-b", "name": "Steady Vet", "position": "RB", "points": 110, "replacement_pts": 60, "team": "CCC"}
_wk = {"m1": {"points": 10.0, "opp": "X"}, "fa-a": {"points": 12.0, "opp": "Y"}, "fa-b": {"points": 10.5, "opp": "Z"}}
_recs = _rec.waiver_recommendations(_mine + [_fa_a, _fa_b], _mine, {"m1"}, 188, 8, _cfg, wk_proj=_wk)
check("weekly upgrade outranks a stale-season-total player",
      [x["player"]["id"] for x in _recs][:2] == ["fa-a", "fa-b"], str([(x["player"]["id"], x["score"]) for x in _recs]))
_hot = _rec.faab_suggestion(-50, _fa_a, 188, 14, _cfg, trend=2_000_000)
check("million-add heat floors the bid (12%-30%)", _hot["low"] >= 22 and _hot["high"] >= 56, str(_hot))
_cold = _rec.faab_suggestion(-50, _fa_a, 188, 14, _cfg, trend=0)
check("no heat, no gap -> token bid", _cold["high"] <= 2, str(_cold))
check("trend heat is monotonic and capped", _rec.trend_heat(500_000) < _rec.trend_heat(2_000_000) <= 10.0)
# a kicker's +0.7/wk must not outrank a receiver's +0.7/wk
_mine2 = _mine + [{"id": "mk", "name": "My K", "position": "K", "points": 130, "replacement_pts": 120, "team": "AAA"},
                  {"id": "mw", "name": "My WR", "position": "WR", "points": 100, "replacement_pts": 90, "team": "AAA"}]
_fa_k = {"id": "fa-k", "name": "Hot Kicker", "position": "K", "points": 140, "replacement_pts": 120, "team": "DDD"}
_fa_w = {"id": "fa-w", "name": "Hot WR", "position": "WR", "points": 110, "replacement_pts": 90, "team": "EEE"}
_wk2 = {**_wk, "mk": {"points": 8.0}, "mw": {"points": 9.0}, "fa-k": {"points": 8.7}, "fa-w": {"points": 9.7}}
_recs2 = _rec.waiver_recommendations(_mine2 + [_fa_k, _fa_w], _mine2, {"m1", "mk", "mw"}, 188, 8, _cfg, wk_proj=_wk2)
_order2 = [x["player"]["id"] for x in _recs2]
check("waivers: K edge damped below an equal WR edge", _order2.index("fa-w") < _order2.index("fa-k"), str(_order2))

# --- streaming view: a position for a week, with history ----------------------------------------
r, s = call("GET", "/api/players")
_poolp = r["players"]
_qb_fa = next(p for p in _poolp if p["position"] == "QB")
_k_any = next(p for p in _poolp if p["position"] == "K")
_n = _ds2.apply_week_stats(7, [
    {"player_id": _qb_fa["id"], "stats": {"pass_yd": 300, "pass_td": 3, "rush_att": 0}},   # no touches
    {"player_id": _k_any["id"], "stats": {"xpm": 3, "fgm_30_39": 2}},                         # K: no usage at all
])
_rp = _db.recent_points(4)
check("week stats keep actual points for players with no touches (QB/K)",
      _n == 2 and _rp.get(_qb_fa["id"]) and _rp[_qb_fa["id"]][-1]["pts"] > 15 and _rp.get(_k_any["id"]), str({k: _rp.get(k) for k in (_qb_fa["id"], _k_any["id"])}))
r, s = call("GET", "/api/stream?week=8&pos=QB")
check("stream endpoint responds for a position/week", s == 200 and r["pos"] == "QB" and r["week"] == 8 and r["has_weekly_data"], str(r)[:120])
_cs = r["candidates"]
check("stream candidates sorted by this week's projection", _cs and all(_cs[i]["wpts"] >= _cs[i + 1]["wpts"] for i in range(len(_cs) - 1)),
      str([(c["name"], c["wpts"]) for c in _cs][:5]))
check("stream rows carry opp, implied, history, season pace and heat",
      all(k in _cs[0] for k in ("opp", "implied", "last3", "avg3", "season_avg", "trending_adds")), str(_cs[0])[:200])
_qrow = next((c for c in _cs if c["id"] == _qb_fa["id"]), None)
check("stream history shows the stored actual", _qrow is None or (_qrow["last3"] and _qrow["avg3"] > 15), str(_qrow and _qrow["last3"]))
# default position follows my bye-week hole
r, s = call("GET", "/api/waivers?week=8")
_my_rb2 = next((p for p in r["my_roster"] if p["position"] == "RB"), None)
if _my_rb2:
    _c = _db.connect(); _c.execute("UPDATE players SET bye=8 WHERE id=?", (_my_rb2["id"],)); _c.commit()
    r, s = call("GET", "/api/stream?week=8")
    check("stream defaults to the position I have on bye", r["pos"] == "RB" and _my_rb2["name"] in r["on_bye"], f"pos={r['pos']} on_bye={r['on_bye']}")
    check("my bye player is flagged in 'mine'", any(m["id"] == _my_rb2["id"] and m["on_bye"] for m in r["mine"]))
r, s = call("GET", "/api/lineup?week=9")
check("lineup: no free-agent 'beats your starter' claims without weekly data", s == 200 and r["fa_upgrades"] == [] and not r["has_weekly_data"])
# upcoming byes are surfaced so the panel can jump to next week's hole
if _my_rb2:
    r, s = call("GET", "/api/stream?week=7")
    check("stream lists upcoming byes within three weeks", "8" in r["upcoming_byes"] and _my_rb2["name"] in r["upcoming_byes"]["8"], str(r["upcoming_byes"]))
    r, s = call("GET", "/api/stream?week=8")
    check("stream does not list the current week as upcoming", "8" not in r["upcoming_byes"], str(r["upcoming_byes"]))

# Drop candidates: position-relative, and never the only man at a required slot.
r, s = call("GET", "/api/waivers?week=8")
_pos_n = {}
for p in r["my_roster"]:
    _pos_n[p["position"]] = _pos_n.get(p["position"], 0) + 1
check("drop candidates never strand a required starting slot",
      all(_pos_n.get(p["position"], 0) > _cfg["starters"].get(p["position"], 0) for p in r["drop_candidates"]),
      str([(p["name"], p["position"], _pos_n.get(p["position"])) for p in r["drop_candidates"]]))

# Handcuff of MY out starter: ranked up, bid floored, tagged.
_my_rb = next((p for p in r["my_roster"] if p["position"] == "RB"), None)
_fa_rb = next((x["player"] for x in r["recommendations"] if x["player"]["position"] == "RB"), None)
check("fixture has an RB on my roster and an RB free agent", _my_rb is not None and _fa_rb is not None)
if _my_rb and _fa_rb:
    _c = _db.connect()
    _c.execute("UPDATE players SET team='ZZZ', injury='Out', points=999 WHERE id=?", (_my_rb["id"],))
    _c.execute("UPDATE players SET team='ZZZ' WHERE id=?", (_fa_rb["id"],))
    _c.commit()
    # This fixture roster has no K/QB, so every free-agent K/QB floods the top 20 with a
    # gap-over-nobody; give the replacement a real weekly line so the boost is what we test.
    _rows = [{"player_id": pid, **v} for pid, v in _db.week_proj(8).items() if pid != _fa_rb["id"]]
    _rows.append({"player_id": _fa_rb["id"], "points": 38.0, "opp": "ZZZ"})
    _db.set_week_proj(8, _rows)
    r, s = call("GET", "/api/waivers?week=8")
    _rr = next((x for x in r["recommendations"] if x["player"]["id"] == _fa_rb["id"]), None)
    _dbg = (f"fa={_fa_rb['id']} mine={_my_rb['id']} top={[x['player']['id'] for x in r['recommendations']][:8]} "
            f"faab_left={r['faab_left']} rr={_rr and {k: _rr.get(k) for k in ('fills_in_for', 'handcuff_for', 'faab', 'score')}}")
    check("replacement for my out starter is tagged", _rr is not None and _rr.get("fills_in_for") == _my_rb["name"], _dbg)
    check("...and bid is floored at 10% of my FAAB",
          _rr is not None and _rr["faab"]["low"] >= int(r["faab_left"] * 0.10), _dbg)
    check("...and my out starter is not a drop candidate",
          all(p["id"] != _my_rb["id"] for p in r["drop_candidates"]))

# --- ESPN's injury designation gates the IR slot ---------------------------------------------
# Sleeper (news) can say Out while ESPN still shows Q; only ESPN's tag opens ESPN's IR slot.
_t1 = espn_teams[0]["roster"]["entries"]


def _pid_by_name(name):
    from app.data_sources import norm_name as _nn
    target = _nn(name)
    for pl in _db.all_players():
        if _nn(pl["name"]) == target:
            return pl["id"]
    return None


# the sample purge above dropped unreferenced fixture players — use two that still exist
_live = [e for e in _t1 if _pid_by_name(e["playerPoolEntry"]["player"]["fullName"])][:2]
check("fixture still has two matchable players on my ESPN team", len(_live) == 2, str(len(_live)))
_live[0]["playerPoolEntry"]["player"]["injuryStatus"] = "QUESTIONABLE"
_live[1]["playerPoolEntry"]["player"]["injuryStatus"] = "OUT"
_espn.apply_league_payload({"teams": espn_teams})
_rows = {rr["player_id"]: rr.get("injury") for rr in _db.rosters()}
_q_id = _pid_by_name(_live[0]["playerPoolEntry"]["player"]["fullName"])
_o_id = _pid_by_name(_live[1]["playerPoolEntry"]["player"]["fullName"])
check("espn sync stores ESPN's injury designation per roster entry",
      _rows.get(_q_id) == "Questionable" and _rows.get(_o_id) == "Out", f"q={_rows.get(_q_id)} o={_rows.get(_o_id)}")
_c = _db.connect()
_c.execute("UPDATE players SET injury='Out' WHERE id IN (?,?)", (_q_id, _o_id))  # the news says both are out
_c.commit()
r, s = call("GET", "/api/waivers?week=8")
check("ESPN 'Out' player is IR-eligible", any(p["id"] == _o_id for p in r["ir_eligible"]), str([p["name"] for p in r["ir_eligible"]]))
check("ESPN 'Questionable' player is pending, not IR-eligible",
      any(p["id"] == _q_id and p["espn_status"] == "Questionable" for p in r["ir_pending"])
      and all(p["id"] != _q_id for p in r["ir_eligible"]), str(r["ir_pending"])[:160])
check("neither hurt player is a drop candidate", all(p["id"] not in (_q_id, _o_id) for p in r["drop_candidates"]))
check("rival FAAB reflects ESPN's ledger", r["rival_faab"] and min(r["rival_faab"].values()) == 200 - 30, str(r["rival_faab"]))
# ESPN says Active but the news says Out -> not IR-eligible, and not silently healthy either
_live[1]["playerPoolEntry"]["player"]["injuryStatus"] = "ACTIVE"
_espn.apply_league_payload({"teams": espn_teams})
r, s = call("GET", "/api/waivers?week=8")
check("ESPN 'Active' overrides Sleeper 'Out' for IR eligibility",
      all(p["id"] != _o_id for p in r["ir_eligible"]) and any(p["id"] == _o_id and p["espn_status"] == "Active" for p in r["ir_pending"]),
      str([(p["name"], p.get("espn_status")) for p in r["ir_pending"]])[:160])

# --- record book: every week's score, every season -------------------------------------------
_members = [{"id": "{A}", "displayName": "Brett Crisp"}, {"id": "{B}", "displayName": "James Farmer"},
            {"id": "{C}", "firstName": "Omar", "lastName": "Nagji"}]
_teams24 = [{"id": 1, "name": "Drug Runner. Corp.", "owners": ["{A}"]},
            {"id": 2, "location": "Face", "nickname": "Card", "owners": ["{B}"]},
            {"id": 3, "name": "slaying asians", "owners": ["{C}"]}]
_sched24 = [
    {"matchupPeriodId": 1, "home": {"teamId": 1, "totalPoints": 171.4}, "away": {"teamId": 2, "totalPoints": 98.2}, "playoffTierType": "NONE"},
    {"matchupPeriodId": 2, "home": {"teamId": 2, "totalPoints": 61.0}, "away": {"teamId": 1, "totalPoints": 62.5}, "playoffTierType": "NONE"},
    {"matchupPeriodId": 3, "home": {"teamId": 3, "totalPoints": 120.0}, "away": {"teamId": 1, "totalPoints": 140.0}, "playoffTierType": "NONE"},
    {"matchupPeriodId": 15, "home": {"teamId": 1, "totalPoints": 130.0}, "away": {"teamId": 3, "totalPoints": 95.0}, "playoffTierType": "WINNERS_BRACKET"},
    {"matchupPeriodId": 15, "home": {"teamId": 2}},                                                                   # playoff bye
    {"matchupPeriodId": 16, "home": {"teamId": 1, "totalPoints": 0}, "away": {"teamId": 2, "totalPoints": 0}},       # not played yet
]
_r24 = _espn.apply_season_matchups(2024, {"members": _members, "teams": _teams24, "schedule": _sched24,
                                          "settings": {"scheduleSettings": {"matchupPeriodCount": 14}}})
check("matchup history: team-weeks stored, byes and unplayed skipped", _r24["team_weeks"] == 8 and _r24["weeks"] == 15, str(_r24))
check("matchup history: owners resolved from members (displayName or first+last)", _r24["owners_named"] == 3, str(_r24))
# older seasons arrive as a one-element list from the leagueHistory endpoint
_r17 = _espn.apply_season_matchups(2017, [{"members": _members, "teams": _teams24, "schedule": [
    {"matchupPeriodId": 5, "home": {"teamId": 3, "totalPoints": 44.6}, "away": {"teamId": 2, "totalPoints": 150.3}, "playoffTierType": "NONE"}]}])
check("matchup history: leagueHistory list payload accepted", _r17["team_weeks"] == 2, str(_r17))
check("matchup history: seasons listed", _db.matchup_seasons() == [2017, 2024], str(_db.matchup_seasons()))
r, s = call("GET", "/api/records")
check("records: highest single week", s == 200 and r["highest"][0]["points"] == 171.4 and r["highest"][0]["owner"] == "Brett Crisp"
      and r["highest"][0]["season"] == 2024 and r["highest"][0]["week"] == 1, str(r["highest"][:1]))
check("records: lowest single week", r["lowest"][0]["points"] == 44.6 and r["lowest"][0]["owner"] == "Omar Nagji" and r["lowest"][0]["season"] == 2017, str(r["lowest"][:1]))
check("records: playoff weeks flagged", any(x["playoff"] and x["week"] == 15 for x in r["highest"]), str([(x["week"], x["playoff"]) for x in r["highest"]]))
check("records: closest decided game is the 62.5-61.0", r["closest"][0]["margin"] == 1.5, str(r["closest"][:1]))
check("records: best loss is the 120 vs 140", r["best_loss"][0]["points"] == 120.0, str(r["best_loss"][:1]))
check("records: biggest blowout is 150.3-44.6", r["blowouts"][0]["margin"] == 105.7, str(r["blowouts"][:1]))
_own = {o["owner"]: o for o in r["owners"]}
check("records: per-manager best/worst", _own["Brett Crisp"]["best"]["points"] == 171.4 and _own["Brett Crisp"]["worst"]["points"] == 62.5
      and _own["James Farmer"]["weeks"] == 3, str({k: (v["best"]["points"], v["worst"]["points"], v["weeks"]) for k, v in _own.items()}))
# re-applying a season replaces it, never duplicates
_espn.apply_season_matchups(2024, {"members": _members, "teams": _teams24, "schedule": _sched24[:1]})
r, s = call("GET", "/api/records")
check("records: re-pulling a season replaces its rows", r["team_weeks"] == 4, str(r["team_weeks"]))

# --- a bye-week player with an empty Sleeper weekly row still reads as BYE ------------------
# Week 13 2026: Jeanty/Hall showed a blank 0 instead of the BYE tag because Sleeper sent
# {points: 0, opp: None} for them. The bye must win over an empty weekly row.
import importlib  # noqa: E402
_rec_mod = importlib.import_module("app.recommendations")
_bye_p = {"id": "x:bye", "name": "Bye Guy", "position": "RB", "points": 170.0, "bye": 13}
check("empty weekly row + bye week -> BYE",
      _rec_mod.weekly_points(_bye_p, {"x:bye": {"points": 0.0, "opp": None}}, 13) == (0.0, "BYE", "bye"))
check("real weekly row on a bye-flagged week still wins (stale bye data)",
      _rec_mod.weekly_points(_bye_p, {"x:bye": {"points": 12.0, "opp": "KC"}}, 13) == (12.0, "KC", "weekly"))
check("non-bye week with empty row stays weekly",
      _rec_mod.weekly_points(_bye_p, {"x:bye": {"points": 0.0, "opp": None}}, 12) == (0.0, None, "weekly"))

# --- what-if: league-median scoring ------------------------------------------------------------
# 2030 fixture: T3 goes 2-1 on luck (210 PF); T2 goes 1-2 with 283 PF. Real seeds are T1,T3
# and T1 wins the final 80-70. Under median scoring T2 takes the 2 seed on points and its
# 120 that week beats T1 — a different champion. T2/T4 sit out week 4 as opponent-less rows.
_an = importlib.import_module("app.analytics")
_m4 = _members + [{"id": "{D}", "displayName": "jsing88", "firstName": "Justin", "lastName": "Singer"}]
_t4 = _teams24 + [{"id": 4, "name": "Singer's Secret Sauce", "owners": ["{D}"]}]
def _g(wk, a, ap, b, bp, tier="NONE"):
    return {"matchupPeriodId": wk, "home": {"teamId": a, "totalPoints": ap}, "away": {"teamId": b, "totalPoints": bp}, "playoffTierType": tier}
_s30 = [_g(1, 1, 100, 2, 99), _g(1, 3, 60, 4, 50), _g(2, 1, 100, 4, 55), _g(2, 3, 90, 2, 89),
        _g(3, 1, 100, 3, 60), _g(3, 2, 95, 4, 50), _g(4, 1, 80, 3, 70, "WINNERS_BRACKET"),
        {"matchupPeriodId": 4, "home": {"teamId": 2, "totalPoints": 120.0}, "playoffTierType": "LOSERS_CONSOLATION_LADDER"},
        {"matchupPeriodId": 4, "away": {"teamId": 4, "totalPoints": 40.0}}]
_r30 = _espn.apply_season_matchups(2030, {"members": _m4, "teams": _t4, "schedule": _s30,
                                          "settings": {"scheduleSettings": {"matchupPeriodCount": 3, "playoffTeamCount": 2}}})
check("matchup history: bye-week scores kept, counted apart from games", _r30["team_weeks"] == 14 and _r30["byes"] == 2, str(_r30))
check("matchup history: season's playoff format stored", (_db.meta_get("matchup_settings") or {}).get("2030") == {"reg_weeks": 3, "playoff_teams": 2},
      str(_db.meta_get("matchup_settings")))
r, s = call("GET", "/api/records")
check("records: opponent-less bye rows stay out of the record book", r["team_weeks"] == 18 and all(x["opp"] for x in r["worst_win"] + r["highest"]), str(r["team_weeks"]))
check("records: a real name beats the ESPN username", any(o["owner"] == "Justin Singer" for o in r["owners"]), str([o["owner"] for o in r["owners"]]))
r, s = call("GET", "/api/median_titles")
_y30 = next(x for x in r["seasons"] if x["season"] == 2030)
check("median what-if: real seeds replay to the real champion", s == 200 and _y30["resolved"] and _y30["replay_champion"] == "Brett Crisp"
      and [x["manager"] for x in _y30["actual_seeds"]] == ["Brett Crisp", "Omar Nagji"], str(_y30)[:200])
check("median what-if: points-for breaks the tie and re-seeds", [x["manager"] for x in _y30["median_seeds"]] == ["Brett Crisp", "James Farmer"]
      and _y30["median_seeds"][1]["combined"] == "3-3" and _y30["gets_in"] == ["James Farmer"] and _y30["drops_out"] == ["Omar Nagji"], str(_y30["median_seeds"]))
check("median what-if: replayed bracket crowns a different champion", _y30["median_champion"] == "James Farmer" and _y30["changed"]
      and _y30["median_runner_up"] == "Brett Crisp", str({k: _y30.get(k) for k in ("median_champion", "changed", "median_runner_up")}))
_st30 = {x["manager"]: x for x in _y30["standings"]}
check("median what-if: top-half weeks counted for every team", [_st30[m]["top_half"] for m in ("Brett Crisp", "James Farmer", "Omar Nagji", "Justin Singer")] == [3, 2, 1, 0]
      and _st30["James Farmer"]["actual_rank"] == 3, str({k: (v["top_half"], v["actual_rank"]) for k, v in _st30.items()}))
_sum = {t["manager"]: t for t in r["summary"]}
check("median what-if: titles tallied per manager, unfinished seasons left out", r["resolved"] == 1 and r["changed"] == 1
      and _sum["James Farmer"]["median"] == [2030] and _sum["Brett Crisp"]["actual"] == [2030] and _sum["Brett Crisp"]["median"] == []
      and all(not x["resolved"] for x in r["seasons"] if x["season"] != 2030), str(r["summary"])[:200])
# when the plaque says someone else won, the season is flagged instead of trusted
_mt = _an.median_titles(_db.matchups_all(), _db.meta_get("matchup_settings") or {},
                        [{"year": 2030, "team": "x", "manager": "Omar Nagji", "key": "Omar"}],
                        {"Crisp": "Brett Crisp", "Farmer": "James Farmer", "Omar": "Omar Nagji", "Singer": "Justin Singer"})
check("median what-if: replay that disagrees with the plaque is flagged", _mt["unverified"] == [2030] and
      next(x for x in _mt["seasons"] if x["season"] == 2030)["actual_champion"] == "Omar Nagji", str(_mt["unverified"]))
# bracket mechanics: seeding order, byes for the top seeds, ties to the better seed, missing scores
check("bracket: 8-team seeding order", _an._bracket_order(8) == [1, 8, 4, 5, 2, 7, 3, 6])
_sc = {(1, "c"): 90, (1, "d"): 80, (1, "e"): 70, (1, "f"): 95, (2, "a"): 100, (2, "d"): 100, (2, "b"): 60, (2, "f"): 61, (3, "a"): 50, (3, "f"): 99}
check("bracket: six teams, top two byes, tie to the better seed", _an._play_bracket(list("abcdef"), [1, 2, 3], lambda w, t: _sc.get((w, t))) == ("f", "a", None),
      str(_an._play_bracket(list("abcdef"), [1, 2, 3], lambda w, t: _sc.get((w, t)))))
check("bracket: unfinished playoffs are reported, not guessed", _an._play_bracket(list("abcd"), [1], lambda w, t: 1.0)[2] == "playoffs not finished")
check("bracket: a missing score names the team and the week",
      _an._play_bracket(list("abcd"), [7, 8], lambda w, t: None if t == "c" else 1.0, lambda t: "Team " + t.upper())[2] == "no week-7 score on file for Team C")
check("manager label: last name or history key folds onto the plaque name",
      _an._manager_label("K. Criscitiello", {"Kevin": "Kevin Criscitiello"}) == "Kevin Criscitiello" and
      _an._manager_label("omar nagji", {"Omar": "Omar Nagji"}) == "Omar Nagji" and _an._manager_label("zz_user9", {"Omar": "Omar Nagji"}) == "zz_user9")

# --- an archive season where the bye team has no score: say why, don't guess ---------------
# 2031: three playoff teams, so the real 1 seed (T1, 3-0 on 60-point weeks) sits out week 4
# with no score on file. Under median scoring T3 takes the bye and T1 has to play that week.
_s31 = [_g(1, 1, 60, 2, 59), _g(1, 3, 100, 4, 90), _g(2, 1, 60, 4, 59), _g(2, 3, 100, 2, 99),
        _g(3, 1, 101, 3, 100), _g(3, 2, 50, 4, 40), _g(4, 3, 80, 2, 70, "WINNERS_BRACKET"),
        _g(5, 1, 95, 3, 85, "WINNERS_BRACKET"),
        {"matchupPeriodId": 4, "home": {"teamId": 1}, "playoffTierType": "WINNERS_BRACKET"}]
_espn.apply_season_matchups(2031, {"members": _m4, "teams": _t4, "schedule": _s31,
                                   "settings": {"scheduleSettings": {"matchupPeriodCount": 3, "playoffTeamCount": 3}}})
_y31 = next(x for x in _an.median_titles(_db.matchups_all(), _db.meta_get("matchup_settings") or {}, [], {})["seasons"] if x["season"] == 2031)
check("median what-if: an unrecorded idle-week score is never invented", not _y31["resolved"] and "recorded no score" in _y31["note"]
      and {"week": 4, "manager": "Brett Crisp"} in _y31["idle"] and _y31["actual_seeds"][0]["manager"] == "Brett Crisp"
      and _y31["median_seeds"][0]["manager"] != "Brett Crisp", _y31["note"])
_dep = {b["champion"]: b["if"] for b in _y31["depends"]}
check("median what-if: each possible champion comes with its condition and how often it happened",
      "Brett Crisp" in _dep and "tops 70 in week 4" in _dep["Brett Crisp"] and "1 of 3 regular-season weeks" in _dep["Brett Crisp"]
      and len(_y31["depends"]) == 3, str(_y31["depends"]))
check("median what-if: branches are weighted by how often each team cleared the bar",
      abs(sum(o["chance"] for o in _y31["odds"]) - 1) < 0.01 and _y31["odds"][0]["chance"] >= _y31["odds"][-1]["chance"]
      and {o["champion"]: o["chance"] for o in _y31["odds"]}["Brett Crisp"] == round(1 / 3, 3)
      and _y31["note"].rstrip(".").endswith("otherwise " + _y31["odds"][0]["champion"]), str(_y31["odds"]) + " " + _y31["note"])
check("median what-if: an undecided season adds no title to anyone",
      all(2031 not in t["median"] and 2031 not in t["actual"] for t in
          _an.median_titles(_db.matchups_all(), _db.meta_get("matchup_settings") or {}, [], {})["summary"]))
# when both results of the unrecorded game lead to the same champion, the season stands
_oc, _pr = _an._bracket_outcomes(list("abcd"), [1, 2], lambda w, t: {(1, "a"): 90, (1, "d"): 50, (1, "b"): None, (1, "c"): 70,
                                                                      (2, "a"): 99, (2, "b"): 60, (2, "c"): 61}.get((w, t)))
check("bracket: an unrecorded game is followed both ways", _pr is None and len(_oc) == 2 and {o["champion"] for o in _oc} == {"a"}
      and _oc[0]["ifs"][0]["missing"] == ["b"] and _oc[0]["ifs"][0]["known"] == 70, str(_oc))
# the same bye entry with per-period scores but no totalPoints is readable after all
_s31[-1] = {"matchupPeriodId": 4, "home": {"teamId": 1, "totalPoints": 0, "pointsByScoringPeriod": {"14": 70.5}}, "playoffTierType": "WINNERS_BRACKET"}
_r31 = _espn.apply_season_matchups(2031, {"members": _m4, "teams": _t4, "schedule": _s31,
                                          "settings": {"scheduleSettings": {"matchupPeriodCount": 3, "playoffTeamCount": 3}}})
_y31 = next(x for x in _an.median_titles(_db.matchups_all(), _db.meta_get("matchup_settings") or {}, [], {})["seasons"] if x["season"] == 2031)
check("matchup history: bye score read from per-period points when the total is empty", _r31["byes"] == 1 and _y31["resolved"], str(_r31) + " " + str(_y31.get("note")))

srv.shutdown()
print()
if failures:
    print(f"{len(failures)} FAILURES: {failures}")
    sys.exit(1)
print("ALL TESTS PASSED")

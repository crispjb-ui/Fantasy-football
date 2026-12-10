"""Zero-dependency local web server (Python standard library only).

Serves the single-page UI from web/ and a JSON API under /api/*.
"""

import json
import mimetypes
import os
import re
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

from . import (analytics, config, db, data_sources, espn, league_history, mock,
               recommendations, sample_data, strategy, valuation)

WEB_ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")


# --- shared state assembly ---------------------------------------------------

def _valued_pool():
    cfg = db.get_config()
    cfg["league_money"] = sum(t.get("budget") or cfg["auction_budget"] for t in db.teams())
    cfg["top_price_cap"] = _top_price_cap(cfg)
    return valuation.compute_values(db.all_players(), cfg), cfg


def _top_price_cap(cfg):
    """Empirical ceiling on expected prices: across every imported draft, no
    auction sale (keepers excluded — formula prices) has beaten ~4% of league
    money. The elite-premium curve is quadratic and overshoots the single top
    player without this anchor. 110% of the best-ever share leaves headroom
    for a new record; None (no cap) until history is imported."""
    base_money = cfg["num_teams"] * cfg["auction_budget"]
    shares = {}
    for h in db.history():
        if not h.get("is_keeper"):
            s = h["season"]
            shares[s] = max(shares.get(s, 0), h["price"] / base_money)
    if not shares:
        return None
    return round(1.10 * max(shares.values()) * cfg.get("league_money", base_money), 1)


def _draft_state():
    pool, cfg = _valued_pool()
    state = valuation.draft_state(pool, db.picks(), db.teams(), cfg)
    return pool, cfg, state


def _espn_rosters_active():
    return db.meta_get("roster_source") == "espn" and bool(db.rosters())


def _my_roster_ids():
    """My current roster: the live ESPN sync when available, otherwise my
    auction picks with the waiver ledger applied."""
    mine = db.my_team_id()
    if _espn_rosters_active():
        return [r["player_id"] for r in db.rosters() if r["team_id"] == mine]
    ids = [p["player_id"] for p in db.picks() if p["team_id"] == mine]
    for tx in db.transactions():
        if tx["drop_id"] and tx["drop_id"] in ids:
            ids.remove(tx["drop_id"])
        if tx["add_id"]:
            ids.append(tx["add_id"])
    return ids


def _all_rostered_ids():
    if _espn_rosters_active():
        return {r["player_id"] for r in db.rosters()}
    ids = {p["player_id"] for p in db.picks()}
    for tx in db.transactions():
        if tx["add_id"]:
            ids.add(tx["add_id"])
        if tx["drop_id"]:
            ids.discard(tx["drop_id"])
    return ids


def _faab_state(cfg):
    """(my_spent, {team_name: left}) — ESPN's ledger when synced, else local."""
    mine = db.my_team_id()
    budget = cfg["faab_budget"]
    rivals = {}
    if _espn_rosters_active():
        spent_map = db.meta_get("espn_faab_spent", {})
        my_spent = int(spent_map.get(str(mine), 0))
        for t in db.teams():
            if t["id"] != mine:
                rivals[t["name"]] = budget - int(spent_map.get(str(t["id"]), 0))
        return my_spent, rivals
    return sum(t["faab"] for t in db.transactions()), rivals


# --- route handlers ------------------------------------------------------------

def api_state(q, body):
    cfg = db.get_config()
    picks = db.picks()
    return {
        "config": cfg,
        "teams": db.teams(),
        "my_team_id": db.my_team_id(),
        "num_players": len(db.all_players()),
        "num_picks": len([p for p in picks if not p["is_keeper"]]),
        "num_keepers": len([p for p in picks if p["is_keeper"]]),
        "last_refresh": db.meta_get("last_refresh"),
        "faab_spent": sum(t["faab"] for t in db.transactions()),
        "sheet": db.meta_get("sheet", {"url": "", "enabled": False}),
        "room": db.meta_get("room", {"url": "", "enabled": False}),
        "history_rows": len(db.history()),
        "mock_mode": bool(db.meta_get("mock_mode", False)),
        "team_aliases": db.meta_get("team_aliases", {}),
        "nfl_state": db.meta_get("nfl_state"),
        "briefing_unseen": len([i for i in db.meta_get("briefing", [])
                                if i["ts"] > db.meta_get("briefing_seen", 0)]),
        "consensus_sources": db.proj_source_names(),
        "espn": espn.public_settings(),
    }


def api_config(q, body):
    overrides = db.meta_get("config_overrides", {})
    for k in ("market_blend", "season", "faab_budget", "elite_premium", "auto_refresh"):
        if k in body:
            overrides[k] = body[k]
    db.meta_set("config_overrides", overrides)
    return {"ok": True, "config": db.get_config()}


# --- briefing (what changed since you last looked) -----------------------------

def _snapshot():
    return {p["id"]: {"injury": p.get("injury"), "points": p.get("points", 0),
                      "name": p["name"], "position": p["position"]}
            for p in db.all_players()}


def build_briefing(pre):
    """Diff the pool against a pre-refresh snapshot into alert items."""
    post = _snapshot()
    mine = set(_my_roster_ids())
    rostered = _all_rostered_ids()
    now = time.time()
    items = []
    for pid, cur in post.items():
        old = pre.get(pid)
        if not old:
            continue
        important = pid in mine
        oi, ci = old["injury"] or "", cur["injury"] or ""
        if ci != oi and (important or (ci in ("IR", "Out", "Doubtful") and old["points"] >= 110)):
            items.append({"ts": now, "kind": "injury", "mine": important,
                          "player": cur["name"], "position": cur["position"],
                          "detail": f"{oi or 'Healthy'} → {ci or 'Healthy'}"})
        dp = cur["points"] - old["points"]
        if old["points"] > 0 and abs(dp) >= (12 if important else 25):
            items.append({"ts": now, "kind": "projection", "mine": important,
                          "player": cur["name"], "position": cur["position"],
                          "detail": f"season projection {old['points']:.0f} → {cur['points']:.0f} ({dp:+.0f})"})
    adds = (db.meta_get("trending", {}) or {}).get("adds", {})
    hot = sorted(((c, pid) for pid, c in adds.items()
                  if pid not in rostered and pid in post and c >= 5000), reverse=True)[:3]
    for c, pid in hot:
        items.append({"ts": now, "kind": "trending", "mine": False,
                      "player": post[pid]["name"], "position": post[pid]["position"],
                      "detail": f"{c:,} Sleeper adds in 48h and still a free agent"})
    if items:
        db.meta_set("briefing", (items + db.meta_get("briefing", []))[:60])
    return items


def api_briefing(q, body):
    items = db.meta_get("briefing", [])
    seen = db.meta_get("briefing_seen", 0)
    return {"items": items[:30], "unseen": len([i for i in items if i["ts"] > seen])}


def api_briefing_seen(q, body):
    db.meta_set("briefing_seen", time.time())
    return {"ok": True}


# --- auto refresh ----------------------------------------------------------------

def should_auto_refresh():
    cfg = db.get_config()
    if not cfg.get("auto_refresh", True):
        return False
    lr = db.meta_get("last_refresh") or {}
    if lr.get("source") != "sleeper":     # never overwrite before first manual pull
        return False
    age = time.time() - (lr.get("ts") or 0)
    return age > cfg.get("auto_refresh_hours", 20) * 3600


def auto_refresh_once():
    """One background refresh pass; quiet on failure. Returns a summary."""
    if not should_auto_refresh():
        return {"skipped": True}
    cfg = db.get_config()
    pre = _snapshot()
    out = {"skipped": False, "ok": [], "errors": []}
    for name, fn in (
        ("sleeper", lambda: data_sources.fetch_sleeper(cfg["season"])),
        ("trending", data_sources.fetch_trending),
        ("fantasypros", data_sources.fetch_fantasypros_aav),
        ("espn_market", lambda: data_sources.fetch_espn_market(cfg["season"])),
        ("schedule", lambda: data_sources.fetch_schedule(cfg["season"])),
        ("state", data_sources.fetch_nfl_state),
    ):
        try:
            fn()
            out["ok"].append(name)
        except Exception as e:  # noqa: BLE001 — background best-effort
            out["errors"].append(f"{name}: {e}")
    week = (db.meta_get("nfl_state") or {}).get("week")
    if week and "sleeper" in out["ok"]:
        for name, fn in (("week_proj", lambda: data_sources.fetch_week_projections(cfg["season"], week)),
                         ("vegas", lambda: data_sources.fetch_vegas(week)),
                         ("usage", lambda: data_sources.fetch_week_stats(cfg["season"], max(1, week - 1)))):
            try:
                fn()
                out["ok"].append(name)
            except Exception as e:  # noqa: BLE001
                out["errors"].append(f"{name}: {e}")
    if out["ok"]:
        out["briefing"] = len(build_briefing(pre))
    return out


def api_teams(q, body):
    db.update_team(int(body["id"]), name=body.get("name"), is_me=body.get("is_me"),
                   budget=body.get("budget"))
    if "alias" in body:
        aliases = db.meta_get("team_aliases", {})
        aliases[str(int(body["id"]))] = (body["alias"] or "").strip()
        db.meta_set("team_aliases", aliases)
    return {"ok": True, "teams": db.teams(), "my_team_id": db.my_team_id()}


def api_sample(q, body):
    n = sample_data.load()
    return {"ok": True, "loaded": n, "note": "Sample 2026 pool loaded. Refresh from Sleeper for live data before your draft."}


def api_refresh(q, body):
    cfg = db.get_config()
    sources = body.get("sources") or ["sleeper", "trending", "fantasypros",
                                      "espn_market", "schedule", "state"]
    pre = _snapshot()
    results, ok_any = {}, False
    if "sleeper" in sources:
        try:
            n, warns = data_sources.fetch_sleeper(cfg["season"])
            results["sleeper"] = {"ok": True, "players": n, "warnings": warns}
            ok_any = True
            _purge_sample_players()
        except Exception as e:  # noqa: BLE001 — reported to the UI
            results["sleeper"] = {"ok": False, "error": str(e)}
    if "trending" in sources:
        try:
            adds, drops = data_sources.fetch_trending()
            results["trending"] = {"ok": True, "adds": len(adds), "drops": len(drops)}
            ok_any = True
        except Exception as e:  # noqa: BLE001
            results["trending"] = {"ok": False, "error": str(e)}
    if "fantasypros" in sources:
        try:
            n, nproj = data_sources.fetch_fantasypros_aav()
            results["fantasypros"] = {"ok": True, "matched": n, "projections": nproj}
            ok_any = True
        except Exception as e:  # noqa: BLE001
            results["fantasypros"] = {"ok": False, "error": str(e)}
    if "espn_market" in sources:
        try:
            nproj, nadp = data_sources.fetch_espn_market(cfg["season"])
            results["espn_market"] = {"ok": True, "projections": nproj, "adp": nadp}
            ok_any = True
        except Exception as e:  # noqa: BLE001
            results["espn_market"] = {"ok": False, "error": str(e)}
    if "schedule" in sources:
        try:
            n = data_sources.fetch_schedule(cfg["season"])
            results["schedule"] = {"ok": True, "byes": n}
            ok_any = True
        except Exception as e:  # noqa: BLE001
            results["schedule"] = {"ok": False, "error": str(e)}
    if "state" in sources:
        try:
            data_sources.fetch_nfl_state()
            results["state"] = {"ok": True, **(db.meta_get("nfl_state") or {})}
        except Exception as e:  # noqa: BLE001
            results["state"] = {"ok": False, "error": str(e)}
    new_alerts = build_briefing(pre) if ok_any else []
    return {"ok": ok_any, "results": results, "new_alerts": len(new_alerts)}


def _remap_sample_rosters():
    """ESPN rosters synced before the first Sleeper refresh were matched
    against the bundled sample pool, so their rows point at smpl:* ids.
    Re-point each at the real player with the same name+position before
    the sample rows are purged — otherwise the rosters reference deleted
    players, my team reads as empty and everyone shows up as a free agent."""
    rows = db.rosters()
    if not any(r["player_id"].startswith("smpl:") for r in rows):
        return 0
    conn = db.connect()
    real = {}
    for p in conn.execute("SELECT id, name, position FROM players "
                          "WHERE id NOT LIKE 'smpl:%'").fetchall():
        real.setdefault((data_sources.norm_name(p["name"]), p["position"]), p["id"])
    sample = {p["id"]: (data_sources.norm_name(p["name"]), p["position"])
              for p in conn.execute("SELECT id, name, position FROM players "
                                    "WHERE id LIKE 'smpl:%'").fetchall()}
    remapped, out = 0, []
    for r in rows:
        pid = r["player_id"]
        if pid in sample and sample[pid] in real:
            pid = real[sample[pid]]
            remapped += 1
        out.append((r["team_id"], pid))
    if remapped:
        db.replace_rosters(out)
    return remapped


def _purge_sample_players():
    _remap_sample_rosters()
    conn = db.connect()
    referenced = {p["player_id"] for p in db.picks()} | {
        x for tx in db.transactions() for x in (tx["add_id"], tx["drop_id"]) if x
    } | {r["player_id"] for r in db.rosters()}
    rows = conn.execute("SELECT id FROM players WHERE id LIKE 'smpl:%'").fetchall()
    for r in rows:
        if r["id"] not in referenced:
            conn.execute("DELETE FROM players WHERE id=?", (r["id"],))
    conn.execute("DELETE FROM proj_sources WHERE source='sample'")
    conn.commit()
    db.rebuild_consensus()


def api_import_csv(q, body):
    n = data_sources.import_csv(body["text"], body.get("kind", "projections"),
                                source=(body.get("source") or "csv").strip() or "csv")
    return {"ok": True, "imported": n, "consensus_sources": db.proj_source_names()}


def api_players(q, body):
    pool, cfg, state = _draft_state()
    picked = state["picked_ids"]
    query = (q.get("q", [""])[0] or "").strip()
    pos = (q.get("pos", [""])[0] or "").upper()
    only_avail = q.get("available", ["0"])[0] == "1"
    nq = data_sources.norm_name(query)
    out = []
    for p in pool:
        if pos and p["position"] != pos:
            continue
        drafted = p["id"] in picked
        if only_avail and drafted:
            continue
        if nq and nq not in data_sources.norm_name(p["name"]):
            continue
        out.append({**p, "drafted": drafted, "stats": None})
    return {"players": out[:300], "inflation": state["inflation"]}


def api_player(q, body):
    pid = q.get("id", [None])[0]
    pool, cfg, state = _draft_state()
    player = next((p for p in pool if p["id"] == pid), None)
    if not player:
        return {"error": "player not found"}
    mine = db.my_team_id()
    live = next((p for p in state["remaining"] if p["id"] == pid), None)
    advice = recommendations.bid_advice(live, state, mine, cfg) if live else None
    if advice:
        advice["alternatives"] = [_slim(a) for a in advice["alternatives"]]
        stash = next((s for s in recommendations.keeper_stash(state, mine, cfg, limit=25)
                      if s["player"]["id"] == pid), None)
        if stash:
            advice["stash"] = {"bid": stash["bid"], "keep_cost": stash["keep_cost"], "why": stash["why"]}
            advice["reasons"].append(
                f"KEEPER STASH: grab at ~${stash['bid']} — keepable next year at ${stash['keep_cost']}")
    pick = next((pk for pk in db.picks() if pk["player_id"] == pid), None)
    return {
        "player": player,
        "drafted": pick is not None,
        "pick": pick,
        "advice": advice,
    }


def api_draft(q, body):
    pool, cfg, state = _draft_state()
    mine = db.my_team_id()
    players_by_id = {p["id"]: p for p in pool}
    picks = [
        {**pk, "player": _slim(players_by_id.get(pk["player_id"]))}
        for pk in db.picks()
    ]
    teams = []
    for t in state["teams"]:
        teams.append({
            **{k: t[k] for k in ("id", "name", "is_me", "spent", "budget_left",
                                 "max_bid", "slots_left", "open_starters")},
            "roster": [{"slot": a["slot"], "player": _slim(a["player"])} for a in t["roster"]],
        })
    return {
        "teams": teams,
        "picks": picks[-30:],
        "inflation": state["inflation"],
        "remaining_money": state["remaining_money"],
        "remaining_slots": state["remaining_slots"],
        "budget_plan": recommendations.budget_plan(state, mine, cfg),
        "nominations": _slim_noms(recommendations.nomination_suggestions(state, mine, cfg)),
        "best_available": [_slim(p, fit=True) for p in recommendations.best_available(state, mine, cfg)],
        "targets": [
            {"player": _slim(t["player"]), "why": t["why"]}
            for t in recommendations.targets_now(state, mine, cfg)
        ],
        "game_plan": _slim_plan(recommendations.game_plan(state, mine, cfg)),
        "stash": [
            {"player": _slim(s["player"]), "bid": s["bid"],
             "keep_cost": s["keep_cost"], "why": s["why"]}
            for s in recommendations.keeper_stash(state, mine, cfg)
        ],
    }


def _slim_plan(plan):
    return {
        "posture": plan["posture"],
        "bench": plan["bench"],
        "slots": [
            {"slot": s["slot"], "alloc": s["alloc"], "targets": [_slim(t) for t in s["targets"]]}
            for s in plan["slots"]
        ],
    }


def _slim(p, fit=False):
    if not p:
        return None
    keys = ["id", "name", "position", "team", "points", "value", "adj_value",
            "market_value", "tier", "pos_rank", "overall_rank", "injury",
            "expected_price", "edge", "target_low", "target_high",
            "expected_live", "edge_live", "floor", "ceiling", "volatility", "bye"]
    if fit:
        keys.append("fit")
    return {k: p.get(k) for k in keys}


def _slim_noms(noms):
    return {
        "mode": noms["mode"],
        "note": noms["note"],
        "suggestions": [{"player": _slim(s["player"]), "why": s["why"]} for s in noms["suggestions"]],
    }


def api_pick(q, body):
    pid, team_id, price = body["player_id"], int(body["team_id"]), int(body["price"])
    if price < 1:
        return {"error": "price must be at least $1"}
    if any(pk["player_id"] == pid for pk in db.picks()):
        return {"error": "player already drafted"}
    pool, cfg, state = _draft_state()
    team = next(t for t in state["teams"] if t["id"] == team_id)
    if team["slots_left"] <= 0:
        return {"error": f"{team['name']} has no roster spots left"}
    if price > team["max_bid"]:
        return {"error": f"{team['name']} can only bid up to ${team['max_bid']}"}
    # Endgame roster guard: once open slots are only just enough to cover the
    # unfilled starting positions (FLEX excluded — spare RB/WR/TE covers it),
    # every remaining pick must fill one. No team leaves without a kicker.
    mins = {k: v for k, v in cfg["starters"].items() if k != "FLEX"}
    have = {}
    for p in team["players"]:
        have[p["position"]] = have.get(p["position"], 0) + 1
    needs = []
    for pos, n in mins.items():
        needs += [pos] * max(0, n - have.get(pos, 0))
    player = next((p for p in pool if p["id"] == pid), None)
    if player and player["position"] not in needs and len(needs) > team["slots_left"] - 1:
        return {"error": f"ROSTER STOP: {team['name']} has {team['slots_left']} slot(s) left "
                         f"but still needs {'/'.join(needs)} — this pick must fill one of those "
                         f"or the lineup can't start legally"}
    db.add_pick(pid, team_id, price, is_keeper=False)
    _maybe_backup()
    return {"ok": True}


def api_undo(q, body):
    pid = db.undo_last_pick()
    return {"ok": pid is not None, "undone_player_id": pid}


def api_pick_delete(q, body):
    db.remove_pick(int(body["pick_id"]))
    return {"ok": True}


def api_draft_reset(q, body):
    db.clear_picks(include_keepers=bool(body.get("include_keepers")))
    return {"ok": True}


def api_keeper(q, body):
    """Register a keeper: costs last year's price + the $15 surcharge."""
    cfg = db.get_config()
    pid, team_id = body["player_id"], int(body["team_id"])
    prev = int(body.get("prev_price", 0))
    price = int(body.get("price") or (prev + cfg["keeper_surcharge"]))
    player = db.get_player(pid)
    if not player:
        return {"error": "unknown player"}
    keepers = [pk for pk in db.picks() if pk["is_keeper"] and pk["team_id"] == team_id]
    if len(keepers) >= cfg["max_keepers_per_team"]:
        return {"error": f"team already has {cfg['max_keepers_per_team']} keepers"}
    kept_positions = {db.get_player(k["player_id"])["position"] for k in keepers}
    if player["position"] in kept_positions:
        return {"error": f"team already keeps a {player['position']} — max {cfg['max_keepers_per_position']} per position"}
    if any(pk["player_id"] == pid for pk in db.picks()):
        return {"error": "player already kept/drafted"}
    db.add_pick(pid, team_id, price, is_keeper=True)
    return {"ok": True, "price": price}


def api_history_import(q, body):
    cfg = db.get_config()
    season = int(body.get("season") or cfg["season"] - 1)
    n, skipped = strategy.import_history_csv(body["text"], season)
    return {"ok": True, "imported": n, "season": season, "skipped": skipped}


def api_standings_import(q, body):
    n = strategy.import_standings_csv(body["text"])
    return {"ok": True, "teams": n}


def api_strategy(q, body):
    pool, cfg, state = _draft_state()
    mine = db.my_team_id()
    me = next(t for t in state["teams"] if t["id"] == mine)
    advisor = strategy.keeper_advisor(pool, cfg)
    trades = strategy.trade_finder(advisor, cfg)
    bp = strategy.blueprint(state["remaining"], me["budget_left"], me["slots_left"], cfg)
    temperament = strategy.calibrate_premium(pool, cfg)

    def slim_cand(c):
        return {"player": _slim(c["player"]), "last_price": c["last_price"],
                "keeper_cost": c["keeper_cost"], "room_price": c.get("room_price"),
                "surplus": c["surplus"]}

    return {
        "temperament": temperament,
        "profiles": strategy.manager_profiles(),
        "roster_scrub": db.meta_get("roster_source") == "espn",
        "elite_premium": cfg.get("elite_premium", 0),
        "history_rows": len(db.history(cfg["season"] - 1)),
        "history_total": len(db.history()),
        "standings": db.meta_get("standings", {}),
        "teams": {str(t["id"]): t["name"] for t in db.teams()},
        "keepers": [
            {**a, "candidates": [slim_cand(c) for c in a["candidates"]],
             "recommended": [slim_cand(c) for c in a["recommended"]],
             "forfeited": [slim_cand(c) for c in a["forfeited"]]}
            for a in advisor
        ],
        "trades": {
            "note": trades["note"],
            "targets": [{**t, "player": _slim(t["player"])} for t in trades["targets"]],
            "shop": [{**s, "player": _slim(s["player"])} for s in trades["shop"]],
        },
        "blueprints": [
            {**b, "picks": [{**pk, "player": _slim(pk["player"])} for pk in b["picks"]]}
            for b in bp
        ],
    }


def api_sheet_config(q, body):
    cur = db.meta_get("sheet", {"url": "", "enabled": False})
    if "url" in body:
        cur["url"] = (body["url"] or "").strip()
    if "enabled" in body:
        cur["enabled"] = bool(body["enabled"])
    db.meta_set("sheet", cur)
    return {"ok": True, "sheet": cur}


def _reconcile_sales(sales, warnings):
    """Reconcile an external sale feed (Google Sheet or League Draft Room)
    into the pick log. The feed is source of truth for non-keeper picks:
    adds, price/team corrections, and removals all flow through."""
    pool = db.all_players()
    pidx = {}
    for p in pool:
        pidx[(data_sources.norm_name(p["name"]), p["position"])] = p
        pidx.setdefault(data_sources.norm_name(p["name"]), p)
    tidx = strategy._team_index()
    default_team = db.my_team_id()

    matched = {}
    for s in sales:
        key = (data_sources.norm_name(s["name"]), s["pos"]) if s.get("pos") else data_sources.norm_name(s["name"])
        player = pidx.get(key) or pidx.get(data_sources.norm_name(s["name"]))
        if player is None:
            # Deep sleeper the projections don't know: create a placeholder so
            # the dollars still count against budgets and inflation.
            pos = (s.get("pos") or "RB").upper()
            pid_new = f"ext:{data_sources.norm_name(s['name']).replace(' ', '-')}:{pos}"
            db.upsert_players([{"id": pid_new, "name": s["name"], "position": pos,
                                "points": 0.5}], source="external")
            player = db.get_player(pid_new)
            warnings.append(f"'{s['name']}' not in projections — created a placeholder ({pos}) so the $ still counts")
        team_id = strategy._match_team(s["team_raw"], tidx) if s.get("team_raw") else None
        if team_id is None:
            if s.get("team_raw"):
                warnings.append(f"unknown team '{s['team_raw']}' for {s['name']} — logged to your team")
            team_id = default_team
        matched[player["id"]] = {"team_id": team_id, "price": s["price"],
                                 "keeper": bool(s.get("keeper"))}

    existing = {pk["player_id"]: pk for pk in db.picks()}
    added = updated = removed = 0
    for pid, sale in matched.items():
        pk = existing.get(pid)
        if pk is None:
            db.add_pick(pid, sale["team_id"], sale["price"], is_keeper=sale["keeper"])
            added += 1
        elif not pk["is_keeper"] and (pk["price"] != sale["price"] or pk["team_id"] != sale["team_id"]):
            db.remove_pick(pk["id"])
            db.add_pick(pid, sale["team_id"], sale["price"], is_keeper=sale["keeper"])
            updated += 1
    if matched:
        for pid, pk in existing.items():
            if not pk["is_keeper"] and pid not in matched:
                db.remove_pick(pk["id"])
                removed += 1
    if added or updated:
        _maybe_backup()
    return {"ok": True, "added": added, "updated": updated, "removed": removed,
            "rows": len(sales), "warnings": warnings[:10]}


def api_sheet_sync(q, body):
    """Google Sheet live sync (legacy path — the League Draft Room replaces it)."""
    sheet = db.meta_get("sheet", {})
    url = body.get("url") or sheet.get("url")
    if not url:
        return {"error": "no sheet URL configured"}
    text = data_sources.fetch_sheet_csv(url)
    sales, warnings = data_sources.parse_sheet_sales(text)
    return _reconcile_sales(sales, warnings)


def api_room_config(q, body):
    cur = db.meta_get("room", {"url": "", "enabled": False})
    if "url" in body:
        cur["url"] = (body["url"] or "").strip()
    if "enabled" in body:
        cur["enabled"] = bool(body["enabled"])
        if cur["enabled"]:
            # one live feed at a time — the room supersedes the sheet
            sheet = db.meta_get("sheet", {"url": "", "enabled": False})
            sheet["enabled"] = False
            db.meta_set("sheet", sheet)
    db.meta_set("room", cur)
    return {"ok": True, "room": cur}


def api_room_sync(q, body):
    """Pull the League Draft Room's structured feed and reconcile."""
    room = db.meta_get("room", {})
    url = body.get("url") or room.get("url")
    if not url:
        return {"error": "no Draft Room URL configured"}
    sales_raw = data_sources.fetch_room_sales(url)
    sales = [{"name": s["player"], "pos": s.get("position"),
              "team_raw": s.get("team", ""), "price": int(s["price"]),
              "keeper": bool(s.get("keeper"))} for s in sales_raw]
    return _reconcile_sales(sales, [])


def api_espn_config(q, body):
    s = espn.save_settings(
        league_id=body.get("league_id"), espn_s2=body.get("espn_s2"),
        swid=body.get("swid"), my_espn_team_id=body.get("my_espn_team_id"),
        enabled=body.get("enabled"),
    )
    if body.get("roster_source") in ("espn", "draft"):
        db.meta_set("roster_source", body["roster_source"])
    return {"ok": True, "espn": {**s, "espn_s2": bool(s["espn_s2"]), "swid": bool(s["swid"])}}


def api_espn_sync(q, body):
    cfg = db.get_config()
    summary = espn.sync(cfg["season"])
    return {"ok": True, **summary}


def api_lineup(q, body):
    week = int(q.get("week", ["1"])[0])
    pool, cfg = _valued_pool()
    my_ids = set(_my_roster_ids())
    my_players = [p for p in pool if p["id"] in my_ids]
    rostered = _all_rostered_ids()
    available = [p for p in pool if p["id"] not in rostered]
    wk_proj = db.week_proj(week)
    result = recommendations.optimal_lineup(my_players, cfg, week, wk_proj)
    streams = recommendations.stream_candidates(available, cfg, week, wk_proj)

    # FA who out-projects my weakest starter at his position this week
    worst = {}
    for r in result["lineup"]:
        p = r["player"]
        if p and (p["position"] not in worst or p["wpts"] < worst[p["position"]]["wpts"]):
            worst[p["position"]] = p
    upgrades = []
    for p in available[:250]:
        st = worst.get(p["position"])
        if st is None:
            continue
        wpts, opp, src = recommendations.weekly_points(p, wk_proj, week)
        if wpts > st["wpts"] + 1.5:
            upgrades.append({"player": {**_slim(p), "wpts": wpts, "opp": opp},
                             "over": st["name"], "gain": round(wpts - st["wpts"], 1)})
    upgrades.sort(key=lambda u: -u["gain"])

    vegas = (db.meta_get("vegas", {}) or {}).get(str(week), {})

    def wslim(p):
        v = vegas.get(p.get("team") or "")
        return {**_slim(p), "wpts": p.get("wpts"), "opp": p.get("opp"),
                "wsrc": p.get("wsrc"), "bye": p.get("bye"), "injury": p.get("injury"),
                "implied": v["implied"] if v else None}

    horizon = []
    for wk in range(week, min(week + 4, 19)):
        byes = [p["name"] for p in my_players if p.get("bye") == wk]
        horizon.append({"week": wk, "byes": byes})

    return {
        "week": week,
        "has_weekly_data": bool(wk_proj),
        "has_vegas": bool(vegas),
        "horizon": horizon,
        "roster_source": "espn" if _espn_rosters_active() else "draft",
        "lineup": [{"slot": r["slot"], "player": wslim(r["player"]) if r["player"] else None}
                   for r in result["lineup"]],
        "bench": [wslim(p) for p in result["bench"]],
        "total": result["total"],
        "warnings": result["warnings"],
        "streams": {pos: [wslim(p) for p in cands] for pos, cands in streams.items()},
        # only meaningful on real matchup projections — season-pace comparisons
        # (preseason total / 17) told the user a D/ST beat one that just scored 17
        "fa_upgrades": upgrades[:6] if wk_proj else [],
    }


STREAM_ORDER = ("QB", "TE", "RB", "WR", "K", "DST")


def api_stream(q, body):
    """Best available players at one position for one week — the bye-week /
    streaming question: this week's matchup projection, Vegas implied total,
    recent actual points, season pace and add heat, side by side."""
    week = int(q.get("week", ["1"])[0])
    pos = (q.get("pos", [""])[0] or "").upper()
    pool, cfg = _valued_pool()
    rostered = _all_rostered_ids()
    my_ids = set(_my_roster_ids())
    my_players = [p for p in pool if p["id"] in my_ids]
    wk_proj = db.week_proj(week)
    vegas = (db.meta_get("vegas", {}) or {}).get(str(week), {})
    trending = (db.meta_get("trending", {"adds": {}}) or {}).get("adds", {})
    recent = db.recent_points(4)
    games = config.GAMES_PER_SEASON

    bye_needs = {}
    for p in my_players:
        if p.get("bye") == week:
            bye_needs.setdefault(p["position"], []).append(p["name"])
    # the streaming question is usually about NEXT week — surface where the byes are
    upcoming = {}
    for p in my_players:
        b = p.get("bye")
        if b and week < b <= week + 3:
            upcoming.setdefault(str(b), []).append(p["name"])
    if pos not in STREAM_ORDER:
        pos = next((x for x in STREAM_ORDER if x in bye_needs), "DST")

    def row(p):
        wpts, opp, src = recommendations.weekly_points(p, wk_proj, week)
        hist = [h["pts"] for h in recent.get(p["id"], [])][-3:]
        v = vegas.get(p.get("team") or "")
        return {**_slim(p), "wpts": wpts, "opp": opp, "wsrc": src,
                "implied": v["implied"] if v else None,
                "last3": hist, "avg3": round(sum(hist) / len(hist), 1) if hist else None,
                "season_avg": round(p["points"] / games, 1),
                "trending_adds": trending.get(p["id"], 0),
                "on_bye": p.get("bye") == week}

    mine = sorted((row(p) for p in my_players if p["position"] == pos),
                  key=lambda r: r["wpts"], reverse=True)
    cands = []
    for p in pool:
        if p["id"] in rostered or p["position"] != pos or p.get("bye") == week:
            continue
        if (p.get("injury") or "") in recommendations.OUT_STATUSES:
            continue
        cands.append(row(p))
    cands.sort(key=lambda r: (r["wpts"], r["avg3"] or 0.0), reverse=True)
    return {
        "week": week, "pos": pos,
        "has_weekly_data": bool(wk_proj), "has_vegas": bool(vegas), "has_recent": bool(recent),
        "bye_needs": bye_needs, "on_bye": bye_needs.get(pos, []),
        "upcoming_byes": dict(sorted(upcoming.items(), key=lambda kv: int(kv[0]))),
        "mine": mine, "candidates": cands[:12],
    }


# --- league record book (every week's score, every ESPN season) ------------------

def api_espn_history(q, body):
    """Pull matchup scores for a range of seasons. One bad season never aborts
    the rest — each gets its own ok/error entry."""
    cfg = db.get_config()
    first = int(body.get("from") or 2007)
    last = int(body.get("to") or cfg["season"])
    results = []
    for season in range(first, last + 1):
        try:
            results.append({"ok": True, **espn.fetch_season_matchups(season)})
        except Exception as e:  # noqa: BLE001 — reported per season to the UI
            results.append({"ok": False, "season": season, "error": str(e)})
    return {"ok": any(r["ok"] for r in results), "results": results,
            "seasons": db.matchup_seasons()}


def _rec_tag(r):
    return {"season": r["season"], "week": r["week"], "team": r["team"], "owner": r["owner"],
            "points": r["points"], "opp": r["opp"], "opp_owner": r["opp_owner"],
            "opp_points": r["opp_points"], "playoff": bool(r["playoff"]),
            "margin": round((r["points"] or 0) - (r["opp_points"] or 0), 1)}


def api_records(q, body):
    # head-to-head games only: a playoff-bye score has no opponent to hang a record on
    rows = [r for r in db.matchups_all() if r["points"] is not None and r["opp_team_id"] is not None]
    by_pts = sorted(rows, key=lambda r: r["points"])
    wins = [r for r in rows if r["points"] > (r["opp_points"] or 0)]
    losses = [r for r in rows if r["points"] < (r["opp_points"] or 0)]
    owners = {}
    for r in rows:
        k = r["owner"] or r["team"] or "?"
        o = owners.setdefault(k, {"owner": k, "weeks": 0, "total": 0.0, "best": None, "worst": None})
        o["weeks"] += 1
        o["total"] += r["points"]
        if o["best"] is None or r["points"] > o["best"]["points"]:
            o["best"] = _rec_tag(r)
        if o["worst"] is None or r["points"] < o["worst"]["points"]:
            o["worst"] = _rec_tag(r)
    owner_rows = sorted(owners.values(), key=lambda o: -o["best"]["points"])
    for o in owner_rows:
        o["avg"] = round(o["total"] / o["weeks"], 1)
        del o["total"]
    return {
        "seasons": db.matchup_seasons(),
        "team_weeks": len(rows),
        "highest": [_rec_tag(r) for r in by_pts[::-1][:10]],
        "lowest": [_rec_tag(r) for r in by_pts[:10]],
        "blowouts": [_rec_tag(r) for r in sorted(wins, key=lambda r: -(r["points"] - r["opp_points"]))[:5]],
        "closest": [_rec_tag(r) for r in sorted(wins, key=lambda r: r["points"] - r["opp_points"])[:5]],
        "best_loss": [_rec_tag(r) for r in sorted(losses, key=lambda r: -r["points"])[:5]],
        "worst_win": [_rec_tag(r) for r in sorted(wins, key=lambda r: r["points"])[:5]],
        "shootouts": [_rec_tag(r) for r in sorted(wins, key=lambda r: -(r["points"] + r["opp_points"]))[:5]],
        "owners": owner_rows,
    }


def api_median_titles(q, body):
    """What-if: every regular-season week the top half of the league also gets a win
    (league-median scoring); playoffs are re-seeded and replayed on the real scores."""
    managers = {}
    for rows in league_history.STANDINGS.values():
        for r in rows:
            managers[r["key"]] = r["manager"]
    return analytics.median_titles(
        db.matchups_all(), db.meta_get("matchup_settings") or {},
        league_history.CHAMPIONS, managers, db.get_config().get("playoff_teams", 4))


def api_week_refresh(q, body):
    cfg = db.get_config()
    week = int(body.get("week") or 1)
    n = data_sources.fetch_week_projections(cfg["season"], week)
    return {"ok": True, "week": week, "players": n}


def api_trade_eval(q, body):
    pool, cfg = _valued_pool()
    by_id = {p["id"]: p for p in pool}
    give, get = body.get("give") or [], body.get("get") or []
    result = strategy.evaluate_trade(by_id, _my_roster_ids(), give, get, cfg)
    result["give"] = [_slim(p) for p in result["give"]]
    result["get"] = [_slim(p) for p in result["get"]]
    week = (db.meta_get("nfl_state") or {}).get("week") or 1
    try:
        result["playoff_odds"] = analytics.trade_odds_delta(by_id, cfg, week, give, get)
    except Exception:  # noqa: BLE001 — odds are a bonus, never block the verdict
        result["playoff_odds"] = None
    return result


def api_trade_suggest(q, body):
    pool, cfg = _valued_pool()
    by_id = {p["id"]: p for p in pool}
    res = strategy.suggest_trades(by_id, cfg)
    return {
        "note": res["note"],
        "suggestions": [
            {**s, "get": _slim(s["get"]), "give": _slim(s["give"]),
             "give2": _slim(s["give2"]) if s.get("give2") else None}
            for s in res["suggestions"]
        ],
    }


def api_matchup(q, body):
    week = int(q.get("week", ["1"])[0])
    pool, cfg = _valued_pool()
    by_id = {p["id"]: p for p in pool}
    m = analytics.weekly_matchup(by_id, db.my_team_id(), week, cfg)
    odds = analytics.playoff_odds(by_id, cfg, week)
    names = {t["id"]: t["name"] for t in db.teams()}
    return {
        "matchup": m,
        "playoff_odds": (
            sorted(({"team": names.get(t, t), "odds": o, "me": t == db.my_team_id()}
                    for t, o in odds.items()), key=lambda x: -x["odds"])
            if odds else None),
    }


def api_vegas_refresh(q, body):
    n = data_sources.fetch_vegas(int(body.get("week") or 1))
    return {"ok": True, "teams": n}


def api_usage_refresh(q, body):
    cfg = db.get_config()
    week = int(body.get("week") or 1)
    n = data_sources.fetch_week_stats(cfg["season"], week)
    return {"ok": True, "week": week, "players": n}


def api_mock_config(q, body):
    db.meta_set("mock_mode", bool(body.get("enabled")))
    return {"ok": True, "enabled": bool(body.get("enabled"))}


def api_mock_nominate(q, body):
    pool, cfg, state = _draft_state()
    nom = mock.ai_nomination(state, db.my_team_id(), cfg)
    if nom is None:
        return {"error": "no rivals left to nominate"}
    return {"ok": True, "team": nom["team"], "player": _slim(nom["player"])}


def api_mock_resolve(q, body):
    pool, cfg, state = _draft_state()
    player = next((p for p in state["remaining"] if p["id"] == body.get("player_id")), None)
    if player is None:
        return {"error": "player not on the board"}
    result = mock.resolve_auction(state, db.my_team_id(), player, int(body.get("my_max") or 0), cfg)
    if not result.get("error"):
        db.meta_set("mock_done", True)
    return result if result.get("error") else {"ok": True, **result}


def api_season_archive(q, body):
    pool, cfg = _valued_pool()
    if not db.meta_get(f"preseason_{cfg['season']}"):
        analytics.take_preseason_snapshot(pool, cfg)
    n, standings = strategy.archive_season()
    return {"ok": True, "archived_picks": n, "standings_teams": standings,
            "note": "This season now feeds next year's keeper advisor, trade finder and temperament calibration."}


def api_snapshot(q, body):
    pool, cfg = _valued_pool()
    n = analytics.take_preseason_snapshot(pool, cfg)
    return {"ok": True, "players": n, "season": cfg["season"]}


def api_actuals_refresh(q, body):
    cfg = db.get_config()
    season = int(body.get("season") or cfg["season"])
    n = data_sources.fetch_season_actuals(season)
    return {"ok": True, "season": season, "players": n}


def api_scorecard(q, body):
    return analytics.scorecard(db.get_config())


def api_scorecard_weights(q, body):
    weights = body.get("weights") or {}
    db.meta_set("source_weights", {k: float(v) for k, v in weights.items()})
    n = db.rebuild_consensus()
    return {"ok": True, "weights": weights, "players_recomputed": n}


def api_checklist(q, body):
    cfg = db.get_config()
    lr = db.meta_get("last_refresh") or {}
    teams = db.teams()
    picks = db.picks()
    fresh = (time.time() - (lr.get("ts") or 0)) < 48 * 3600
    named = len([t for t in teams if not re.match(r"^Team \d+$", t["name"])])
    sheet = db.meta_get("sheet", {})
    items = [
        {"label": "Live data loaded (not the bundled sample)",
         "ok": lr.get("source") == "sleeper", "level": "required",
         "detail": f"current source: {lr.get('source') or 'none'}"},
        {"label": "Data refreshed in the last 48h",
         "ok": lr.get("source") == "sleeper" and fresh, "level": "required",
         "detail": "Data & Setup → Refresh everything"},
        {"label": "Player pool is full-size",
         "ok": len(db.all_players()) >= 300, "level": "required",
         "detail": f"{len(db.all_players())} players"},
        {"label": "Bye weeks / NFL schedule loaded",
         "ok": bool(db.meta_get("byes")), "level": "required",
         "detail": "part of Refresh everything"},
        {"label": "Market AAV loaded (FantasyPros or CSV)",
         "ok": any(p.get("market_aav") for p in db.all_players()), "level": "recommended",
         "detail": "improves blended values"},
        {"label": "All 10 teams named",
         "ok": named >= len(teams) - 1, "level": "recommended",
         "detail": f"{named}/{len(teams)} named"},
        {"label": "Keepers locked",
         "ok": any(p["is_keeper"] for p in picks), "level": "recommended",
         "detail": "Keepers tab — drives budgets & inflation"},
        {"label": "Last-year prices imported (temperament calibrated)",
         "ok": len(db.history()) > 0, "level": "recommended",
         "detail": "Strategy tab measures your room's elite premium"},
        {"label": "Live sale feed configured (Draft Room or Sheet)",
         "ok": bool((db.meta_get("room") or {}).get("url")) or bool(sheet.get("url")),
         "level": "recommended",
         "detail": "or plan on manual logging (still fast)"},
        {"label": "Mock draft rehearsed",
         "ok": bool(db.meta_get("mock_done")), "level": "recommended",
         "detail": "Draft Room → Practice mode"},
    ]
    required_ok = all(i["ok"] for i in items if i["level"] == "required")
    return {"items": items, "ready": required_ok}


# --- draft-night auto-backup ------------------------------------------------------

def _maybe_backup():
    picks = db.picks()
    if not picks or len(picks) % 10 != 0:
        return
    try:
        backup_dir = os.path.join(os.path.dirname(db.DB_PATH), "backups")
        os.makedirs(backup_dir, exist_ok=True)
        path = os.path.join(backup_dir, f"draft-backup-{len(picks):03d}-picks.json")
        with open(path, "w") as f:
            json.dump(api_export({}, {}), f)
    except OSError:
        pass  # a failed backup must never block a live draft


def api_export(q, body):
    return {
        "config": db.get_config(),
        "teams": db.teams(),
        "picks": db.picks(),
        "transactions": db.transactions(),
        "history": db.history(),
        "rosters": db.rosters(),
        "meta": {k: db.meta_get(k) for k in
                 ("standings", "byes", "playoff_sos", "espn_faab_spent", "roster_source")},
        "players": [{k: v for k, v in p.items() if k != "stats"} for p in db.all_players()],
    }


def api_waivers(q, body):
    week = int(q.get("week", ["1"])[0])
    pool, cfg = _valued_pool()
    rostered = _all_rostered_ids()
    my_ids = set(_my_roster_ids())
    my_players = [p for p in pool if p["id"] in my_ids]
    my_spent, rival_faab = _faab_state(cfg)
    faab_left = cfg["faab_budget"] - my_spent
    trending = db.meta_get("trending", {"adds": {}, "drops": {}})
    wk_proj = db.week_proj(week)
    recs = recommendations.waiver_recommendations(
        pool, my_players, rostered, faab_left, week, cfg, trending=trending["adds"],
        wk_proj=wk_proj,
    )
    # Bid shading: no point bidding far beyond what the richest rival can pay.
    top_rival = max(rival_faab.values()) if rival_faab else None
    if top_rival is not None:
        for r in recs:
            r["faab"]["high"] = max(r["faab"]["low"], min(r["faab"]["high"], top_rival + 1))
    sos = db.meta_get("playoff_sos", {})
    usage = db.usage_all()
    my_rb_teams = {p["team"]: p for p in my_players
                   if p["position"] == "RB" and p.get("team")}

    # Block bids: what does my closest playoff rival desperately need?
    records = db.meta_get("records", {})
    mine_id = db.my_team_id()
    rival_id, rival_name, rival_weak = None, None, {}
    if records and _espn_rosters_active():
        others = [(int(tid), r) for tid, r in records.items() if int(tid) != mine_id]
        if others:
            rival_id = max(others, key=lambda x: (x[1].get("wins", 0), x[1].get("pf", 0)))[0]
            rival_name = next((t["name"] for t in db.teams() if t["id"] == rival_id), None)
            rival_players = [p for p in pool if p["id"] in
                             {r["player_id"] for r in db.rosters() if r["team_id"] == rival_id}]
            by_pos = {}
            for p in rival_players:
                by_pos.setdefault(p["position"], []).append(p)
            for pos, group in by_pos.items():
                group.sort(key=lambda x: x["points"], reverse=True)
                n_start = cfg["starters"].get(pos, 1)
                rival_weak[pos] = group[n_start - 1]["points"] if len(group) >= n_start else 0
    for r in recs:
        pl = r["player"]
        s = sos.get(pl.get("team") or "")
        r["playoff_sos"] = s.get("label") if s else None
        trend = data_sources.usage_trend(usage.get(pl["id"], []))
        r["usage"] = trend
        if trend and trend["trend"] == "up":
            r["score"] = round(r["score"] + 3, 2)
        # Handcuff of one of MY RBs?
        mine_rb = my_rb_teams.get(pl.get("team"))
        if (pl["position"] == "RB" and mine_rb and
                pl["points"] < mine_rb["points"]):
            r["handcuff_for"] = mine_rb["name"]
            # ...and if that starter is out, this is his replacement, not a stash:
            # rank him with the starters and bid like the room will.
            if (mine_rb.get("injury") or "") in recommendations.OUT_STATUSES:
                r["fills_in_for"] = mine_rb["name"]
                r["score"] = round(r["score"] + 10, 2)
                lo = max(r["faab"]["low"], int(faab_left * 0.10))
                hi = max(r["faab"]["high"], int(faab_left * 0.25))
                if top_rival is not None:
                    hi = min(hi, top_rival + 1)
                r["faab"] = {"low": min(lo, faab_left), "high": min(max(hi, lo), faab_left)}
        # Block bid: my top rival would start this guy.
        if rival_id and pl["position"] in rival_weak and \
                pl["points"] > rival_weak[pl["position"]] + 12:
            r["block"] = f"{rival_name} would start him — consider a block bid"
    recs.sort(key=lambda x: -x["score"])

    # IR-eligible stashes: don't drop them, move them to IR for a free spot.
    # Drop candidates: in-season, this week's projection is the honest measure of who is
    # expendable — but relative to the position's replacement level, since a 7-point TE
    # is not more droppable than a 9-point kicker. Bye weeks fall back to season pace.
    # Never nominate someone whose drop leaves a required starting slot unfillable.
    games = config.GAMES_PER_SEASON

    def _drop_key(p):
        wpts, _, src = recommendations.weekly_points(p, wk_proj, week)
        this_wk = wpts if src == "weekly" else p["points"] / games
        return (this_wk - p.get("replacement_pts", 0) / games, p["points"] - p.get("replacement_pts", 0))

    # IR: ESPN's own designation gates its IR slot, so when ESPN is live it decides
    # eligibility. Sleeper's news-driven status can say Out while ESPN still shows Q —
    # those players are hurt but not IR-eligible yet, and must not be drop candidates.
    espn_live = _espn_rosters_active()
    espn_inj = {r["player_id"]: r.get("injury") for r in db.rosters()} if espn_live else {}

    def _ir_ok(p):
        # ESPN's explicit tag wins ('Active' included); with no ESPN tag on file,
        # fall back to Sleeper's status rather than assume healthy.
        status = espn_inj.get(p["id"]) if espn_live else None
        if status is None:
            status = p.get("injury")
        return (status or "") in ("IR", "Out", "PUP")

    ir_eligible = [p for p in my_players if _ir_ok(p)]
    ir_pending = [p for p in my_players if espn_live and not _ir_ok(p)
                  and (p.get("injury") or "") in recommendations.OUT_STATUSES]
    my_sorted = sorted(my_players, key=lambda p: p["points"], reverse=True)
    ir_ids = {p["id"] for p in ir_eligible} | {p["id"] for p in ir_pending}
    healthy = [p for p in my_players if p["id"] not in ir_ids]
    pos_count = {}
    for p in healthy:
        pos_count[p["position"]] = pos_count.get(p["position"], 0) + 1
    droppable = [p for p in healthy
                 if pos_count.get(p["position"], 0) > cfg["starters"].get(p["position"], 0)]
    drop_candidates = [
        {**_slim(p), "week_pts": round(
            recommendations.weekly_points(p, wk_proj, week)[0]
            if recommendations.weekly_points(p, wk_proj, week)[2] == "weekly" else p["points"] / games, 1)}
        for p in sorted(droppable, key=_drop_key)[:6]
    ]
    return {
        "faab_left": faab_left,
        "faab_budget": cfg["faab_budget"],
        "rival_faab": dict(sorted(rival_faab.items(), key=lambda kv: -kv[1])),
        "roster_source": "espn" if _espn_rosters_active() else "draft",
        "week": week,
        "ranking": "weekly" if wk_proj else "season",
        "recommendations": [
            {**r, "player": _slim(r["player"])} for r in recs
        ],
        "my_roster": [_slim(p) for p in my_sorted],
        "drop_candidates": drop_candidates,
        "ir_eligible": [{**_slim(p), "injury": (espn_inj.get(p["id"]) if espn_live else None) or p.get("injury")}
                        for p in ir_eligible],
        "ir_pending": [{**_slim(p), "injury": p.get("injury"), "espn_status": espn_inj.get(p["id"]) or "Active"}
                       for p in ir_pending],
        "trending_drops": trending.get("drops", {}),
        "transactions": [
            {**tx,
             "add": (db.get_player(tx["add_id"]) or {}).get("name") if tx["add_id"] else None,
             "drop": (db.get_player(tx["drop_id"]) or {}).get("name") if tx["drop_id"] else None}
            for tx in db.transactions()
        ],
    }


def api_transaction(q, body):
    cfg = db.get_config()
    faab = int(body.get("faab") or 0)
    spent = sum(t["faab"] for t in db.transactions())
    if faab > cfg["faab_budget"] - spent:
        return {"error": f"only ${cfg['faab_budget'] - spent} FAAB left"}
    db.add_transaction(int(body.get("week") or 0), body.get("add_id"),
                       body.get("drop_id"), faab, body.get("note", ""))
    return {"ok": True}


def api_transaction_delete(q, body):
    db.remove_transaction(int(body["id"]))
    return {"ok": True}


def api_history_load_bundled(q, body):
    """One click: import the bundled 2021-2025 auction results (keepers
    flagged for 2024-25). Needs team_aliases configured, like sheet sync."""
    loaded, skipped = strategy.load_bundled_drafts()
    if not loaded:
        raise RuntimeError("No seasons loaded — set the manager aliases in Data & Setup first")
    return {"ok": True, "loaded": loaded, "skipped": skipped}


def api_rosters_load_bundled(q, body):
    """One click: load the bundled 2025 season-ending rosters (keeper scrub
    fuel — ESPN returns empty rosters in the offseason)."""
    n, skipped = strategy.load_bundled_rosters()
    return {"ok": True, "rostered": n, "skipped": skipped}


def api_budgets_2026(q, body):
    """One click: apply the trade-ledger 2026 draft-dollar adjustments to
    per-team budgets ($500 base +/- BUDGET_2026 by alias)."""
    from . import trade_ledger
    cfg = db.get_config()
    strategy.ensure_unc_aliases()
    tidx = strategy._team_index()
    applied = {}
    for t in db.teams():
        alias = next((a for a, adj in trade_ledger.BUDGET_2026.items()
                      if strategy._match_team(a, tidx) == t["id"]), None)
        budget = cfg["auction_budget"] + (trade_ledger.BUDGET_2026.get(alias, 0) if alias else 0)
        db.update_team(t["id"], budget=budget)
        applied[t["name"]] = budget
    return {"ok": True, "budgets": applied}


def api_keepers_export(q, body):
    """Keeper picks for the Draft Room's one-click import: player, position,
    price, and the team's name + alias so the room can map franchises."""
    aliases = db.meta_get("team_aliases", {}) or {}
    teams = {t["id"]: t for t in db.teams()}
    out = []
    for pk in db.picks():
        if not pk["is_keeper"]:
            continue
        p = db.get_player(pk["player_id"])
        t = teams.get(pk["team_id"])
        out.append({
            "player": p["name"] if p else pk["player_id"],
            "position": p["position"] if p else None,
            "price": pk["price"],
            "team": t["name"] if t else None,
            "alias": (aliases.get(str(pk["team_id"])) or "").strip() or None,
        })
    return {"keepers": out}


def api_league_history(q, body):
    """Complete 2006-2025 league history bundled with the app (league_history.py):
    per-season final standings, champions (plaque-verified), and the all-time
    power ranking with its formula."""
    from . import trade_ledger
    return {
        "founded": league_history.FOUNDED,
        "formula": league_history.FORMULA,
        "standings": league_history.STANDINGS,
        "champions": league_history.CHAMPIONS,
        "all_time": league_history.ALL_TIME,
        "trades": trade_ledger.TRADES,
        "budget_2026": trade_ledger.BUDGET_2026,
    }


ROUTES = {
    ("GET", "/api/state"): api_state,
    ("POST", "/api/config"): api_config,
    ("POST", "/api/teams"): api_teams,
    ("POST", "/api/sample"): api_sample,
    ("POST", "/api/refresh"): api_refresh,
    ("POST", "/api/import_csv"): api_import_csv,
    ("GET", "/api/players"): api_players,
    ("GET", "/api/player"): api_player,
    ("GET", "/api/draft"): api_draft,
    ("POST", "/api/pick"): api_pick,
    ("POST", "/api/undo"): api_undo,
    ("POST", "/api/pick/delete"): api_pick_delete,
    ("POST", "/api/draft/reset"): api_draft_reset,
    ("POST", "/api/keeper"): api_keeper,
    ("POST", "/api/history/import"): api_history_import,
    ("POST", "/api/history/load_bundled"): api_history_load_bundled,
    ("POST", "/api/rosters/load_bundled"): api_rosters_load_bundled,
    ("POST", "/api/budgets_2026"): api_budgets_2026,
    ("POST", "/api/standings/import"): api_standings_import,
    ("GET", "/api/strategy"): api_strategy,
    ("POST", "/api/sheet/config"): api_sheet_config,
    ("POST", "/api/sheet/sync"): api_sheet_sync,
    ("POST", "/api/room/config"): api_room_config,
    ("POST", "/api/room/sync"): api_room_sync,
    ("POST", "/api/espn/config"): api_espn_config,
    ("POST", "/api/espn/sync"): api_espn_sync,
    ("POST", "/api/espn/history"): api_espn_history,
    ("GET", "/api/records"): api_records,
    ("GET", "/api/median_titles"): api_median_titles,
    ("GET", "/api/lineup"): api_lineup,
    ("GET", "/api/stream"): api_stream,
    ("POST", "/api/week/refresh"): api_week_refresh,
    ("POST", "/api/trade/eval"): api_trade_eval,
    ("GET", "/api/trade/suggest"): api_trade_suggest,
    ("GET", "/api/matchup"): api_matchup,
    ("POST", "/api/vegas/refresh"): api_vegas_refresh,
    ("POST", "/api/usage/refresh"): api_usage_refresh,
    ("GET", "/api/briefing"): api_briefing,
    ("POST", "/api/briefing/seen"): api_briefing_seen,
    ("POST", "/api/mock/config"): api_mock_config,
    ("POST", "/api/mock/nominate"): api_mock_nominate,
    ("POST", "/api/mock/resolve"): api_mock_resolve,
    ("POST", "/api/season/archive"): api_season_archive,
    ("POST", "/api/snapshot"): api_snapshot,
    ("POST", "/api/actuals/refresh"): api_actuals_refresh,
    ("GET", "/api/scorecard"): api_scorecard,
    ("POST", "/api/scorecard/weights"): api_scorecard_weights,
    ("GET", "/api/checklist"): api_checklist,
    ("GET", "/api/export"): api_export,
    ("GET", "/api/waivers"): api_waivers,
    ("GET", "/api/league_history"): api_league_history,
    ("GET", "/api/keepers/export"): api_keepers_export,
    ("POST", "/api/transaction"): api_transaction,
    ("POST", "/api/transaction/delete"): api_transaction_delete,
}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # quiet console
        pass

    def _json(self, obj, status=200):
        payload = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def _handle(self, method):
        parsed = urlparse(self.path)
        route = ROUTES.get((method, parsed.path))
        if route:
            body = {}
            if method == "POST":
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    try:
                        body = json.loads(self.rfile.read(length))
                    except json.JSONDecodeError:
                        return self._json({"error": "invalid JSON body"}, 400)
            try:
                result = route(parse_qs(parsed.query), body)
            except Exception as e:  # noqa: BLE001 — surface to the UI
                traceback.print_exc()
                return self._json({"error": str(e)}, 500)
            status = 400 if isinstance(result, dict) and result.get("error") else 200
            return self._json(result, status)
        if method == "GET":
            return self._static(parsed.path)
        return self._json({"error": "not found"}, 404)

    def _static(self, path):
        if path == "/":
            path = "/index.html"
        safe = os.path.normpath(path).lstrip("/\\")
        full = os.path.join(WEB_ROOT, safe)
        if not full.startswith(WEB_ROOT) or not os.path.isfile(full):
            return self._json({"error": "not found"}, 404)
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        with open(full, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")


def serve(host="127.0.0.1", port=8175):
    server = ThreadingHTTPServer((host, port), Handler)
    return server

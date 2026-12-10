"""Win probability and playoff odds.

Weekly: my optimal lineup vs my opponent's (rosters + matchup schedule from
the ESPN sync), each starter treated as N(proj, cv*proj) -> normal-diff win
probability, plus variance-tilt pivots (favor ceiling as underdog, floor as
favorite). Season: Monte Carlo over the remaining fantasy schedule.
"""

import math
import random

from . import db, recommendations


def _weekly_sigma(player, cfg):
    cv = cfg.get("pos_weekly_cv", {}).get(player["position"], 0.5)
    return max(2.0, cv * max(0.0, player.get("wpts", 0)))


def _phi(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def _team_players(pool_by_id, team_id):
    return [pool_by_id[r["player_id"]] for r in db.rosters()
            if r["team_id"] == team_id and r["player_id"] in pool_by_id]


def weekly_matchup(pool_by_id, my_id, week, cfg):
    """My matchup this week: both optimal lineups, win probability, pivots."""
    sched = db.meta_get("league_schedule", {}).get(str(week), [])
    opp_id = None
    for h, a in sched:
        if h == my_id:
            opp_id = a
        elif a == my_id:
            opp_id = h
    if opp_id is None or not db.rosters():
        return None

    wk_proj = db.week_proj(week)
    mine = _team_players(pool_by_id, my_id)
    theirs = _team_players(pool_by_id, opp_id)
    if not mine or not theirs:
        return None
    my_l = recommendations.optimal_lineup(mine, cfg, week, wk_proj)
    op_l = recommendations.optimal_lineup(theirs, cfg, week, wk_proj)

    def team_var(res):
        return sum(_weekly_sigma(r["player"], cfg) ** 2
                   for r in res["lineup"] if r["player"])
    diff = my_l["total"] - op_l["total"]
    sd = math.sqrt(team_var(my_l) + team_var(op_l)) or 1.0
    win_prob = _phi(diff / sd)

    opp_name = next((t["name"] for t in db.teams() if t["id"] == opp_id), f"Team {opp_id}")
    return {
        "week": week,
        "opponent": opp_name,
        "my_total": my_l["total"],
        "opp_total": op_l["total"],
        "win_prob": round(win_prob, 3),
        "pivots": _variance_pivots(my_l, win_prob, cfg),
        "opp_lineup": [{"slot": r["slot"],
                        "name": r["player"]["name"] if r["player"] else None,
                        "wpts": r["player"]["wpts"] if r["player"] else 0}
                       for r in op_l["lineup"]],
    }


def _variance_pivots(my_l, win_prob, cfg):
    """Near-tie start/sit calls tilted by game script: as an underdog swap in
    ceiling, as a favorite protect the floor."""
    if 0.42 <= win_prob <= 0.58:
        return []
    underdog = win_prob < 0.42
    wcv = cfg.get("pos_weekly_cv", {})
    pivots = []
    for row in my_l["lineup"]:
        st = row["player"]
        if not st:
            continue
        for b in my_l["bench"]:
            if b["position"] != st["position"] or b["wpts"] <= 0:
                continue
            if abs(b["wpts"] - st["wpts"]) > 2.0:      # only near-ties
                continue
            st_cv, b_cv = wcv.get(st["position"], .5) * (1 + (st.get("volatility") or 0)), \
                wcv.get(b["position"], .5) * (1 + (b.get("volatility") or 0))
            if underdog and b_cv > st_cv * 1.05:
                pivots.append({"in": b["name"], "out": st["name"], "slot": row["slot"],
                               "why": f"underdog ({win_prob * 100:.0f}% to win) — {b['name']} carries more ceiling at similar projection"})
            elif not underdog and b_cv < st_cv * 0.95:
                pivots.append({"in": b["name"], "out": st["name"], "slot": row["slot"],
                               "why": f"favorite ({win_prob * 100:.0f}% to win) — {b['name']} is the safer floor at similar projection"})
    return pivots[:3]


# --- season-end scorecard (model accountability) -----------------------------

def take_preseason_snapshot(pool, cfg):
    """Freeze projections/values/per-source points so the season-end
    scorecard has something to grade. Idempotent per season."""
    sources = {}
    for r in db.connect().execute("SELECT source, player_id, points FROM proj_sources"):
        sources.setdefault(r["player_id"], {})[r["source"]] = r["points"]
    snap = {
        p["id"]: {"points": p["points"], "value": p.get("value", 0),
                  "name": p["name"], "position": p["position"],
                  "sources": sources.get(p["id"], {})}
        for p in pool if p.get("points", 0) > 0
    }
    db.meta_set(f"preseason_{cfg['season']}", snap)
    return len(snap)


def scorecard(cfg):
    """Grade the model against actual results: source accuracy (with
    suggested consensus weights), projection hit-rate, steals/busts, and
    price efficiency from the draft."""
    season = cfg["season"]
    snap = db.meta_get(f"preseason_{season}")
    act = db.actuals(season)
    if not snap:
        return {"ready": False, "why": "No preseason snapshot — take one before the season (or archive the season, which snapshots automatically)."}
    if not act:
        return {"ready": False, "why": "No actual results yet — fetch season actuals first."}

    # Per-source accuracy on players that mattered (either side >= 60 pts).
    src_err = {}
    for pid, s in snap.items():
        a = act.get(pid)
        if a is None or max(a, s["points"]) < 60:
            continue
        for src, proj in s["sources"].items():
            src_err.setdefault(src, []).append(abs(proj - a))
    sources = []
    for src, errs in src_err.items():
        sources.append({"source": src, "mae": round(sum(errs) / len(errs), 1), "n": len(errs)})
    sources.sort(key=lambda x: x["mae"])
    raw_w = {s["source"]: 1.0 / (s["mae"] ** 1.5) for s in sources if s["mae"] > 0}
    mean_w = (sum(raw_w.values()) / len(raw_w)) if raw_w else 1.0
    suggested_weights = {k: round(v / mean_w, 2) for k, v in raw_w.items()}

    # Hit rate: preseason top-24 by projected points vs actual top-24 scorers
    # (both raw points, so positions compare like-for-like).
    pre_top = {pid for pid, _ in sorted(snap.items(), key=lambda kv: -kv[1]["points"])[:24]}
    act_top = set(list(pid for pid, _ in sorted(act.items(), key=lambda kv: -kv[1]) if pid in snap)[:24])
    hit_rate = round(len(pre_top & act_top) / 24 * 100)

    # Steals & busts by projection error.
    diffs = []
    for pid, s in snap.items():
        a = act.get(pid)
        if a is None or max(a, s["points"]) < 80:
            continue
        diffs.append({"name": s["name"], "position": s["position"],
                      "projected": s["points"], "actual": round(a, 1),
                      "diff": round(a - s["points"], 1)})
    diffs.sort(key=lambda d: -d["diff"])
    steals, busts = diffs[:5], sorted(diffs[-5:], key=lambda d: d["diff"])

    # Price efficiency from the archived draft.
    buys = []
    for h in db.history(season):
        a = act.get(h["player_id"]) if h["player_id"] else None
        if a is None or h["price"] < 5:
            continue
        buys.append({"name": h["player_name"], "team_id": h["team_id"],
                     "price": h["price"], "actual": round(a, 1),
                     "pts_per_dollar": round(a / h["price"], 1)})
    buys.sort(key=lambda b: -b["pts_per_dollar"])
    return {
        "ready": True, "season": season,
        "sources": sources, "suggested_weights": suggested_weights,
        "current_weights": db.meta_get("source_weights", {}),
        "top24_hit_rate": hit_rate,
        "steals": steals, "busts": busts,
        "best_buys": buys[:5], "worst_buys": buys[-5:][::-1] if buys else [],
        "graded_players": len(diffs),
    }


# --- playoff odds ---------------------------------------------------------------

def _team_strength(pool_by_id, cfg):
    """Weekly expected starter points per team from current rosters."""
    from .strategy import _starter_points, _league_rosters
    strengths = {}
    for tid, pids in _league_rosters(db.my_team_id()).items():
        players = [pool_by_id[i] for i in pids if i in pool_by_id]
        strengths[tid] = _starter_points(players, cfg) / 17.0 if players else 0.0
    return strengths


def playoff_odds(pool_by_id, cfg, current_week, sims=1500, seed=7,
                 strength_override=None):
    """Monte Carlo the rest of the fantasy regular season. Returns
    {team_id: odds}. Uses ESPN records + matchup schedule when synced,
    else a placeholder round-robin."""
    teams = [t["id"] for t in db.teams()]
    strengths = strength_override or _team_strength(pool_by_id, cfg)
    if not any(strengths.values()):
        return None
    records = db.meta_get("records", {})
    sched = db.meta_get("league_schedule", {})
    reg_weeks = cfg.get("regular_season_weeks", 14)
    spots = cfg.get("playoff_teams", 4)
    remaining = []
    for wk in range(max(1, current_week), reg_weeks + 1):
        games = sched.get(str(wk))
        if not games:                    # placeholder round-robin
            rot = teams[wk % len(teams):] + teams[: wk % len(teams)]
            games = [[rot[i], rot[len(rot) - 1 - i]] for i in range(len(rot) // 2)]
        remaining.append(games)

    sigma = 22.0                          # weekly team-total sd
    rng = random.Random(seed)
    made = {t: 0 for t in teams}
    base_wins = {t: (records.get(str(t)) or {}).get("wins", 0) for t in teams}
    base_pf = {t: (records.get(str(t)) or {}).get("pf", 0) for t in teams}
    for _ in range(sims):
        wins = dict(base_wins)
        pf = dict(base_pf)
        for games in remaining:
            for h, a in games:
                hs = strengths.get(h, 0) + rng.gauss(0, sigma)
                as_ = strengths.get(a, 0) + rng.gauss(0, sigma)
                pf[h] += hs
                pf[a] += as_
                wins[h if hs >= as_ else a] += 1
        ranked = sorted(teams, key=lambda t: (wins[t], pf[t]), reverse=True)
        for t in ranked[:spots]:
            made[t] += 1
    return {t: round(made[t] / sims, 3) for t in teams}


def trade_odds_delta(pool_by_id, cfg, current_week, give_ids, get_ids, sims=600):
    """Playoff-odds swing for me if a trade goes through."""
    my_id = db.my_team_id()
    base_strengths = _team_strength(pool_by_id, cfg)
    if not base_strengths.get(my_id):
        return None
    before = playoff_odds(pool_by_id, cfg, current_week, sims=sims,
                          strength_override=base_strengths)
    from .strategy import _starter_points, _league_rosters
    my_ids = set(_league_rosters(my_id).get(my_id, []))
    new_ids = (my_ids - set(give_ids)) | set(get_ids)
    players = [pool_by_id[i] for i in new_ids if i in pool_by_id]
    after_strengths = dict(base_strengths)
    after_strengths[my_id] = _starter_points(players, cfg) / 17.0
    after = playoff_odds(pool_by_id, cfg, current_week, sims=sims,
                         strength_override=after_strengths)
    if not (before and after):
        return None
    return {"before": before.get(my_id), "after": after.get(my_id),
            "delta": round(after.get(my_id, 0) - before.get(my_id, 0), 3)}


# --- what-if: league-median scoring ------------------------------------------------
# Every regular-season week each team plays its real opponent AND the league median:
# score above the median = an extra win, below = an extra loss. Seeds come from the
# combined record (points-for breaks ties), then the bracket is replayed with the
# scores each team really put up in the playoff weeks.

def _bracket_order(size):
    order = [1, 2]
    while len(order) < size:
        n = len(order) * 2
        order = [x for s in order for x in (s, n + 1 - s)]
    return order


def _play_bracket(seeds, weeks, score, name=str):
    """seeds: team ids best-first; weeks: playoff weeks in order; score(week, team)
    -> points or None. Returns (champion, runner_up, problem). Top seeds get the
    byes when the field isn't a power of two; a tie goes to the better seed."""
    if not seeds:
        return None, None, "no teams"
    size = 1
    while size < len(seeds):
        size *= 2
    slots = [seeds[s - 1] if s <= len(seeds) else None for s in _bracket_order(size)]
    rank = {t: i for i, t in enumerate(seeds)}
    runner_up, rnd = None, 0
    while len(slots) > 1:
        if rnd >= len(weeks):
            return None, None, "playoffs not finished"
        nxt = []
        for a, b in zip(slots[::2], slots[1::2]):
            if a is None or b is None:
                nxt.append(a if b is None else b)
                continue
            sa, sb = score(weeks[rnd], a), score(weeks[rnd], b)
            if sa is None or sb is None:
                missing = " and ".join(name(t) for t, v in ((a, sa), (b, sb)) if v is None)
                return None, None, f"no week-{weeks[rnd]} score on file for {missing}"
            win = a if (sa > sb or (sa == sb and rank[a] < rank[b])) else b
            nxt.append(win)
            runner_up = b if win == a else a
        slots, rnd = nxt, rnd + 1
    return slots[0], runner_up, None


def _bracket_outcomes(seeds, weeks, score, cap=64):
    """Every way the bracket can finish. A game with both scores on file has one
    winner; a game where a score was never recorded is followed both ways, with the
    condition noted. Returns (outcomes, problem); an outcome is
    {champion, runner_up, ifs: [{week, winner, loser, missing: [team], known}]}."""
    if not seeds:
        return [], "no teams"
    size = 1
    while size < len(seeds):
        size *= 2
    start = [seeds[s - 1] if s <= len(seeds) else None for s in _bracket_order(size)]
    rank = {t: i for i, t in enumerate(seeds)}
    outcomes = []

    def play(slots, rnd, ifs, loser):
        if len(slots) == 1:
            outcomes.append({"champion": slots[0], "runner_up": loser, "ifs": ifs})
            return None
        if rnd >= len(weeks):
            return "playoffs not finished"
        pairs = list(zip(slots[::2], slots[1::2]))

        def game(i, nxt, ifs, loser):
            if len(outcomes) >= cap:
                return None
            if i == len(pairs):
                return play(nxt, rnd + 1, ifs, loser)
            a, b = pairs[i]
            if a is None or b is None:
                return game(i + 1, nxt + [a if b is None else b], ifs, loser)
            sa, sb = score(weeks[rnd], a), score(weeks[rnd], b)
            if sa is not None and sb is not None:
                win = a if (sa > sb or (sa == sb and rank[a] < rank[b])) else b
                return game(i + 1, nxt + [win], ifs, b if win == a else a)
            err = None
            for win, lose in ((a, b), (b, a)):
                cond = {"week": weeks[rnd], "winner": win, "loser": lose,
                        "missing": [t for t, v in ((a, sa), (b, sb)) if v is None],
                        "known": sa if sa is not None else sb}
                err = game(i + 1, nxt + [win], ifs + [cond], lose) or err
            return err

        return game(0, [], ifs, loser)

    problem = play(start, 0, [], None)
    return outcomes, problem


def _season_table(reg_rows):
    """Per team: head-to-head and vs-median W/L/T plus points-for."""
    by_week, table = {}, {}
    for r in reg_rows:
        by_week.setdefault(r["week"], []).append(r)
    for wk in sorted(by_week):
        pts = sorted(r["points"] for r in by_week[wk])
        n = len(pts)
        med = pts[n // 2] if n % 2 else (pts[n // 2 - 1] + pts[n // 2]) / 2
        for r in by_week[wk]:
            t = table.setdefault(r["team_id"], {"team_id": r["team_id"], "pf": 0.0,
                                                "h": [0, 0, 0], "m": [0, 0, 0]})
            t["team"], t["owner"] = r["team"], r["owner"]
            t["pf"] += r["points"]
            if r["opp_points"] is not None:
                t["h"][0 if r["points"] > r["opp_points"] else 1 if r["points"] < r["opp_points"] else 2] += 1
            t["m"][0 if r["points"] > med else 1 if r["points"] < med else 2] += 1
    return table


def _pct(w, l, t):
    g = w + l + t
    return (w + 0.5 * t) / g if g else 0.0


def _rec(w, l, t):
    return f"{w}-{l}" + (f"-{t}" if t else "")


def _manager_label(owner, managers):
    """Fold an ESPN owner name onto the league-history manager (full name, last
    name, or history key as a whole word); otherwise keep the ESPN name."""
    words = set((owner or "").lower().replace(".", " ").split())
    for key, full in managers.items():
        fw = full.lower().split()
        if (owner or "").lower() == full.lower() or (fw and fw[-1] in words) or key.lower() in words:
            return full
    return owner or "?"


def median_titles(rows, settings, champions, managers, default_playoff_teams=4):
    champ_by_year = {c["year"]: c for c in champions}
    seasons = {}
    for r in rows:
        if r["points"] is not None:
            seasons.setdefault(r["season"], []).append(r)
    out, tally = [], {}

    def bump(label, field, season):
        t = tally.setdefault(label, {"manager": label, "actual": [], "median": [],
                                     "playoffs_actual": 0, "playoffs_median": 0})
        if isinstance(t[field], list):
            t[field].append(season)
        else:
            t[field] += 1

    for season in sorted(seasons):
        fmt = settings.get(str(season)) or {}
        srows = seasons[season]
        reg = [r for r in srows if not r["playoff"]]
        post = [r for r in srows if r["playoff"]]
        table = _season_table(reg)
        spots = min(int(fmt.get("playoff_teams") or default_playoff_teams), len(table))
        weeks = sorted({r["week"] for r in post})
        scores = {(r["week"], r["team_id"]): r["points"] for r in post}
        score = lambda wk, tid: scores.get((wk, tid))  # noqa: E731
        lab = lambda tid: _manager_label(table[tid]["owner"] or table[tid]["team"], managers)  # noqa: E731

        actual_order = sorted(table.values(), key=lambda t: (-_pct(*t["h"]), -t["pf"]))
        median_order = sorted(table.values(), key=lambda t: (
            -_pct(*[a + b for a, b in zip(t["h"], t["m"])]), -t["pf"]))
        a_seeds = [t["team_id"] for t in actual_order[:spots]]
        m_seeds = [t["team_id"] for t in median_order[:spots]]
        row = {"season": season, "teams": len(table), "playoff_teams": spots,
               "format_from_espn": bool(fmt.get("playoff_teams")),
               "reg_weeks": max((r["week"] for r in reg), default=0)}

        def seed_rows(order, combined):
            return [{"seed": i + 1, "team": t["team"], "manager": lab(t["team_id"]),
                     "rec": _rec(*t["h"]), "median_rec": _rec(*t["m"]),
                     "combined": _rec(*[a + b for a, b in zip(t["h"], t["m"])]) if combined else None,
                     "pf": round(t["pf"], 1)} for i, t in enumerate(order[:spots])]

        row["actual_seeds"], row["median_seeds"] = seed_rows(actual_order, False), seed_rows(median_order, True)
        # every team, median order: "top_half" is the count of weeks scored above the league median
        row["standings"] = [{"team": t["team"], "manager": lab(t["team_id"]), "rec": _rec(*t["h"]),
                             "top_half": t["m"][0], "bottom_half": t["m"][1], "median_rec": _rec(*t["m"]),
                             "combined": _rec(*[a + b for a, b in zip(t["h"], t["m"])]),
                             "pf": round(t["pf"], 1),
                             "actual_rank": actual_order.index(t) + 1} for t in median_order]
        row["gets_in"] = [lab(t) for t in m_seeds if t not in a_seeds]
        row["drops_out"] = [lab(t) for t in a_seeds if t not in m_seeds]

        outcomes, problem = _bracket_outcomes(m_seeds, weeks, score)
        a_champ, _, a_problem = _play_bracket(a_seeds, weeks, score) if spots else (None, None, "no teams")
        hist = champ_by_year.get(season)
        if problem or not weeks or not outcomes:
            row.update({"resolved": False, "note": problem or "playoffs not finished"})
            out.append(row)
            continue
        champs = {o["champion"] for o in outcomes}
        idle = sorted({(c["week"], t) for o in outcomes for c in o["ifs"] for t in c["missing"]})
        if len(champs) > 1:
            # A team that really sat idle (a bye, or eliminated with no consolation game)
            # has to play here, and ESPN recorded no score for an idle team that year.
            # Don't invent one: say who wins under each result and how likely each is.
            reg_pts = {}
            for r in reg:
                reg_pts.setdefault(r["team_id"], []).append(r["points"])

            def cond(c):
                """(plain-language condition, how often it happened in the regular season)"""
                if len(c["missing"]) == 2 or c["known"] is None:
                    return (f"{lab(c['winner'])} beats {lab(c['loser'])} in week {c['week']} "
                            "(no score for either)"), 0.5
                m = c["missing"][0]
                pts = reg_pts.get(m, [])
                over = sum(1 for p in pts if p > c["known"])
                n = len(pts) or 1
                if c["winner"] == m:
                    return (f"{lab(m)} tops {c['known']:g} in week {c['week']} "
                            f"(did it in {over} of {len(pts)} regular-season weeks)"), over / n
                return (f"{lab(m)} scores {c['known']:g} or less in week {c['week']} "
                        f"({len(pts) - over} of {len(pts)} weeks)"), (n - over) / n

            branches, chance = [], {}
            for o in outcomes:
                parts = [cond(c) for c in o["ifs"]]
                pr = 1.0
                for _, f in parts:
                    pr *= f
                name = lab(o["champion"])
                branches.append({"champion": name, "if": " and ".join(t for t, _ in parts), "chance": round(pr, 3)})
                chance[name] = chance.get(name, 0.0) + pr
            # Each branch is weighted by how often that team cleared the bar in its own
            # regular season, treating the unrecorded games as independent. A guide, not a result.
            odds = sorted(({"champion": k, "chance": round(v, 3)} for k, v in chance.items()),
                          key=lambda x: -x["chance"])
            fav = odds[0]["champion"]
            others = "; or ".join(f"{b['champion']} if {b['if']}" for b in branches if b["champion"] != fav)
            row.update({"resolved": False, "depends": branches, "odds": odds,
                        "actual_champion": hist["manager"] if hist else None,
                        "idle": [{"week": w, "manager": lab(t)} for w, t in idle],
                        "note": ("ESPN recorded no score for "
                                 + " or ".join(f"{lab(t)} in week {w}" for w, t in idle)
                                 + f" (idle those weeks). {others}; otherwise {fav}.")})
            out.append(row)
            continue
        best = min(outcomes, key=lambda o: len(o["ifs"]))
        m_champ, m_ru = best["champion"], best["runner_up"]
        if idle:  # same champion whichever way the unrecorded game goes
            row["note"] = ("holds either way: no score on file for "
                           + ", ".join(f"{lab(t)} week {w}" for w, t in idle))
        # Replaying the REAL seeds through the same bracket should reproduce the real
        # champion. When it doesn't, that season's format (seeding rule, divisions,
        # two-week rounds) differs from what this assumes — say so instead of guessing.
        replay = lab(a_champ) if a_champ is not None and not a_problem else None
        actual = hist["manager"] if hist else replay
        verified = (replay == _manager_label(hist["manager"], managers)) if (hist and replay) else None
        row.update({"resolved": True, "actual_champion": actual,
                    "actual_team": hist["team"] if hist else (table[a_champ]["team"] if a_champ is not None else None),
                    "replay_champion": replay, "verified": verified,
                    "median_champion": lab(m_champ), "median_team": table[m_champ]["team"],
                    "median_runner_up": lab(m_ru) if m_ru is not None else None})
        row["changed"] = row["median_champion"] != _manager_label(actual or "", managers)
        out.append(row)
        if actual:
            bump(_manager_label(actual, managers), "actual", season)
        bump(row["median_champion"], "median", season)
        for t in a_seeds:
            bump(lab(t), "playoffs_actual", season)
        for t in m_seeds:
            bump(lab(t), "playoffs_median", season)

    summary = sorted(tally.values(), key=lambda t: (-len(t["median"]), -len(t["actual"]), t["manager"]))
    resolved = [r for r in out if r.get("resolved")]
    return {"seasons": out, "summary": summary,
            "resolved": len(resolved), "changed": sum(1 for r in resolved if r["changed"]),
            "unverified": [r["season"] for r in resolved if r["verified"] is False],
            "default_playoff_teams": default_playoff_teams}

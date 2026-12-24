"""Fetch and cache everything the FPL Challenge picker needs.

Standard library only - no pip installs.

Two separate games are involved:
  - fplchallenge.premierleague.com  -> the rules, prices, availability, join dates
  - fantasy.premierleague.com       -> expected goals and prior-season history

They share player `code` values but NOT `id` values (25 of 590 differ), so every
join in here is on `code`. Joining on `id` silently returns the wrong player.

Output: data/players.json - one merged record per player, plus the current
event's rules and fixtures.
"""

import json
import os
import sys
import time
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor

CHALLENGE = "https://fplchallenge.premierleague.com/api"
MAIN = "https://fantasy.premierleague.com/api"

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(HERE, "data")
CACHE = os.path.join(DATA, "cache")

# Prior-season history never changes, so it can be cached hard.
# Everything else moves during the week.
TTL_LIVE = 30 * 60
TTL_HISTORY = 30 * 24 * 3600
# A finished gameweek's minutes never change either.
TTL_FINISHED_GW = 365 * 24 * 3600


def _get(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def fetch(url, cache_name, ttl):
    """GET with an on-disk cache. Falls back to stale cache if the network fails."""
    os.makedirs(CACHE, exist_ok=True)
    path = os.path.join(CACHE, cache_name)
    if os.path.exists(path) and time.time() - os.path.getmtime(path) < ttl:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    try:
        data = _get(url)
    except Exception as e:
        if os.path.exists(path):
            print(f"  warn: {url} failed ({e}); using stale cache", file=sys.stderr)
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        raise
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f)
    return data


def current_event(events):
    """The gameweek we should be picking for.

    Challenge locks players individually at kickoff rather than at one deadline,
    so 'current' means the first one still open to entry.
    """
    for e in events:
        if e.get("is_current") and e.get("can_enter"):
            return e
    for e in events:
        if e.get("can_enter"):
            return e
    for e in events:
        if e.get("is_next"):
            return e
    return events[0]


def _history(args):
    """Prior-season totals for one player, from the main game."""
    code, main_id = args
    try:
        s = fetch(
            f"{MAIN}/element-summary/{main_id}/",
            f"hist_{code}.json",
            TTL_HISTORY,
        )
        return code, s.get("history_past", [])
    except Exception:
        return code, []


def build(verbose=True):
    os.makedirs(DATA, exist_ok=True)

    if verbose:
        print("Fetching challenge rules and prices...")
    chal = fetch(f"{CHALLENGE}/bootstrap-static/", "chal_bootstrap.json", TTL_LIVE)
    if verbose:
        print("Fetching main-game stats...")
    main = fetch(f"{MAIN}/bootstrap-static/", "main_bootstrap.json", TTL_LIVE)
    if verbose:
        print("Fetching fixtures...")
    fixtures = fetch(f"{CHALLENGE}/fixtures/", "chal_fixtures.json", TTL_LIVE)

    ev = current_event(chal["events"])
    teams = {t["id"]: t for t in chal["teams"]}
    main_by_code = {p["code"]: p for p in main["elements"]}

    # Per-gameweek minutes for every finished gameweek, from the main game's
    # live feed (its element ids are the main-game ids the players carry as
    # main_id). The bootstrap only has a season total, and a season total
    # cannot tell a regular who was just dropped from one who is still
    # playing. The starters draft weights these by recency.
    finished = sorted(e["id"] for e in main["events"] if e.get("finished"))
    # A week whose matches have all been played counts too, before the game
    # marks it finished. The flag waits a day or two for bonus to be checked,
    # and a midweek round then lands with its minutes missing: on 2026-12-04
    # GW14 was being picked without GW13's line-ups. Its minutes are final;
    # bonus may still move, so a provisional week is re-fetched every run.
    provisional = set()
    by_event = {}
    for f in fixtures:
        by_event.setdefault(f["event"], []).append(f)
    for ev_id, fs in by_event.items():
        if ev_id and ev_id not in finished and all(f.get("finished_provisional") for f in fs):
            provisional.add(ev_id)
    finished = sorted(set(finished) | provisional)
    gw_minutes, gw_starts, gw_stats = {}, {}, {}
    if finished and verbose:
        print(f"Fetching per-gameweek minutes for GW{finished[0]}-{finished[-1]}"
              + (f" (GW{', GW'.join(map(str, sorted(provisional)))} all played, bonus not final)"
                 if provisional else "") + "...")
    for gw in finished:
        try:
            live = fetch(f"{MAIN}/event/{gw}/live/", f"main_live_gw{gw}.json",
                         0 if gw in provisional else TTL_FINISHED_GW)
        except Exception as e:  # sandbox with no egress, or the API is down
            print(f"  warn: GW{gw} live minutes unavailable ({e}); "
                  f"the draft falls back to season totals", file=sys.stderr)
            finished = [g for g in finished if g < gw]
            break
        for el in live.get("elements", []):
            st = el.get("stats") or {}
            gw_minutes.setdefault(el["id"], {})[str(gw)] = st.get("minutes", 0)
            gw_starts.setdefault(el["id"], {})[str(gw)] = st.get("starts", 0)
            # The counts the scoring rates are built from, so this season can
            # be blended into them (fpl_solve.PAST_SEASONS_AS_MATCHES).
            if st.get("minutes", 0) > 0:
                gw_stats.setdefault(el["id"], {})[str(gw)] = {
                    "dc": st.get("defensive_contribution", 0),
                    "xg": float(st.get("expected_goals") or 0),
                    "xa": float(st.get("expected_assists") or 0),
                    "saves": st.get("saves", 0),
                    "bonus": st.get("bonus", 0),
                }

    # Only players who could actually be picked are worth pulling history for.
    selectable = [p for p in chal["elements"] if p.get("can_select")]
    if verbose:
        print(
            f"Gameweek {ev['id']} - {len(selectable)} selectable players. "
            f"Loading prior-season history (cached after first run)..."
        )

    pairs = [
        (p["code"], main_by_code[p["code"]]["id"])
        for p in selectable
        if p["code"] in main_by_code
    ]
    hist = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for i, (code, h) in enumerate(pool.map(_history, pairs), 1):
            hist[code] = h
            if verbose and i % 100 == 0:
                print(f"  {i}/{len(pairs)}")

    players = []
    for p in selectable:
        m = main_by_code.get(p["code"], {})
        t = teams[p["team"]]
        past = hist.get(p["code"], [])
        players.append(
            {
                "code": p["code"],
                "challenge_id": p["id"],
                "main_id": m.get("id"),
                "name": p["web_name"],
                "team": t["short_name"],
                "team_id": p["team"],
                "position": p["element_type"],  # 1 GKP 2 DEF 3 MID 4 FWD
                "cost": p["now_cost"],  # tenths of a million
                "status": p.get("status"),
                "chance_next": p.get("chance_of_playing_next_round"),
                "news": p.get("news", ""),
                "team_join_date": p.get("team_join_date"),
                "penalties_order": p.get("penalties_order"),
                "form": _f(p.get("form")),
                "minutes": p.get("minutes", 0),
                # {gameweek: minutes} for finished gameweeks only, most useful
                # read newest-first. Missing when the live feed was unreachable.
                "gw_minutes": gw_minutes.get(m.get("id"), {}) if finished else None,
                "gw_starts": gw_starts.get(m.get("id"), {}) if finished else None,
                # {gameweek: {dc, xg, xa, saves, bonus}}, only for gameweeks he
                # played in. Missing when the live feed was unreachable.
                "gw_stats": gw_stats.get(m.get("id"), {}) if finished else None,
                "total_points": p.get("total_points", 0),
                # This season's long-range shooting, Challenge-only stats. Added
                # for GW10's "Spectacular". The main game does not carry them,
                # so there is no past-season record to blend in.
                "attempts_obox": p.get("attempts_obox", 0),
                "obox_sot": p.get("outside_box_shots_on_target", 0),
                "obox_goals": p.get("outside_box_goals", 0),
                # Successful dribbles this season, Challenge-only. Added for
                # GW13's dribbling twist; see DRIBBLE_PRIOR_MATCHES in fpl_solve.
                "dribbles": p.get("dribbles", 0),
                # Successful open-play crosses this season, Challenge-only.
                # Added for GW16's "Winger Wonderland"; see CROSS_PRIOR_MATCHES.
                "crosses": p.get("open_play_crosses", 0),
                # Ownership comes from the main game, which is live and priced
                # by a few million managers. The Challenge copy reads 0.0 before
                # the season starts. For goalkeepers this is the clearest signal
                # available of who is actually first choice.
                "owned": _f(m.get("selected_by_percent")),
                # underlying stats live only in the main game
                "xg90": _f(m.get("expected_goals_per_90")),
                "xa90": _f(m.get("expected_assists_per_90")),
                "xgi90": _f(m.get("expected_goal_involvements_per_90")),
                "starts_per_90": _f(m.get("starts_per_90")),
                "history_past": past,
            }
        )

    out = {
        "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "event": {
            "id": ev["id"],
            "name": ev["name"],
            "deadline_time": ev["deadline_time"],
            "released": ev.get("released"),
            "overrides": ev.get("overrides", {}),
        },
        # Gameweeks whose per-player minutes are in gw_minutes.
        "finished_gameweeks": finished,
        "base_rules": chal["game_config"]["rules"],
        "base_scoring": chal["game_config"]["scoring"],
        "teams": {t["short_name"]: t["id"] for t in chal["teams"]},
        "team_names": {t["id"]: t["short_name"] for t in chal["teams"]},
        "fixtures": [
            {
                "event": f["event"],
                "kickoff": f["kickoff_time"],
                "home": f["team_h"],
                "away": f["team_a"],
                "home_diff": f["team_h_difficulty"],
                "away_diff": f["team_a_difficulty"],
                "started": f.get("started"),
                "finished": f.get("finished"),
            }
            for f in fixtures
            if f.get("event") == ev["id"]
        ],
        # Every finished match this season with its score. Each club's
        # strength is its fixture difficulty rating adjusted by these - see
        # fpl_solve.TEAM_PRIOR_MATCHES.
        "results": [
            {
                "event": f["event"],
                "home": f["team_h"],
                "away": f["team_a"],
                "home_goals": f["team_h_score"],
                "away_goals": f["team_a_score"],
                "home_diff": f["team_h_difficulty"],
                "away_diff": f["team_a_difficulty"],
            }
            for f in fixtures
            if f.get("finished") and f.get("team_h_score") is not None
        ],
        "players": players,
    }

    path = os.path.join(DATA, "players.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f)
    if verbose:
        print(f"Wrote {path}: {len(players)} players, {len(out['fixtures'])} fixtures")
    return out


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


if __name__ == "__main__":
    build()

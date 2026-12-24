"""Project Challenge points and pick the best legal squad.

Standard library only.

Three stages:
  1. project()  - expected Challenge points per player for this gameweek
  2. apply_twist() - the weekly rule change, from a small declarative file
  3. solve()    - exact best squad under the gameweek's constraints

The optimiser is a dynamic program over clubs. Club limit is the only constraint
that couples positions together, so processing one club at a time and tracking
(position counts, spend) as the state covers it exactly. Dominance pruning keeps
the state frontier small enough that this runs in well under a second.

Usage:
    python fpl_solve.py                 # pick for the current gameweek
    python fpl_solve.py --alternatives 5
"""

import argparse
import json
import math
import os
import sys
from datetime import datetime, timezone

# Player names carry accents (Milenkovic, Sesko, Muller) that the default
# Windows console encoding cannot represent, which would crash on print.
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(HERE, "data")

POS_NAME = {1: "GKP", 2: "DEF", 3: "MID", 4: "FWD"}
POS_ID = {v: k for k, v in POS_NAME.items()}

# Fixture difficulty -> attacking output multiplier, and clean sheet probability.
ATTACK_BY_DIFF = {1: 1.25, 2: 1.12, 3: 1.00, 4: 0.88, 5: 0.75}

# Extra scoring for home players, on top of the difficulty rating. Raised from
# 1.08 to 1.19 on 2026-12-24, at James's request, after his league's leader was
# seen captaining home players in 12 of 16 weeks. Over GW1-16 home sides scored
# 253 goals against 230 the rating expected (1.10 times); away sides 200
# against 205. 1.08 * 1.10 = 1.19.
#
# Point in time on GW5-16, 1,792+ player-matches. Gain is the fall in squared
# error against 1.08; "top" is players projected 4.5+; replay is points and
# league points with no-shows removed:
#
#   home / away attack      all             top            weeks better  replay
#   as it was (1.08/1)      -               -              -             574 / 3.5
#   x1.10 / x1.00           .035 +- .010    .211 +- .122   10 of 12      611 / 8.0
#   x1.15 / x0.95           .043 +- .016    .318 +- .185    9 of 12      621 / 9.0
#   x1.30 / x0.85           .053 +- .033    .537 +- .372    8 of 12      641 / 9.5
#   goals conceded too      -.010 to .020                   4-7 of 12
#   whole projection        -.177 to .026                   4-7 of 12
#
# The first row is the steadiest and matches the goals, so it was used rather
# than the best replay. Clean sheets are left alone. Re-check at GW25.
HOME_ATTACK_BOOST = 1.19

# Expected goals conceded per match, by fixture difficulty. Clean sheets and
# conceding penalties are both derived from this one number rather than being
# set separately, because they are the same quantity viewed two ways - a clean
# sheet is just no goals - and parameterising them apart lets them drift into
# contradicting each other.
#
# Anchored on last season: goalkeepers and defenders conceded 1.30 goals per 90
# actual, 1.34 expected, so an average fixture sits at 1.32. The earlier
# hand-set clean sheet figures implied 1.14, which was too kind by about 15%.
CONCEDE_RATE_BY_DIFF = {1: 0.85, 2: 1.05, 3: 1.32, 4: 1.65, 5: 2.05}


# How many matches the fixture difficulty rating is worth against this
# season's goals. A club's attack and defence each start at what its rating
# implies and move towards what it has actually scored and conceded, with the
# rating counting as this many matches of evidence - the same shape as the
# player-rate blend (PAST_SEASONS_AS_MATCHES).
#
# The rating on its own is a good start: it is updated weekly and knows home
# from away. But it only describes the opponent, so a defender's clean sheet
# chance never saw his own club's defence, and it is coarse - eleven of twenty
# clubs were a 3 in GW5, and Coventry, who had not scored, shared a 2 with
# Ipswich scoring 1.75 a game.
#
# Fitted 2026-09-18 on the 40 finished matches of GW1-4, predicting each side's
# goals in a gameweek from the gameweeks before it (60 team-fixtures) and from
# every other gameweek (80). Loss is Poisson negative log-likelihood per
# team-fixture; lower is better; the rating alone is the last row.
#
#   K (matches)   before-only   every-other
#   2               1.521         1.491
#   4               1.496         1.477
#   6               1.495         1.478
#   8               1.498         1.482
#   12              1.504         1.491
#   rating only     1.535         1.534
#
# Clean-sheet Brier says the same (0.196 rating only, 0.170-0.176 at K=2-4).
# Expected goals as the evidence, alone or averaged with goals, lost to goals
# at every K: this season's xG runs 6% above actual goals, so it lifts every
# attack at once. Forty matches is a thin fit - re-fit around GW10, and expect
# the best K to rise if the weekly rating keeps absorbing form on its own.
#
# Raised to 12 on 2026-12-24. Re-fitted point in time on GW6-16, 220
# team-fixtures, and the best K did rise:
#
#   K                     2       4       8       12      20      40    rating only
#   goals, neg log-lik  1.514   1.497   1.483   1.478   1.477   1.480   1.494
#   clean-sheet Brier   .1953   .1921   .1894   .1883   .1875   .1873   .1885
#
# K = 4 had become worse than not using results at all. On players' points
# over GW5-16, squared error fell by 0.056 (standard error 0.019) for everyone
# and 0.101 (0.039) for defenders. Replayed squads were a wash: 580 points at
# 4, 574 at 12. Past fixtures used the difficulty ratings the API holds now.
# Blending expected goals in half and half got 1.475, too small a gain to add.
TEAM_PRIOR_MATCHES = 12


def team_strengths(data):
    """Attack and defence multipliers per club, 1.0 meaning "as the rating says".

    attack scales what the club scores, defence scales what it concedes. Each is
    the club's goals so far against what the rating expected of it in those same
    fixtures, shrunk towards 1 with TEAM_PRIOR_MATCHES matches' weight.
    """
    acc = {}
    for r in data.get("results") or []:
        home_exp = CONCEDE_RATE_BY_DIFF.get(r["away_diff"], 1.32)  # what the home side scores
        away_exp = CONCEDE_RATE_BY_DIFF.get(r["home_diff"], 1.32)
        for team, scored, exp_for, conceded, exp_against in (
            (r["home"], r["home_goals"], home_exp, r["away_goals"], away_exp),
            (r["away"], r["away_goals"], away_exp, r["home_goals"], home_exp),
        ):
            o = acc.setdefault(team, {"matches": 0, "for": 0.0, "for_exp": 0.0,
                                      "against": 0.0, "against_exp": 0.0})
            o["matches"] += 1
            o["for"] += scored
            o["for_exp"] += exp_for
            o["against"] += conceded
            o["against_exp"] += exp_against
    k = TEAM_PRIOR_MATCHES
    out = {}
    for team, o in acc.items():
        n = o["matches"]
        out[team] = {
            "attack": (n * o["for"] / o["for_exp"] + k) / (n + k),
            "defence": (n * o["against"] / o["against_exp"] + k) / (n + k),
            "matches": n,
        }
    return out


def fixture_goal_rates(data, strengths=None):
    """Expected goals for each side of this gameweek's fixtures, and the
    multiplier each side's attackers get for the defence they face.

    Keyed by (home_id, away_id). The concede penalty, the clean sheet and the
    ceiling simulation all read these same numbers, so they cannot disagree.
    """
    if strengths is None:
        strengths = team_strengths(data)
    out = {}
    for f in data["fixtures"]:
        h = strengths.get(f["home"]) or {}
        a = strengths.get(f["away"]) or {}
        # The rating says what each side is expected to score; the club's own
        # attack and its opponent's defence adjust it.
        home_goals = (CONCEDE_RATE_BY_DIFF.get(f["away_diff"], 1.32)
                      * h.get("attack", 1.0) * a.get("defence", 1.0))
        away_goals = (CONCEDE_RATE_BY_DIFF.get(f["home_diff"], 1.32)
                      * a.get("attack", 1.0) * h.get("defence", 1.0))
        out[(f["home"], f["away"])] = {
            "home_goals": home_goals,
            "away_goals": away_goals,
            # A player's own goal and assist rates already carry his club's
            # attack, so only the opponent's defence scales them here.
            "home_attack": (ATTACK_BY_DIFF.get(f["home_diff"], 1.0)
                            * HOME_ATTACK_BOOST * a.get("defence", 1.0)),
            "away_attack": ATTACK_BY_DIFF.get(f["away_diff"], 1.0) * h.get("defence", 1.0),
        }
    return out


def clean_sheet_prob(goals_against):
    """Chance of no goals conceded, given the opponent's expected goals."""
    return math.exp(-goals_against)


def win_prob(goals_for, goals_against, cap=12):
    """Chance of scoring more than the opponent, with both sides Poisson."""
    pf = [math.exp(-goals_for) * goals_for ** k / math.factorial(k) for k in range(cap)]
    pa = [math.exp(-goals_against) * goals_against ** k / math.factorial(k) for k in range(cap)]
    return sum(pf[i] * pa[j] for i in range(cap) for j in range(i))


# Long-range shooting, for twists that pay for it (GW10 "Spectacular": +1 per
# shot on target from outside the box, +5 per goal from outside the box).
#
# The model works from attempts, not results. Attempts from outside the box are
# the best-sampled of the three stats - 858 in GW1-9 against 41 goals - and
# conversion is league-wide, because finishing barely varies between players
# (see GOAL_PRIOR_STRENGTH). Each player's attempts per 90 this season are
# pulled towards his position's rate with OBOX_PRIOR_MATCHES matches' weight.
#
# Fitted 2026-11-06 by predicting each player's attempts in the later weeks from
# the earlier ones, splitting GW1-9 after GW5, 6, 7 and 8. Mean squared error
# per player, K = matches of position-average weight:
#   split  K=1    K=3    K=5    K=8    K=20   position only
#   GW5   1.710  1.474  1.442  1.452  1.524  1.664
#   GW6   1.124  1.036  1.039  1.065  1.143  1.274
#   GW7   0.825  0.759  0.753  0.760  0.796  0.867
#   GW8   0.450  0.411  0.401  0.398  0.402  0.420
# K = 5 is best or within 1% of best in every split.
#
# Two things the data says that are easy to get wrong:
# - The cached per-gameweek live files show outside_box_shots_on_target as
#   zero for GW1-8, but the season totals carry 164 from 859 attempts (19%),
#   the same rate GW9's live file shows (19 from 97). The stat was backfilled
#   after those files were cached, so read the season totals, never the cache.
# - A goal is not also counted as a shot on target: the three players who
#   scored from range in GW9 with one attempt each show 0 shots on target.
#   So the two payouts are added, not nested.
OBOX_PRIOR_MATCHES = 5


def obox_model(data, scoring):
    """League rates for the long-range twist, or None when it pays nothing."""
    sot_pts = scoring.get("outside_box_shots_on_target") or 0
    goal_pts = scoring.get("outside_box_goals") or 0
    if not (sot_pts or goal_pts):
        return None
    att, mins, sot, goals = {}, {}, 0, 0
    sot_att = 0  # attempts by players in weeks the SOT stat was recorded
    for p in data["players"]:
        pos = p["position"]
        att[pos] = att.get(pos, 0) + (p.get("attempts_obox") or 0)
        mins[pos] = mins.get(pos, 0) + (p.get("minutes") or 0)
        goals += p.get("obox_goals") or 0
        sot += p.get("obox_sot") or 0
    total_att = sum(att.values()) or 1
    return {
        "pos_rate": {k: (att[k] / mins[k] * 90 if mins.get(k) else 0.0) for k in att},
        "per_attempt": sot / total_att * sot_pts + goals / total_att * goal_pts,
        # The parts, for fpl_ceiling to draw each attempt's outcome.
        "p_sot": sot / total_att, "p_goal": goals / total_att,
        "sot_pts": sot_pts, "goal_pts": goal_pts,
    }


def obox_attempts_per_90(p, obox):
    prior = obox["pos_rate"].get(p["position"], 0.0)
    m90 = (p.get("minutes") or 0) / 90
    return ((p.get("attempts_obox") or 0) + OBOX_PRIOR_MATCHES * prior) / (m90 + OBOX_PRIOR_MATCHES)


def obox_points_per_90(p, obox):
    """Expected long-range twist points for one full match."""
    return obox_attempts_per_90(p, obox) * obox["per_attempt"]


# Dribbling, for twists that pay for it (GW13: +1 per successful dribble and
# a one-off +5 for 3 or more in a match). Same shape as the long-range model:
# each player's dribbles per 90 this season, pulled towards his position's
# rate with DRIBBLE_PRIOR_MATCHES matches' weight. The chance of 3+ uses a
# negative binomial with size DRIBBLE_NB_SIZE, because match counts are
# lumpier than Poisson and Poisson under-counts the 3+ matches.
#
# Fitted 2026-12-01 by predicting each player's dribbles in every 60-minute
# match of GW6-12 from the weeks before it (1,432 matches). Matches with 3+:
#   K   Poisson   NB size 6   NB size 3      actual
#   1      73         78          82            76
#   3      62         69          75            76
#   5      57         65          71            76
# K = 3 had the lowest squared error on twist points (3.12-3.13 against 3.16+
# for K = 1 and 3.18+ for K = 5), and with size 3 it predicted 1,224 twist
# points against 1,201 actual. The weekly live files carry the stat in full:
# they sum to 1,722 against a season total of 1,723.
DRIBBLE_PRIOR_MATCHES = 3
DRIBBLE_NB_SIZE = 3


def dribble_model(data, scoring):
    """Position dribble rates, or None when the twist pays nothing for them."""
    per = scoring.get("dribbles") or 0
    bonus = scoring.get("dribbles_3plus") or 0
    if not (per or bonus):
        return None
    dr, mins = {}, {}
    for p in data["players"]:
        pos = p["position"]
        dr[pos] = dr.get(pos, 0) + (p.get("dribbles") or 0)
        mins[pos] = mins.get(pos, 0) + (p.get("minutes") or 0)
    return {"pos_rate": {k: (dr[k] / mins[k] * 90 if mins.get(k) else 0.0) for k in dr},
            "per": per, "bonus": bonus}


def _nb_at_least_3(lam, r):
    if lam <= 0:
        return 0.0
    q = r / (r + lam)
    p0 = q ** r
    p1 = p0 * r * (1 - q)
    p2 = p1 * (r + 1) / 2 * (1 - q)
    return max(0.0, 1 - p0 - p1 - p2)


def dribble_rate_per_90(p, drib):
    prior = drib["pos_rate"].get(p["position"], 0.0)
    m90 = (p.get("minutes") or 0) / 90
    return ((p.get("dribbles") or 0) + DRIBBLE_PRIOR_MATCHES * prior) / (m90 + DRIBBLE_PRIOR_MATCHES)


def dribble_points_per_90(p, drib):
    """Expected dribble twist points for one full match."""
    lam = dribble_rate_per_90(p, drib)
    return lam * drib["per"] + _nb_at_least_3(lam, DRIBBLE_NB_SIZE) * drib["bonus"]


# Crossing, for twists that pay for it (GW16 "Winger Wonderland": +2 per
# successful open-play cross). Same shape as the dribbling model: each
# player's crosses per 90 this season, pulled towards his position's rate with
# CROSS_PRIOR_MATCHES matches' weight. Source is the Challenge stat
# open_play_crosses ("Open play crosses"), about 60 a gameweek league-wide;
# the weekly live files sum to the season total exactly (909 at GW15).
#
# Fitted 2026-12-18 by predicting each player's crosses in every 60-minute
# match of GW6-15 from the weeks before it (2,049 matches, 501 crosses).
# Squared error on twist points per match:
#   K = 0  1.442   1  1.216   3  1.165   5  1.157   8  1.161   12  1.173
# The top of the range is over-predicted even at K = 5 (players projected
# 1.08 a match crossed 0.92), and the whole model ran 7% high (537 against
# 501), so CROSS_LEVEL scales it back. That leaves the error unchanged and
# puts the total right. Matches with 0/1/2/3/4+ crosses:
#   actual 1664/298/66/14/7   Poisson 1610/357/68/11/2   NB size 2 1640/314/71/17/7
# so the ceiling script draws crosses from a negative binomial of size 2.
CROSS_PRIOR_MATCHES = 5
CROSS_NB_SIZE = 2
CROSS_LEVEL = 0.93


def cross_model(data, scoring):
    """Position cross rates, or None when the twist pays nothing for them."""
    per = scoring.get("open_play_crosses") or 0
    if not per:
        return None
    cr, mins = {}, {}
    for p in data["players"]:
        pos = p["position"]
        cr[pos] = cr.get(pos, 0) + (p.get("crosses") or 0)
        mins[pos] = mins.get(pos, 0) + (p.get("minutes") or 0)
    return {"pos_rate": {k: (cr[k] / mins[k] * 90 if mins.get(k) else 0.0) for k in cr},
            "per": per}


def cross_rate_per_90(p, cross):
    prior = cross["pos_rate"].get(p["position"], 0.0)
    m90 = (p.get("minutes") or 0) / 90
    return CROSS_LEVEL * ((p.get("crosses") or 0) + CROSS_PRIOR_MATCHES * prior) / (m90 + CROSS_PRIOR_MATCHES)


def winning_goal_pts(scoring, pos):
    """Points for a winning goal. The API holds it as a plain number, but a
    twist may restate it per position like the other stats."""
    v = scoring.get("winning_goals") or 0
    if isinstance(v, dict):
        return v.get(POS_NAME[pos], 0)
    return v

# Defensive contribution points are awarded once per match for crossing a
# threshold of defensive actions, not per action. Defenders need 10 clearances,
# blocks, interceptions and tackles; midfielders and forwards need 12, with
# recoveries also counting. The API's defensive_contribution field already
# applies the right definition per position, so it can be used as-is.
DC_THRESHOLD = {2: 10, 3: 12, 4: 12}

# Fallback rate per 90 for players with no Premier League record. Set below the
# thresholds above, so an unknown player earns a little but is not assumed to be
# a ball-winner.
DC_PRIOR = {1: 0.0, 2: 7.0, 3: 6.0, 4: 3.0}

# How much to trust a player's own conversion record over the league's.
#
# This used to be a flat 70/30 blend of expected goals and actual goals. That is
# the same thing as scaling expected goals by (0.7 * league ratio + 0.3 * the
# player's own ratio) - a fixed level of trust, applied to everyone, whether
# their record ran to one half-season or six full ones.
#
# The right amount of trust depends on how much evidence there is, so it is
# measured here rather than set. Across every player-season of 450+ minutes
# since expected goals began, the spread of players' goals-to-expected-goals
# ratios splits into two parts: real differences in finishing, and the noise you
# get from converting a finite number of chances. Method of moments separates
# them, and the result is the number of expected goals a player must accumulate
# before his own record counts for as much as the league's.
#
# The finding is blunt: finishing barely varies between players, creating does.
#
#   goals vs xG      n   real spread   detection limit   a player needs
#     DEF          100      0.000          0.020            40 xG
#     MID          160      0.011          0.012            91 xG
#     FWD           39      0.000          0.006           166 xG
#
#   assists vs xA    n   real spread   detection limit   a player needs
#     DEF           95      0.132          0.059            10 xA
#     MID          156      0.031          0.021            42 xA
#     FWD           32      0.086          0.154            28 xA
#
# No position shows a spread of finishing ratios clearly above what sampling
# noise produces on its own. Defenders and forwards measure at exactly zero -
# their observed spread is smaller than noise alone - and midfielders sit right
# on the detection limit. So a career of beating expected goals is mostly the
# luck of which chances fell your way, and the model should barely move for it.
# Creating is the opposite: for defenders and midfielders the spread is two to
# three times the limit, and a defender's own assist record is worth something
# after only ten expected assists, which is a season or two.
#
# Where the spread measured as zero, the detection limit is used instead - the
# smallest real difference this sample could have found. Measuring zero means a
# strong effect is ruled out, not that there is none, and setting the strength
# to infinity would throw away a 105-xG career on that technicality. Where the
# spread measured above zero it is used as measured, even below the limit:
# raising it to the limit there would hand more trust to a record that cannot be
# told apart from noise, and over-trusting noise is the worse error for a picker.
#
# Goals are Bernoulli draws over shots rather than Poisson, so the sampling
# noise is xG*(1 - average shot quality), not xG. Shot-level data is not in this
# feed, so 0.10 is assumed - a typical Premier League shot. The conclusion holds
# across every value from 0.00 to 0.20; only the midfield figure moves, between
# 47 and 2132, and it stays far too large to matter.
#
# Re-fit these when a season of 2026/27 exists. `_shrunk_rate` is the only
# consumer.
GOAL_PRIOR_STRENGTH = {1: None, 2: 40.4, 3: 91.4, 4: 165.9}
ASSIST_PRIOR_STRENGTH = {1: None, 2: 9.8, 3: 42.4, 4: 28.1}

# Expected goals and assists have to be rescaled before use, and the correction
# differs sharply by position. Measured over the last three seasons across every
# player-season of 450 minutes or more:
#
#   goals / expected goals    DEF 0.85   MID 1.03   FWD 0.99
#   assists / expected assists DEF 1.30  MID 1.32   FWD 2.37
#
# Two things stand out. Defenders convert well below their expected goals, most
# of their chances being scrambled set-piece efforts. And forwards pick up well
# over twice the assists their expected assists imply. League-wide the assist
# correction averages 1.40, but applying that flat figure marks forwards down by
# nearly half, so the split is kept.
#
# Goalkeepers score and assist so rarely that the sample is meaningless; they get
# a neutral 1.0 and it makes no practical difference to their projection.
XG_SCALE = {1: 1.00, 2: 0.848, 3: 1.034, 4: 0.995}
XA_SCALE = {1: 1.00, 2: 1.303, 3: 1.323, 4: 2.369}

# Past rates are pulled towards the average for the position, by less the more
# minutes stand behind them: a player's own rate counts minutes / (minutes + K).
# The finishing shrink above only corrects how well a player converts; this
# corrects how often he gets there at all, and bonus had no shrink of any kind.
#
# Why: Bruno Fernandes. 2025/26 was his career-best season by a distance - 24
# assists and 41 bonus, against 9-12 and 23-28 in the three before - and with
# half the weight on the latest season the model read it as his level. He was
# projected 36 points over GW3-6 and scored 9, and was captained twice.
#
# Fitted 2026-10-16 by predicting 2024/25 and 2025/26 per-90 rates from the
# seasons before each, for every outfield player with 900+ minutes in the
# target season, using this module's own rates. Error against no pull at all:
#
#   K (minutes)     1000    2000    3500    6000
#   goals           0.949   0.964   1.01    1.089
#   assists         0.909   0.906   0.925   0.965
#   bonus           0.849   0.812   0.799   0.805
#
# The averages are minutes-weighted over the same players. Re-weighting the
# seasons instead (equal thirds, or 0.3/0.3/0.4) was worse than the current
# 0.2/0.3/0.5 every time, so the recency weights stay.
RATE_PRIOR_MINUTES = {"goals": 1000, "assists": 1500, "bonus": 3500}
RATE_PRIOR_MEAN = {
    2: {"goals": 0.050, "assists": 0.076, "bonus": 0.232},
    3: {"goals": 0.181, "assists": 0.173, "bonus": 0.302},
    4: {"goals": 0.512, "assists": 0.184, "bonus": 0.630},
}


def _pull_to_position(rate, stat, pos, minutes):
    """A past per-90 rate, pulled towards the position's average."""
    mean = (RATE_PRIOR_MEAN.get(pos) or {}).get(stat)
    if mean is None or minutes <= 0:
        return rate
    w = minutes / (minutes + RATE_PRIOR_MINUTES[stat])
    return mean + w * (rate - mean)


def _shrunk_rate(scored, expected, minutes, league_ratio, prior_strength):
    """Per-90 rate: expected volume, scaled by how well this player converts it.

    The conversion rate is pulled towards the league's by an amount set by how
    much the player has actually done. A striker with 60 expected goals behind
    him is judged largely on his own finishing; one with 5 is judged almost
    entirely on the league's, because five chances cannot tell the two apart.

    prior_strength of None means the league ratio is used outright - which is
    the honest answer wherever the measurement found no real spread between
    players at all.
    """
    if expected <= 0 or minutes <= 0:
        return 0.0
    if prior_strength is None:
        ratio = league_ratio
    else:
        ratio = ((scored + league_ratio * prior_strength)
                 / (expected + prior_strength))
    return ratio * expected / minutes * 90


# ---------------------------------------------------------------- projection


def _rates_from_history(p):
    """Per-90 scoring rates from prior seasons, most recent weighted heaviest.

    Scoring rates and playing time are drawn from different samples on purpose.
    A rate needs a decent sample to mean anything, so seasons under 450 minutes
    are excluded from the per-90 figures. Playing time is the opposite: a recent
    season spent on the bench is the single most informative thing about whether
    someone will start, so every recent season counts towards minutes, zeros
    very much included. Excluding them made bench players look like starters.

    Returns None when there is no usable history - new signings and youth
    players fall through to a price-based prior instead.
    """
    history = p.get("history_past", [])
    rate_seasons = [h for h in history if h.get("minutes", 0) >= 450]
    if not rate_seasons:
        return None

    rate_seasons = rate_seasons[-3:]
    weights = [0.2, 0.3, 0.5][-len(rate_seasons):]
    tw = sum(weights)

    def per90(key):
        return sum(
            w * (s.get(key, 0) / s["minutes"] * 90)
            for s, w in zip(rate_seasons, weights)
        ) / tw

    mins_seasons = history[-3:]
    mw = [0.2, 0.3, 0.5][-len(mins_seasons):]
    minutes_share = sum(
        w * min(1.0, s.get("minutes", 0) / (38 * 90))
        for s, w in zip(mins_seasons, mw)
    ) / sum(mw)

    # Defensive contribution was only introduced in 2024/25. Earlier seasons
    # report zero because the stat did not exist, not because the player did
    # nothing, so averaging them in halves every defender's rate. Only seasons
    # that actually recorded it count - any player with 450+ minutes racks up
    # some defensive actions, so a zero here means "not measured".
    dc_seasons = [s for s in rate_seasons if s.get("defensive_contribution", 0) > 0]
    if dc_seasons:
        dcw = [0.2, 0.3, 0.5][-len(dc_seasons):]
        dc = sum(
            w * (s["defensive_contribution"] / s["minutes"] * 90)
            for s, w in zip(dc_seasons, dcw)
        ) / sum(dcw)
    else:
        dc = None  # caller falls back to the per-position prior

    # Expected goals only exist from 2022/23. As with defensive contribution,
    # earlier seasons report zero because nothing was measured, so they must be
    # kept out of the average. Any player with 450+ minutes registers some
    # expected goals or assists, so both being zero means "not recorded".
    xg_seasons = [
        s for s in rate_seasons
        if float(s.get("expected_goals") or 0) > 0
        or float(s.get("expected_assists") or 0) > 0
    ]
    goals, assists = per90("goals_scored"), per90("assists")
    # Minutes behind the scoring rates, for _pull_to_position.
    rate_minutes = sum(s["minutes"] for s in rate_seasons)
    if xg_seasons:
        # Totals rather than per-90 averages, because a conversion ratio needs
        # both halves on the same scale - and a 3000-minute season should weigh
        # more in it than a 500-minute one, which averaging per-90 rates hides.
        # Recency is kept by scaling the weights to sum to the number of seasons,
        # so the volume stays right while the recent ones count for more.
        xw = [0.2, 0.3, 0.5][-len(xg_seasons):]
        norm = [w * len(xw) / sum(xw) for w in xw]

        def total(key):
            return sum(
                w * float(s.get(key) or 0) for s, w in zip(xg_seasons, norm)
            )

        minutes = sum(w * s["minutes"] for s, w in zip(xg_seasons, norm))
        pos = p["position"]
        goals = _shrunk_rate(
            total("goals_scored"), total("expected_goals"), minutes,
            XG_SCALE.get(pos, 1.0), GOAL_PRIOR_STRENGTH.get(pos),
        )
        assists = _shrunk_rate(
            total("assists"), total("expected_assists"), minutes,
            XA_SCALE.get(pos, 1.0), ASSIST_PRIOR_STRENGTH.get(pos),
        )
        # How many goals and assists he makes of each expected one. This
        # season's expected goals and assists are blended in on the same scale
        # by _blend_this_season.
        xg90 = total("expected_goals") / minutes * 90 if minutes else 0.0
        xa90 = total("expected_assists") / minutes * 90 if minutes else 0.0
        goal_conv = goals / xg90 if xg90 > 0 else None
        assist_conv = assists / xa90 if xa90 > 0 else None
    else:
        goal_conv = assist_conv = None

    # After the conversion ratios on purpose: those scale this season's
    # expected goals, which are evidence in their own right and should not be
    # pulled for what the past seasons overstated.
    pos = p["position"]
    goals = _pull_to_position(goals, "goals", pos, rate_minutes)
    assists = _pull_to_position(assists, "assists", pos, rate_minutes)

    return {
        "goals": goals,
        "assists": assists,
        "saves": per90("saves"),
        "bonus": _pull_to_position(per90("bonus"), "bonus", pos, rate_minutes),
        "dc": dc,
        "minutes_share": minutes_share,
        "goal_conv": goal_conv,
        "assist_conv": assist_conv,
    }


# This season's numbers are blended into every per-90 rate. The past counts as
# this many full matches of evidence and each match played this season adds
# one, so this season's share grows every week without anyone touching it:
# after 4 full matches it is a third, after 16 two-thirds, after 32 four-fifths.
#
# Fitted 2026-09-18 by predicting each player's next match from the matches
# before it, GW2-GW4, for 438-501 player-matches. Error in the per-90 rate:
#                          past only   this only   best mix    best K
#   defensive actions        11.31       22.13      11.08       8
#   bonus                     0.697       1.013      0.690      8-12
#   expected goals            0.062       0.100      0.062      8-40, flat
#   expected assists          0.020       0.040      0.020      8-40, flat
#   saves (44 only)           3.79        5.32       3.93 at 8  past only
# So after three matches this season adds a little for defensive actions and
# bonus and nothing measurable yet for the rest; 8 is used for all of them
# because it is best where it matters and costs nothing measurable elsewhere.
# Re-fit as the season fills in - the answer should move.
#
# Re-fitted 2026-10-16 on GW2-6, 749 player-matches. The weight still barely
# matters: every K from 8 to 32 is within 1% for expected goals, assists and
# bonus. 8 stays.
#
# Lowered to 4 on 2026-10-23, after GW7, at James's call ("last season
# counting for that much feels too high"). Point in time on GW3-7, 926
# player-matches with 60+ minutes, error per K:
#
#   K                                1       2       4       8       16
#   goals+assists+bonus, as scored   8.181   8.093   8.039   8.022   8.028
#   same, top fifth of each position 12.79   12.64   12.56   12.56   12.60
#   cleared the defensive bar        .1379   .1346   .1325   .1320   .1324
#   keeper saves per 90 (100 only)   3.341   3.170   3.030   2.949   2.918
#
# So 4 and 8 tie everywhere except saves, which keep 8. Below 4 the error
# starts to climb. Replaying the GW5-7 picks with this model: 8 scored 118
# and 1 league point, 4 scored 143 and 3. Nearly all of that gain is one
# captain in GW5, so the tie, not the replay, is what licenses the change.
# After 7 matches, this season is now 64% of a rate instead of 47%.
PAST_SEASONS_AS_MATCHES = 4
SAVES_PAST_AS_MATCHES = 8

# No single match counts for more than this many expected goals in the blend.
# Fernandes's GW2 hat-trick carried 2.02, against an average of 0.11 in his
# other five matches, and it lifted his goal rate by half for four weeks.
# Penalties sit inside expected goals and arrive in lumps, so one match can
# say a lot more about the referee than about the player. Same 749
# player-matches: error 0.982 of uncapped at 0.6, 0.987 at 0.8, 0.992 at 1.0.
# A small gain, and it is a cap on the outlier rather than a change to anyone
# who did not have one.
XG_MATCH_CAP = 0.6

# A player with no measured defensive-action rate falls back to a flat guess by
# position, which is worth much less. Fitted the same way on 101 player-matches
# with no Premier League past: error 22.50 on the guess alone, 22.49 on this
# season alone, 16.11 counting the guess as half a match and 16.35 as one.
GUESSED_DC_AS_MATCHES = 1


def _blend_this_season(rates, p, low_conf):
    """Blend this season's per-match numbers into the rates from the past."""
    gs = p.get("gw_stats")
    gm = p.get("gw_minutes") or {}
    if not gs:
        return rates
    played = sum(gm.get(gw, 0) for gw in gs) / 90.0
    if played <= 0:
        return rates
    tot = {k: sum(v.get(k, 0) for v in gs.values())
           for k in ("dc", "xa", "saves", "bonus")}
    tot["xg"] = sum(min(v.get("xg", 0), XG_MATCH_CAP) for v in gs.values())
    pos = p["position"]
    k = PAST_SEASONS_AS_MATCHES

    def mix(this_total, past_rate, strength):
        return (this_total + strength * past_rate) / (played + strength)

    out = dict(rates)
    goal_conv = rates.get("goal_conv") or XG_SCALE.get(pos, 1.0)
    assist_conv = rates.get("assist_conv") or XA_SCALE.get(pos, 1.0)
    out["goals"] = mix(goal_conv * tot["xg"], rates["goals"], k)
    out["assists"] = mix(assist_conv * tot["xa"], rates["assists"], k)
    out["saves"] = mix(tot["saves"], rates["saves"], SAVES_PAST_AS_MATCHES)
    out["bonus"] = mix(tot["bonus"], rates["bonus"], k)
    if pos != POS_ID["GKP"]:
        measured = rates.get("dc") is not None and not low_conf
        past_dc = rates["dc"] if rates.get("dc") is not None else DC_PRIOR.get(pos, 0.0)
        out["dc"] = mix(tot["dc"], past_dc, k if measured else GUESSED_DC_AS_MATCHES)
    out["this_season_matches"] = round(played, 1)
    return out


# Midfielders' goal, assist and bonus rates, after blending, keep this share of
# their distance from the position average. 1.0 changes nothing, and is the
# default. `--mid-pull 0.7` on fpl_solve, fpl_ceiling and `fpl_track record`
# tries a stronger pull. It squeezes only the top of the board: an average
# midfielder doesn't move.
#
# Why it exists: over GW3-7 the model's top 8 midfielders each week (40
# player-weeks) were projected 5.95 points and scored 3.73. Defenders, forwards
# and keepers at the top all scored within 7% of projection. Our 11 midfield
# picks were projected 122, counting the captain twice, and scored 42 - the
# whole of a 16-points-a-week shortfall. The parts that fell short were goals
# (-0.66 a match), bonus (-0.31) and assists (-0.22).
#
# Why it is not the default: nothing out of sample supports it. Refitting
# RATE_PRIOR_MINUTES on past seasons, judged on the top tenth of midfielders,
# found the current pull about right (goals 12% high, assists 15% low, bonus 5%
# high). Refitting PAST_SEASONS_AS_MATCHES point in time on GW3-7 found 4 and 8
# tied and lower values worse, at the top of the midfield and across everyone.
# It is now 4; the replay table below was run at 8.
# On the expected-goals scale the top fifth of midfielders were only 7% high,
# so most of the gap is finishing and one bad season for a few elite players.
# Replaying GW3-7 with this model on each week's committed data:
#
#   pull              1.0     0.8     0.6     0.4
#   points            240     227     256     254
#   league points       2       1       2       2
#
# Not steady, and judged on the same five weeks that raised it. Re-check at GW10 with `fpl_track.py report`, which prints the shortfall by
# position.
#
# Promoted to 0.6 at GW10 (2026-11-06), as the GW10 re-check said to if the gap
# held. Through GW8 the recommended midfielders were projected 164.8, captain
# counted twice, and scored 82; forwards were +22.9 and defenders +8.7. Of 17
# midfield picks, one beat his projection (Fernandes, GW2 hat-trick) and 14
# scored 4 or fewer. 0.6 is the best value in the replay above. Re-check at
# GW15; `--mid-pull 1.0` restores the old behaviour.
MID_RATE_PULL = 0.6


def _pull_midfield_top(rates, pos):
    if pos != POS_ID["MID"] or MID_RATE_PULL == 1.0:
        return rates
    out = dict(rates)
    for stat in ("goals", "assists", "bonus"):
        mean = RATE_PRIOR_MEAN[pos][stat]
        if out[stat] > mean:
            out[stat] = mean + MID_RATE_PULL * (out[stat] - mean)
    return out


def scoring_rates(p):
    """Per-90 rates: past seasons, or a price guess without them, with this
    season blended in. Returns (rates, low_conf), where low_conf means no
    Premier League record before this season.

    Shared with fpl_ceiling.player_rates so the two cannot drift apart.
    """
    rates = _rates_from_history(p)
    low_conf = rates is None
    if low_conf:
        rates = _price_prior(p)
    rates = _blend_this_season(rates, p, low_conf)
    return _pull_midfield_top(rates, p["position"]), low_conf


# Goals conceded costs a point for every second goal let in during a match.
GOALS_PER_CONCEDE_PENALTY = 2

# Saves pay a point for every third save in a match, not a point each. The
# scoring config reads `"saves": 1`, which is easy to read as one point per
# save; the engine means one point per SAVES_PER_POINT saves. Checked against
# the GW1 scoring breakdown for all 20 starting keepers: 20 of 20 match one per
# three, 0 of 20 match one each. Tzolakis made five saves and was given one
# point for them, doubled to two by the twist.
#
# This matters more than it sounds. Keepers averaged 2.95 saves a match in GW1,
# so a point per save adds about two points to every keeper every week - enough
# to put five of them in the model's top twenty and one at the very top.
SAVES_PER_POINT = 3


def _expected_floor_units(lam, per):
    """Expected value of floor(N / per) where N is Poisson with mean lam.

    Both saves and goals conceded pay per whole block within a single match and
    round down, so neither can be worked out from a season total - a keeper
    making two saves in each of twenty matches earns nothing, while the season
    total of forty suggests thirteen points. The expectation has to be taken
    over a per-match distribution.
    """
    if lam <= 0:
        return 0.0
    total, term = 0.0, math.exp(-lam)
    for k in range(0, 30):
        if k:
            term *= lam / k
        total += (k // per) * term
    return total


def _expected_concede_units(cs_prob):
    """Expected number of conceding penalties in one match.

    The rounding is the whole problem here. The penalty applies per match, not
    per season, and it rounds down - so a defender letting in exactly one goal in
    each of twenty matches loses nothing at all, while the season total of twenty
    would suggest ten points lost. Dividing season totals gets this badly wrong,
    so the expectation has to be taken over a per-match distribution.

    Goals conceded are treated as Poisson at the rate implied by the clean sheet
    probability, which is itself derived from the same per-fixture rate, so the
    two can never contradict each other.
    """
    lam = -math.log(max(cs_prob, 1e-6))
    return _expected_floor_units(lam, GOALS_PER_CONCEDE_PENALTY)


def _poisson_at_least(k, lam):
    """Chance of at least k defensive actions in a match, given a per-90 rate.

    Defensive contribution is a threshold award, so what matters is how often a
    player clears the bar, not their average. A player averaging 9.5 actions is
    worth far more than one averaging 5, and far less than double one averaging
    4.75 - the average alone cannot express that, but this can.

    Poisson treats the variance as equal to the mean. Real match-by-match counts
    are more spread out than that, which means this slightly understates players
    sitting just below the threshold and overstates those just above it. Good
    enough to rank on, and it can be replaced with real per-match counts from
    event/<n>/live once a few gameweeks of 2026/27 exist.
    """
    if lam <= 0:
        return 0.0
    term, cumulative = math.exp(-lam), math.exp(-lam)
    for i in range(1, k):
        term *= lam / i
        cumulative += term
    return max(0.0, min(1.0, 1.0 - cumulative))


# How much of a match a player is expected to be on the pitch for.
#
# STARTER_MINUTES_SHARE is the ceiling: a player who definitely starts still
# does not average a full match, because some starters come off. Everything
# below it is about how much to believe the expected eleven in starters.json,
# which is a hand-checked guess rather than a fact.
#
# GW1 measured that guess. Of the 214 players it named, only 70% played an hour
# and 14% did not play at all - and the misses were not spread evenly. They
# concentrated almost entirely among players the market had no interest in:
#
#     ownership   named in XI   share of a match actually played
#      under 1%        68                 0.47
#         1-2%        40                 0.74
#         2-5%        43                 0.75
#        5-10%        26                 0.83
#       10-25%        25                 0.86
#      over 25%        12                 0.97
#
# Every one of the eight top-30 picks that failed to start was named in the XI
# file and owned by under 3% of managers. So ownership is the check on the XI
# file that was missing: it is a few million managers voting on who plays, and
# in GW1 it was right where the hand-drafted eleven was wrong.
#
# The curves below are fitted to those bands by weighted least squares, with the
# ceiling pinned at STARTER_MINUTES_SHARE. Fitted on one gameweek - re-fit them
# once there are three or four, and expect the numbers to move.
XI_SHARE_FLOOR = 0.41
XI_SHARE_SCALE = 2.3

# Same idea for a player the XI file leaves out. The current-season evidence is
# thinner here: only three ownership bands had enough players to fit, and none
# of them above 3% owned, so the top of this curve is extrapolation. It replaces
# a flat 0.30 that was not fitted to anything at all, and it fixes an obvious
# failure - Odegaard, 10.6% owned and plainly an Arsenal starter, was left out
# of the drafted eleven and projected at 0.87 points.
BENCH_SHARE_FLOOR = 0.19
BENCH_SHARE_SCALE = 10.4

# Below this ownership, a naming in the expected eleven is worth saying out loud
# rather than quietly discounting. Set where the GW1 misses stopped: all eight
# of the top-30 picks that failed to start were under 3% owned.
XI_OWNERSHIP_WARN = 3.0

STARTER_MINUTES_SHARE = 0.92

# Once this season has finished gameweeks, an outfield player's playing time
# comes from his minutes rather than from the drafted eleven and ownership. His
# recency-weighted share of this season's minutes (fpl_starters.season_share)
# is blended with his past seasons, and this season's weight is n / (n + this),
# where n is the number of finished gameweeks. At 1 that is 80% this season by
# GW5 and 91% by GW10, so a good player from last season who has started slowly
# is not written off - the part James asked to keep on 2026-09-18.
#
# Measured before adopting, predicting each player's share of GW3 and GW4 from
# the data as it stood before the week. Average miss in share of a match:
#   ownership and past seasons (the rule this replaced)  0.268  0.275
#   this season only                                     0.179  0.197
#   this blend at 1                                      0.208  0.211
#   this blend at 2                                      0.228  0.225
# This season alone was more accurate still. The blend gives up a little of
# that to keep past seasons in play. Points picked were within noise across
# all of them over two weeks, so re-check once there are more.
#
# Keepers are left out on purpose: exactly one plays, so a new first choice
# has almost no minutes to go on and the eleven still decides.
SEASON_PRIOR_GAMES = 1

# How fast the projection forgets old minutes: each gameweek back counts this
# many times the one after it. The drafted eleven keeps the slower
# fpl_starters.RECENCY_DECAY (0.6), so one rest does not drop a regular from
# the file. The projection wants the faster one.
#
# Why: players breaking into a side were under-rated on minutes, and the league
# rivals were picking them. Measured 2026-12-04, point in time over GW6-13.
# A "riser" started last week after at most one start in the four before
# (299 player-weeks, e.g. Ngumoha, Manzambi):
#
#   decay   average miss, everyone   average miss, risers   risers given   risers played   replay pts
#   0.8          0.206                    0.397                 0.39            0.60            261
#   0.6          0.197                    0.365                 0.48            0.60            269
#   0.45         0.192                    0.341                 0.55            0.60            282
#   0.3          0.187                    0.327                 0.63            0.60            256
#   0.2          0.186                    0.322                 0.68            0.60            251
#
# Misses are in share of a match. Replay points are base scoring with the
# twists stripped, so the squad rules of restricted weeks are ignored and the
# column is noisy. 0.45 is where all three columns agree; below it the risers
# are over-rated. The same check found the rivals' picks that this model
# ranked outside its top 40 (109 of them) were given 0.65 of a match and played
# 0.81, while their points per match played came in under projection (3.55
# against 3.92). So the gap is minutes, not scoring rate. Re-check at GW18.
PLAYING_TIME_DECAY = 0.45


def _season_minutes_share(p, data):
    """This season's recency-weighted share of minutes, and how many gameweeks
    it rests on. None before any gameweek has finished."""
    import fpl_starters  # it imports this module, so it cannot sit at the top
    n = fpl_starters.finished_gameweeks(data)
    if n <= 0:
        return None
    return fpl_starters.season_share(p, n, data, PLAYING_TIME_DECAY), n


def playing_share(p, history_share, low_conf, named, confirmed_teams, data):
    """Share of this match the player is expected to play.

    Returns (share, from_season). from_season is True when the share came from
    this season's minutes, which tells _demote_squad_players not to discount
    the player a second time for being left out of the eleven.

    Shared with fpl_ceiling.player_rates so the two cannot drift apart.
    """
    if p["team"] in confirmed_teams:
        # Team news, not a draft. A published sheet answers the question
        # outright. Players left off it are made substitutes in
        # _demote_squad_players.
        return (STARTER_MINUTES_SHARE if named else history_share), False
    if p["position"] != POS_ID["GKP"] and data is not None:
        season = _season_minutes_share(p, data)
        if season is not None:
            frac, n = season
            now = STARTER_MINUTES_SHARE * frac
            if low_conf:
                # No Premier League past, so there is nothing to blend with.
                return now, True
            w = n / (n + SEASON_PRIOR_GAMES)
            return w * now + (1 - w) * min(history_share, STARTER_MINUTES_SHARE), True
    if named:
        # Pre-season, and keepers. Ownership can lift a named player but never
        # push him below his own record: it follows attacking returns rather
        # than starts, so holding midfielders and defensive full-backs who play
        # every week are barely owned.
        return max(history_share, start_share(p.get("owned"), True)), False
    return history_share, False


def start_share(owned, named_in_xi):
    """Share of a match a player is expected to play, given how many managers own him.

    Saturating rather than linear: the difference between 0.5% and 3% owned says
    a great deal about whether someone starts, and the difference between 20%
    and 40% says almost nothing.
    """
    own = max(0.0, owned or 0.0)
    floor_, scale = (
        (XI_SHARE_FLOOR, XI_SHARE_SCALE) if named_in_xi
        else (BENCH_SHARE_FLOOR, BENCH_SHARE_SCALE)
    )
    return floor_ + (STARTER_MINUTES_SHARE - floor_) * (1 - math.exp(-own / scale))

# Ownership uplift for players with no Premier League record. Capped so a
# bandwagon cannot run away with a projection that is already a guess.
OWNERSHIP_CAP = 30.0
OWNERSHIP_UPLIFT = 0.5


def _price_prior(p):
    """Fallback for players with no Premier League history.

    Price is the game's own estimate of expected output, so it is the least-bad
    prior available. Deliberately conservative - these are flagged low-confidence
    in the output.
    """
    cost = p["cost"]
    pts90 = 1.8 + max(0, cost - 40) / 10.0 * 0.45
    # Price is the game's guess before a ball is kicked; ownership is money
    # main-game managers actually committed after seeing pre-season. A heavily
    # owned player with no Premier League record is one the market expects to
    # return, and price alone missed that - it marked Tzolis (24.7% owned,
    # confirmed Arsenal starter) as an unknown and left him out of GW1.
    # This factor is a judgement, not a measured one. Re-fit it against real
    # returns once a few gameweeks of 2026/27 exist.
    owned = min(p.get("owned") or 0.0, OWNERSHIP_CAP)
    pts90 *= 1.0 + owned / OWNERSHIP_CAP * OWNERSHIP_UPLIFT
    pos = p["position"]
    if pos == 4:
        goals, assists = pts90 * 0.075, pts90 * 0.045
    elif pos == 3:
        goals, assists = pts90 * 0.055, pts90 * 0.055
    elif pos == 2:
        goals, assists = pts90 * 0.020, pts90 * 0.030
    else:
        goals, assists = 0.0, 0.0
    return {
        "goals": goals,
        "assists": assists,
        "saves": 3.0 if pos == 1 else 0.0,
        "bonus": pts90 * 0.10,
        "dc": DC_PRIOR.get(pos, 0.0),
        "minutes_share": 0.55,
        "low_confidence": True,
    }


def _availability(p):
    """0-1 multiplier for injury / suspension / rotation risk."""
    status = p.get("status")
    if status in ("i", "s", "u", "n"):  # injured, suspended, unavailable, not in squad
        return 0.0
    chance = p.get("chance_next")
    if chance is not None:
        return chance / 100.0
    if status == "d":  # doubtful with no percentage given
        return 0.5
    return 1.0


# Chance of coming OFF THE BENCH this week, for GW11's "Make the Call" (a
# substitute's points are tripled). A sub appearance is a finished gameweek with
# minutes but no start. The estimate is the player's own recent rate - the last
# SUB_WINDOW gameweeks, each counting SUB_RECENCY_DECAY times the one after it -
# plus SUB_PRIOR_WEIGHT matches at the league-wide rate.
#
# Fitted 2026-11-13 by predicting each of GW6-10 from the weeks before it, all
# 566 players (Brier score, lower is better):
#   decay 0.6, last 6, prior 1    0.1106   <- chosen
#   decay 0.6, last 5, prior 0.5  0.1135
#   decay 0.8, last 8, prior 1    0.1126
#   flat,      last 9, prior 1    0.1186
# Calibrated at the top: players given 0.6-0.7 came on 66% of the time, 0.7+
# came on 58%. Nobody is a certain sub - the best rate seen is about two in three.
#
# A league-wide sub appearance lasted 17.7 minutes on average (876 of them,
# GW1-10), so SUB_MINUTES is 18. Late goals are not modelled as likelier than
# early ones.
SUB_RECENCY_DECAY = 0.6
SUB_WINDOW = 6
SUB_PRIOR_WEIGHT = 1.0
SUB_MINUTES = 18


def _league_sub_rate(data):
    rate = data.get("_league_sub_rate")
    if rate is None:
        gws = data.get("finished_gameweeks") or []
        hits = n = 0
        for p in data["players"]:
            for g in gws:
                n += 1
                if (p.get("gw_minutes") or {}).get(str(g), 0) > 0 and not (p.get("gw_starts") or {}).get(str(g), 0):
                    hits += 1
        rate = hits / n if n else 0.1
        data["_league_sub_rate"] = rate
    return rate


def sub_probability(p, data):
    """Chance this player comes on as a substitute, before fitness."""
    gws = sorted(data.get("finished_gameweeks") or [])[-SUB_WINDOW:]
    mins = p.get("gw_minutes") or {}
    starts = p.get("gw_starts") or {}
    num = den = 0.0
    w = 1.0
    for g in reversed(gws):
        if mins.get(str(g), 0) > 0 and not starts.get(str(g), 0):
            num += w
        den += w
        w *= SUB_RECENCY_DECAY
    return (num + SUB_PRIOR_WEIGHT * _league_sub_rate(data)) / (den + SUB_PRIOR_WEIGHT)


def project(data, scoring, starters=None):
    """Expected Challenge points this gameweek, per player."""
    # The confirmed eleven is read here as well as in _demote_squad_players.
    # That function only ever pushes players down; this pushes named starters
    # up, which is the half that was missing.
    xi = set()
    for codes in ((starters or {}).get("expected_xi") or {}).values():
        xi.update(int(c) for c in codes)
    confirmed_teams = set((starters or {}).get("confirmed") or {})

    fixtures = data["fixtures"]
    by_team = {}
    for f in fixtures:
        by_team.setdefault(f["home"], []).append((f, True))
        by_team.setdefault(f["away"], []).append((f, False))
    goal_rates = fixture_goal_rates(data)

    goal_pts = {POS_ID[k]: v for k, v in scoring["goals_scored"].items()}
    cs_pts = {POS_ID[k]: v for k, v in scoring["clean_sheets"].items()}
    assist_pts = scoring.get("assists", 3)
    save_pts = scoring.get("saves", 1)
    appearance = scoring.get("long_play", 2)
    dc_pts = {POS_ID[k]: v for k, v in (scoring.get("defensive_contribution") or {}).items()}
    concede_pts = {POS_ID[k]: v for k, v in (scoring.get("goals_conceded") or {}).items()}
    obox = obox_model(data, scoring)
    drib = dribble_model(data, scoring)
    cross = cross_model(data, scoring)

    # Each eleven's summed goal rates, for sharing out winning goals. They can
    # run well past the team's own expected goals - United's came to 2.82
    # against 1.81 in GW6 - and a win has only one winning goal, so shares are
    # taken of whichever is larger. fpl_ceiling normalises its scorer draw the
    # same way, which is what kept the two in step.
    xi_goal_rate = {}
    if any(winning_goal_pts(scoring, pos) for pos in POS_NAME):
        for p in data["players"]:
            if p["code"] in xi:
                xi_goal_rate[p["team_id"]] = (xi_goal_rate.get(p["team_id"], 0.0)
                                              + scoring_rates(p)[0]["goals"])

    out = []
    for p in data["players"]:
        avail = _availability(p)
        rates, low_conf = scoring_rates(p)

        # A named starter plays more of this match than his season-long record
        # suggests. minutes_share is a share of 38 games, so a player who spent
        # last year on the bench drags that share into a week he is named to
        # start - it cut Trafford, Leeds' number one, to 27% of his projection
        # and made him unpickable.
        #
        # How much more depends on whether the market agrees he starts. A naming
        # nobody owns is worth much less than a naming everybody owns, which is
        # what start_share() encodes.
        #
        # Still raise, never lower. Ownership can stop a naming lifting a player
        # much, but it must not push him below what his own minutes record
        # supports, because ownership follows attacking returns rather than
        # starts - holding midfielders and defensive full-backs play every week
        # and are barely owned. Lowering as well as raising scored the same
        # squad in GW1 and ranked slightly better, but it would have punished
        # exactly those players, so it is not worth the trade.
        #
        # Once this season has minutes, outfield players take their playing time
        # from those instead - see SEASON_PRIOR_GAMES.
        history_share = rates["minutes_share"]
        confirmed_starter = p["code"] in xi
        rates = dict(rates)
        rates["minutes_share"], from_season = playing_share(
            p, history_share, low_conf, confirmed_starter, confirmed_teams, data
        )

        games = by_team.get(p["team_id"], [])
        total, notes = 0.0, []
        # Points from one appearance off the bench, before any twist: the
        # short-play point, plus goals, assists, bonus and long-range shots for
        # SUB_MINUTES of the match. No clean sheet (that needs 60 minutes), no
        # concede penalty, and defensive contribution is out of reach.
        sub_pts = 0.0
        sub_share = SUB_MINUTES / 90.0
        for f, is_home in games:
            fr = goal_rates[(f["home"], f["away"])]
            atk = fr["home_attack"] if is_home else fr["away_attack"]
            sp = scoring.get("short_play", 1)
            sp += sub_share * (rates["goals"] * atk * goal_pts.get(p["position"], 0)
                               + rates["assists"] * atk * assist_pts
                               + rates["bonus"])
            if obox:
                sp += sub_share * obox_points_per_90(p, obox) * atk
            sub_pts += sp
        for f, is_home in games:
            fr = goal_rates[(f["home"], f["away"])]
            atk = fr["home_attack"] if is_home else fr["away_attack"]
            cs_prob = clean_sheet_prob(fr["away_goals"] if is_home else fr["home_goals"])

            pos = p["position"]
            pts = appearance
            pts += rates["goals"] * atk * goal_pts.get(pos, 0)
            pts += rates["assists"] * atk * assist_pts
            pts += cs_prob * cs_pts.get(pos, 0)
            if pos == 1:
                pts += _expected_floor_units(rates["saves"], SAVES_PER_POINT) * save_pts
            # Goals conceded hits keepers and defenders alike. Previously only
            # keepers carried it, and as a flat guess rather than the real
            # per-match rounding.
            if concede_pts.get(pos):
                pts += _expected_concede_units(cs_prob) * concede_pts[pos]
            # Defensive contribution: chance of clearing the threshold this
            # match, times the points for doing so. Worth 2 every week, and the
            # game can raise it - "The Shield" in GW5 makes it 10.
            threshold = DC_THRESHOLD.get(pos)
            if threshold and dc_pts.get(pos):
                dc_rate = rates.get("dc")
                if dc_rate is None:
                    dc_rate = DC_PRIOR.get(pos, 0.0)
                pts += _poisson_at_least(threshold, dc_rate) * dc_pts[pos]
            # Winning goal: the goal that puts a side one ahead of the
            # opponent's final total, so every win has exactly one. Each goal's
            # scorer is drawn independently, so the chance it is this player's
            # is his share of the team's expected goals, whichever goal it is.
            # Worth 0 in normal weeks; GW6's "Matchwinner" makes it 10.
            wg = winning_goal_pts(scoring, pos)
            if wg:
                team_goals = fr["home_goals"] if is_home else fr["away_goals"]
                opp_goals = fr["away_goals"] if is_home else fr["home_goals"]
                scorers = max(team_goals, xi_goal_rate.get(p["team_id"], 0.0) * atk)
                share = min(1.0, rates["goals"] * atk / scorers) if scorers > 0 else 0.0
                pts += win_prob(team_goals, opp_goals) * share * wg
            # Long-range shots: worth 0 in normal weeks; GW10's "Spectacular"
            # pays for them. Scaled by the opponent's defence like goals.
            if obox:
                pts += obox_points_per_90(p, obox) * atk
            # Dribbles: worth 0 in normal weeks. Not scaled by the opponent;
            # nothing fitted says a weak side concedes more dribbles.
            if drib:
                pts += dribble_points_per_90(p, drib)
            if cross:
                pts += cross_rate_per_90(p, cross) * cross["per"]
            pts += rates["bonus"]
            total += pts * rates["minutes_share"]

        exp = total * avail
        out.append(
            {
                **p,
                "expected": round(exp, 3),
                "base_expected": round(exp, 3),
                "multiplier": 1.0,
                "low_confidence": low_conf,
                "n_fixtures": len(games),
                "available": avail,
                "backup_keeper": False,
                "depth_rank": None,
                "confirmed_starter": confirmed_starter,
                "from_team_sheet": p["team"] in confirmed_teams,
                "minutes_share": round(rates["minutes_share"], 3),
                "history_minutes_share": round(history_share, 3),
                "minutes_from_season": from_season,
                "this_season_matches": rates.get("this_season_matches", 0.0),
                "sub_prob": round(sub_probability(p, data), 3),
                "sub_points": round(sub_pts, 3),
                "sub_bonus": 0.0,
            }
        )

    _demote_squad_players(out, starters)
    return out


def load_starters():
    """Confirmed starting elevens, if someone has reviewed them."""
    path = os.path.join(DATA, "starters.json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return None


# A player who moved club within this many days has a prior-season minutes
# record that describes a different job at a different club.
RECENT_MOVE_DAYS = 400

# Below this ownership, the market is saying it does not expect a starter.
UNRATED_OWNERSHIP = 2.0


def _demote_squad_players(players, starters=None):
    """Scale down players whose minutes history describes a job they no longer have.

    Two different problems, handled two different ways.

    Goalkeepers are structural: exactly one plays, so every keeper below first
    choice at his club is cut hard, to 12%. First choice is decided on price,
    with ownership only breaking ties. Ownership alone gets this badly wrong,
    because main-game managers buy the cheapest available keeper as bench fodder
    precisely so they never have to play him - so the most-owned keeper at a club
    is often the £4.0m reserve. That pattern picked Dubravka over Kinsky at
    Tottenham, and the same mistake at Coventry, Hull and Ipswich. Price does not
    have that flaw: the game prices keepers on expected returns, and price alone
    identifies the right starter at all twenty clubs.

    Outfield players are not structural, and ranking them by ownership does not
    work. Ownership tracks attacking returns rather than starts, so holding
    midfielders and defensive full-backs who play every single week sit near the
    bottom of their club's ownership table. Ranking that way demoted Odegaard,
    Rodri, Zubimendi and Mac Allister, which is plainly wrong.

    So outfield demotion targets only the case that actually misleads the model:
    a player who has recently changed club, carries a big minutes record from
    somewhere else, and whom the market does not rate as a starter at the new
    club. Everyone settled at their club keeps their projection, however
    unfashionable they are.
    """
    today = datetime.now(timezone.utc)

    # An explicit starting eleven beats every heuristic below, so when one
    # exists it is used on its own and the guesswork is skipped entirely.
    xi = set()
    for codes in ((starters or {}).get("expected_xi") or {}).values():
        xi.update(int(c) for c in codes)
    confirmed_teams = set((starters or {}).get("confirmed") or {})

    # A named eleven holding someone who cannot play is really a named ten, and
    # the club is starting somebody who was left out. So "not named" is weaker
    # evidence at that club, in proportion to how many places are open.
    #
    # Nothing here decides who replaces whom - the file does not know that, and
    # guessing it by hand is what this is meant to avoid. Each open place is
    # shared among the players left out, weighted by how much each has played
    # before, so a regular starter absorbs more of it than a fringe player. The
    # cost of leaving it alone is that the actual replacement stays marked down
    # to a substitute's minutes while an injured man holds his place.
    fill = {}
    open_keeper = set()
    if xi:
        by_club = {}
        for p in players:
            by_club.setdefault(p["team"], []).append(p)
        for club, squad in by_club.items():
            named = [q for q in squad if q["code"] in xi]
            gap = sum(1 for q in named if (q.get("available") or 0) <= 0)
            if not gap:
                continue
            if any(q["position"] == POS_ID["GKP"] and (q.get("available") or 0) <= 0
                   for q in named):
                open_keeper.add(club)
            pool = [q for q in squad
                    if q["code"] not in xi and (q.get("available") or 0) > 0
                    and q["position"] != POS_ID["GKP"]]
            w = {q["code"]: (q.get("history_minutes_share")
                             or q.get("minutes_share") or 0.0) for q in pool}
            total_w = sum(w.values())
            if total_w <= 0:
                continue
            for q in pool:
                fill[q["code"]] = min(1.0, gap * w[q["code"]] / total_w)

    if xi:
        for p in players:
            if p["code"] in xi:
                continue
            # Left out of a published team sheet is a fact, not the weak
            # evidence the rest of this function is written to hedge. All the
            # care below exists because a drafted eleven can simply have missed
            # someone; a confirmed one cannot. He is a substitute, so leave him
            # the few minutes a substitute plays and stop reasoning about it.
            if p["team"] in confirmed_teams:
                p["expected"] = round(p["expected"] * 0.08, 3)
                p["minutes_share"] = 0.08
                p["not_expected_to_start"] = True
                continue
            # Keepers stay a flat cut, because they are structural: exactly one
            # plays, so a keeper the eleven leaves out is the reserve and that
            # is the end of it. Ownership adds nothing to a binary fact.
            if p["position"] == POS_ID["GKP"]:
                # Exactly one keeper plays, so a keeper left out is the reserve
                # - unless the named one cannot play, in which case the reserve
                # is the keeper and cutting him is the error.
                if p["team"] in open_keeper:
                    continue
                p["expected"] = round(p["expected"] * 0.12, 3)
                p["not_expected_to_start"] = True
                p["backup_keeper"] = True
                continue
            # His playing time already comes from this season's minutes, which
            # are what the eleven was drafted from. Discounting him again for
            # being left out would count the same evidence twice.
            if p.get("minutes_from_season"):
                continue
            # Outfield is not binary. Being left out of a drafted eleven is
            # weak evidence, and it gets weaker the more managers own the
            # player - at some point it stops meaning "benched" and starts
            # meaning "the draft missed him". Scale to the fitted share for an
            # unnamed player rather than cutting everyone by the same 0.30.
            hist = p.get("history_minutes_share") or p.get("minutes_share") or 0.0
            target = min(hist, start_share(p.get("owned"), False))
            q = fill.get(p["code"], 0.0)
            if q > 0:
                # Blend towards a starter's minutes by however much of an open
                # place this player is carrying.
                target = (1 - q) * target + q * max(
                    hist, start_share(p.get("owned"), True)
                )
                p["fills_open_slot"] = round(q, 3)
            factor = target / hist if hist > 0 else 0.30
            p["expected"] = round(p["expected"] * factor, 3)
            p["minutes_share"] = round(target, 3)
            p["not_expected_to_start"] = True
        return

    keepers_by_team = {}
    for p in players:
        if p["position"] == POS_ID["GKP"]:
            keepers_by_team.setdefault(p["team_id"], []).append(p)

    for keepers in keepers_by_team.values():
        # Most expensive first; ownership breaks ties between equally priced
        # keepers, which is what separates Kinsky from Vicario at Tottenham.
        keepers.sort(key=lambda p: (-p["cost"], -(p.get("owned") or 0.0)))
        for rank, p in enumerate(keepers):
            if rank == 0:
                continue
            p["expected"] = round(p["expected"] * 0.12, 3)
            p["backup_keeper"] = True
            p["depth_rank"] = rank + 1

    for p in players:
        if p["position"] == POS_ID["GKP"]:
            continue
        # No history means the projection already rests on a cautious price
        # prior, so there is nothing inflated to correct.
        if p["low_confidence"]:
            continue
        # This season's minutes already show whether he plays for his new club.
        if p.get("minutes_from_season"):
            continue
        if (p.get("owned") or 0.0) >= UNRATED_OWNERSHIP:
            continue
        if not _moved_recently(p, today):
            continue
        p["expected"] = round(p["expected"] * 0.5, 3)
        p["rotation_risk"] = True


def _moved_recently(p, today):
    joined = p.get("team_join_date")
    if not joined:
        return False
    try:
        d = datetime.strptime(joined, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    return (today - d).days <= RECENT_MOVE_DAYS


# ---------------------------------------------------------------- the twist


def apply_twist(players, twist, team_ids):
    """Apply the weekly rule change.

    The twist file is deliberately declarative rather than executable code, so a
    bad week's parse cannot do anything worse than pick a poor team.

    Supported keys:
      player_multipliers: [{factor, teams?, team_join_date_after?,
                            team_join_date_before?, positions?, player_codes?}]
      Both dates are inclusive ISO dates. A player with no join date never
      matches either.
      scoring_multipliers: {goals_scored: 2, assists: 2, ...}  (approximate)
      substitute_factor: 3   - a player's points are multiplied by this in a
                               match he comes on as a substitute (GW11).
    """
    if not twist:
        return players

    # The base projection already counts a sub appearance once, through the
    # minutes share. The twist adds (factor - 1) more of it, weighted by the
    # chance he comes off the bench and his fitness.
    sf = twist.get("substitute_factor")
    if sf and sf != 1:
        for p in players:
            bonus = (sf - 1) * p.get("sub_prob", 0.0) * p.get("sub_points", 0.0) * p.get("available", 1.0)
            p["sub_bonus"] = round(bonus, 3)
            p["expected"] = round(p["expected"] + bonus, 3)

    # Scoring multipliers are applied approximately, by scaling the share of a
    # player's projection that comes from the affected stat.
    # Prefer scoring_overrides in the twist file, which replaces a scoring value
    # outright and is exact. scoring_multipliers below is the rough fallback for
    # stats the projection does not model directly.
    sm = twist.get("scoring_multipliers") or {}
    if sm:
        share = {"goals_scored": 0.42, "assists": 0.22, "clean_sheets": 0.20,
                 "saves": 0.25, "bonus": 0.10}
        boost = 1.0
        for stat, mult in sm.items():
            boost += share.get(stat, 0.1) * (mult - 1)
        for p in players:
            p["expected"] = round(p["expected"] * boost, 3)
            p["multiplier"] *= boost

    for rule in twist.get("player_multipliers") or []:
        factor = rule.get("factor", 1.0)
        teams = set(rule.get("teams") or [])
        after = rule.get("team_join_date_after")
        before = rule.get("team_join_date_before")
        positions = set(rule.get("positions") or [])
        codes = set(rule.get("player_codes") or [])
        for p in players:
            if teams and p["team"] not in teams:
                continue
            if after and not (p.get("team_join_date") or "") >= after:
                continue
            # Compare the date part only, so a timestamp on the cutoff day
            # still counts as on it.
            if before and not "" < (p.get("team_join_date") or "")[:10] <= before:
                continue
            if positions and POS_NAME[p["position"]] not in positions:
                continue
            if codes and p["code"] not in codes:
                continue
            p["expected"] = round(p["expected"] * factor, 3)
            p["multiplier"] *= factor
    return players


# ---------------------------------------------------------------- constraints


def constraints(data, twist=None):
    """Merge base rules with this gameweek's overrides.

    One trap here. The game's formation picker lists outfield shapes only -
    2-2-1, 3-1-1 and so on - and those sum to squad size minus one, because a
    goalkeeper is always required and is not part of the formation. The API's
    element_types override mirrors the picker, so it lists DEF/MID/FWD and omits
    GKP entirely. Taken literally that reads as "no goalkeeper allowed", which
    produces an illegal team. The keeper has to be added back.
    """
    base = dict(data["base_rules"])
    ov = data["event"].get("overrides") or {}
    base.update({k: v for k, v in (ov.get("rules") or {}).items() if v is not None})

    ets = ov.get("element_types")
    if ets:
        # A week that fixes the formation gives an exact squad_select and leaves
        # the min and max null. GW17 (3-1-1 only) was the first; reading only
        # the bounds left every position at zero and no legal squad.
        allowed = {}
        for t in ets:
            lo, hi = t.get("squad_min_select"), t.get("squad_max_select")
            exact = t.get("squad_select")
            if lo is None and hi is None and exact is not None:
                lo = hi = exact
            allowed[t["id"]] = (lo or 0, hi or 0)
    else:
        # No override - fall back to the standard 15-player shape.
        allowed = {1: (2, 2), 2: (5, 5), 3: (5, 5), 4: (3, 3)}

    if POS_ID["GKP"] not in allowed:
        allowed[POS_ID["GKP"]] = (1, 1)

    # Escape hatch: if a gameweek ever really does ban keepers, or changes the
    # position bounds in a way the API does not express, the twist file can say
    # so - e.g. "positions": {"GKP": [0, 0]}.
    for name, bounds in ((twist or {}).get("positions") or {}).items():
        allowed[POS_ID[name]] = tuple(bounds)
    allowed = {k: v for k, v in allowed.items() if v[1] > 0}

    return {
        "size": base.get("squad_squadsize", 15),
        "budget": base.get("squad_total_spend", 1000),
        "club_limit": base.get("squad_team_limit", 3),
        "positions": allowed,
    }


# ---------------------------------------------------------------- optimiser


def solve(players, con, forced=(), banned=(), captain_bonus=True):
    """Best legal squad. Returns (true_score, picks, captain_code) or None.

    Budget is handled by charging a penalty per unit of cost rather than by
    tracking spend as a dimension of the dynamic program. Tracking spend makes
    the state space explode; charging for it keeps every solve fast. The penalty
    is raised until the squad comes in under budget.

    Every Challenge gameweek so far has run with an unlimited budget, in which
    case the penalty is zero and the result is exactly optimal.
    """
    pool = [p for p in players if p["code"] not in set(banned)]
    pool = [p for p in pool if p["position"] in con["positions"]]
    if not pool:
        return None

    if not _budget_binds(pool, con):
        return _best_captained(pool, con, forced, 0.0, captain_bonus)

    # Raise the cost penalty until the squad fits. Higher penalty -> cheaper
    # squad, so the smallest penalty that fits is the one that gives up least.
    lo, hi, best = 0.0, 1.0, None
    for _ in range(20):
        r = _best_captained(pool, con, forced, hi, captain_bonus)
        if r and _cost(r[1]) <= con["budget"]:
            break
        hi *= 2
    else:
        return None

    for _ in range(14):
        mid = (lo + hi) / 2
        r = _best_captained(pool, con, forced, mid, captain_bonus)
        if r and _cost(r[1]) <= con["budget"]:
            best, hi = r, mid
            # Once the squad spends nearly the whole budget there is nothing
            # left to gain from a finer penalty, so stop early.
            if con["budget"] - _cost(r[1]) <= 2:
                break
        else:
            lo = mid
    return best


def _cost(picks):
    return sum(p["cost"] for p in picks)


def _budget_binds(pool, con):
    """True if the budget could actually stop us picking the best players."""
    costs = sorted((p["cost"] for p in pool), reverse=True)[: con["size"]]
    return con["budget"] < sum(costs)


def _best_captained(pool, con, forced, penalty, captain_bonus=True):
    """Best squad with one player captained, found by branch and bound.

    Captaincy doubles one player, which the dynamic program cannot track (it
    would need the max over the chosen set). So each candidate captain is forced
    in turn. Forcing a captain can only ever score the uncaptained best plus that
    captain's own value, so once that ceiling drops below the best squad already
    found, no remaining candidate can win and the search stops. Usually only a
    handful of candidates are tried.
    """
    base = _solve_once(pool, con, forced, penalty=penalty)
    if not base:
        return None
    if not captain_bonus:
        return (_true_score(base[1], None), base[1], None)

    best, best_adj = None, float("-inf")
    for c in sorted(pool, key=lambda p: -_val(p, penalty)):
        ceiling = base[0] + _val(c, penalty)
        if best is not None and ceiling <= best_adj:
            break
        r = _solve_once(pool, con, list(forced) + [c["code"]], c["code"], penalty)
        if r and r[0] > best_adj:
            best_adj, best = r[0], (_true_score(r[1], c["code"]), r[1], c["code"])
    return best


def _val(p, penalty):
    return p["expected"] - penalty * p["cost"]


def _true_score(picks, captain_code):
    """Score in real points, with the cost penalty removed."""
    return sum(
        p["expected"] * (2 if p["code"] == captain_code else 1) for p in picks
    )


def _solve_once(pool, con, forced=(), captain_code=None, penalty=0.0):
    """Exact best squad for a given cost penalty, by dynamic program over clubs.

    Club limit is the only constraint that couples positions, so processing one
    club at a time with position counts as the state covers it exactly.
    """
    forced = set(forced)
    size, climit = con["size"], con["club_limit"]
    pmin = {k: v[0] for k, v in con["positions"].items()}
    pmax = {k: v[1] for k, v in con["positions"].items()}
    positions = sorted(con["positions"])

    forced_players = [p for p in pool if p["code"] in forced]
    if len(forced_players) != len(forced):
        return None

    seed_counts = {q: 0 for q in positions}
    seed_score, seed_clubs = 0.0, {}
    for p in forced_players:
        seed_counts[p["position"]] += 1
        seed_score += _val(p, penalty) * (2 if p["code"] == captain_code else 1)
        seed_clubs[p["team"]] = seed_clubs.get(p["team"], 0) + 1
        if seed_counts[p["position"]] > pmax[p["position"]] or seed_clubs[p["team"]] > climit:
            return None

    by_club = {}
    for p in pool:
        if p["code"] not in forced:
            by_club.setdefault(p["team"], []).append(p)

    # state: position-count tuple -> (adjusted score, picked codes)
    states = {
        tuple(seed_counts[q] for q in positions):
            (seed_score, tuple(p["code"] for p in forced_players))
    }

    for club, members in by_club.items():
        room = climit - seed_clubs.get(club, 0)
        if room <= 0:
            continue
        options = _club_options(members, positions, pmax, room, penalty)
        nxt = dict(states)
        for counts, (score, picks) in states.items():
            for dc, dscore, dpicks in options:
                nc = tuple(counts[i] + dc[i] for i in range(len(positions)))
                if sum(nc) > size:
                    continue
                if any(nc[i] > pmax[positions[i]] for i in range(len(positions))):
                    continue
                val = score + dscore
                cur = nxt.get(nc)
                if cur is None or val > cur[0]:
                    nxt[nc] = (val, picks + dpicks)
        states = nxt

    best = None
    for counts, (score, picks) in states.items():
        if sum(counts) != size:
            continue
        if any(counts[i] < pmin[positions[i]] for i in range(len(positions))):
            continue
        if best is None or score > best[0]:
            best = (score, picks)
    if not best:
        return None

    by_code = {p["code"]: p for p in pool}
    return (best[0], [by_code[c] for c in best[1]], captain_code)


def _club_options(members, positions, pmax, room, penalty):
    """Every way to take 0..room players from one club, as position-count deltas.

    For a fixed number of players from one club, taking the highest-valued is
    optimal: the club limit constrains them all identically, and cost is already
    priced into the value, so nothing else distinguishes them.
    """
    ranked = {
        q: sorted([m for m in members if m["position"] == q],
                  key=lambda m: -_val(m, penalty))[: pmax[q]]
        for q in positions
    }
    options = []

    def rec(i, counts, score, picks, taken):
        if i == len(positions):
            options.append((tuple(counts), score, picks))
            return
        q = positions[i]
        avail = ranked[q]
        for take in range(0, min(len(avail), pmax[q], room - taken) + 1):
            chosen = avail[:take]
            rec(
                i + 1,
                counts + [take],
                score + sum(_val(c, penalty) for c in chosen),
                picks + tuple(c["code"] for c in chosen),
                taken + take,
            )

    rec(0, [], 0.0, (), 0)
    return options


# ---------------------------------------------------------------- reasoning


def _ordinal(n):
    if 10 <= n % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def reason(p, con, twist_name):
    """One line explaining why this player is in the squad."""
    bits = []
    if p["multiplier"] > 1.01:
        bits.append(f"{p['multiplier']:.0f}x from the {twist_name} rule")
    if p.get("sub_bonus", 0) > 0.3:
        bits.append(f"{p['sub_prob']:.0%} chance off the bench, worth "
                    f"+{p['sub_bonus']:.1f} under {twist_name}")
    if p["n_fixtures"] > 1:
        bits.append(f"{p['n_fixtures']} fixtures")
    # The GW1 failure mode, made visible. Every one of the eight top-30 picks
    # that did not start was named in the expected eleven and owned by under 3%
    # of managers. The projection already damps these; this is so the damping is
    # not the only thing standing between a hand-drafted guess and the team.
    # Once playing time comes from this season's minutes, ownership is no longer
    # the check; say instead when the minutes themselves are patchy.
    if p.get("minutes_from_season"):
        if (p.get("minutes_share") or 0.0) < 0.7:
            bits.append(f"expected to play {p['minutes_share']:.0%} of the match "
                        f"on recent minutes - check the team sheet")
    elif (p.get("confirmed_starter") and not p.get("from_team_sheet")
            and (p.get("owned") or 0.0) < XI_OWNERSHIP_WARN):
        bits.append(f"only {p.get('owned') or 0:.1f}% owned in main FPL - the market does "
                    f"not expect him to start, check this one")
    if p.get("backup_keeper"):
        bits.append("likely backup keeper")
    elif p.get("depth_rank"):
        bits.append(f"{_ordinal(p['depth_rank'])} choice at his club, may not start")
    if p["low_confidence"]:
        n = p.get("this_season_matches") or 0
        if n >= 1:
            bits.append(f"no PL record before this season, rates rest on "
                        f"{n:.0f} match{'' if round(n) == 1 else 'es'} of it")
        else:
            bits.append("no PL history, price-based estimate")
    if p.get("available", 1) < 1:
        bits.append(f"{int(p['available'] * 100)}% fit")
    if p.get("penalties_order") == 1:
        bits.append("on penalties")
    core = f"{p['expected']:.1f} projected"
    return core + (" - " + ", ".join(bits) if bits else "")


# ---------------------------------------------------------------- entrypoint


def load():
    with open(os.path.join(DATA, "players.json"), encoding="utf-8") as f:
        return json.load(f)


def load_twist(event_id):
    path = os.path.join(DATA, "twists", f"gw{event_id}.json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return None


# players.json used to be rebuilt immediately before every solve, so how old it
# was never mattered. Once it is committed and read on a machine that cannot
# reach premierleague.com to refresh it, age becomes the main way this gives a
# confident wrong answer: prices, injuries and the gameweek itself all move
# underneath a file that still looks perfectly valid.
STALE_AFTER_HOURS = 12


def check_freshness(data, allow_stale=False):
    """Warn if players.json is old, refuse outright if its gameweek has finished."""
    ev = data["event"]
    fixtures = data.get("fixtures") or []

    # Every match played means this file describes a gameweek that is over. The
    # solver would still happily return a squad for it, which is the one failure
    # worth making fatal.
    if fixtures and all(f.get("finished") for f in fixtures):
        print(
            f"{ev['name']} has finished - every fixture in players.json is played.\n"
            f"Refresh with `python scripts/fpl_data.py` (needs network access), "
            f"or pass --stale-ok to solve for it anyway.",
            file=sys.stderr,
        )
        if not allow_stale:
            sys.exit(1)
        return

    try:
        built = datetime.strptime(data["generated"], "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc
        )
    except (KeyError, ValueError):
        return
    hours = (datetime.now(timezone.utc) - built).total_seconds() / 3600
    if hours >= STALE_AFTER_HOURS:
        print(
            f"warning: players.json is {hours:.0f} hours old (built "
            f"{data['generated']}). Prices, injuries and expected lineups have "
            f"probably moved since. Run `python scripts/fpl_data.py` to refresh.\n",
            file=sys.stderr,
        )


def main():
    global MID_RATE_PULL
    ap = argparse.ArgumentParser()
    ap.add_argument("--alternatives", type=int, default=3)
    ap.add_argument("--include-started", action="store_true",
                    help="include players whose match has already kicked off "
                         "(they are normally locked and cannot be added)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--stale-ok", action="store_true",
                    help="solve even if players.json is for a finished gameweek")
    ap.add_argument("--teams", action="store_true",
                    help="print each club's attack and defence against its rating")
    ap.add_argument("--mid-pull", type=float, default=MID_RATE_PULL,
                    help="share of a midfielder's above-average goal, assist and "
                         "bonus rate to keep (default 1.0; see MID_RATE_PULL)")
    args = ap.parse_args()
    MID_RATE_PULL = args.mid_pull

    data = load()
    check_freshness(data, allow_stale=args.stale_ok)
    if args.teams:
        names = {p["team_id"]: p["team"] for p in data["players"]}
        strengths = team_strengths(data)
        print(f"club strength, 1.00 = as the difficulty rating says "
              f"(the rating counts as {TEAM_PRIOR_MATCHES} matches)")
        print("  club  matches  attack  defence")
        for tid in sorted(strengths, key=lambda t: -strengths[t]["attack"]):
            s = strengths[tid]
            print(f"  {names.get(tid, tid):<5} {s['matches']:>6}    {s['attack']:.2f}     {s['defence']:.2f}")
        print()
    ev = data["event"]
    twist = load_twist(ev["id"])
    con = constraints(data, twist)

    scoring = dict(data["base_scoring"])
    for k, v in ((ev.get("overrides") or {}).get("scoring") or {}).items():
        scoring[k] = v
    # The twist can restate a scoring value outright, which is how "The Shield"
    # in GW5 turns defensive contribution from 2 points into 10.
    for k, v in ((twist or {}).get("scoring_overrides") or {}).items():
        scoring[k] = v

    starters = load_starters()
    if starters:
        n = sum(len(v) for v in (starters.get("expected_xi") or {}).values())
        print(f"using reviewed starting elevens ({n} players)\n")
        # The elevens are redrafted from minutes after each gameweek. If one
        # has finished since the file was written, it is describing last
        # week's teams, and who plays is most of the error in this model.
        finished = len(data.get("finished_gameweeks") or []) or (ev["id"] - 1)
        through = starters.get("through_gw")
        if through is None or through < finished:
            print(
                f"warning: starters.json was drafted through GW{through or '?'} "
                f"but GW{finished} has finished. Run `python scripts/fpl_starters.py` "
                f"to redraft the elevens from the latest minutes, then re-apply "
                f"any --set corrections.\n",
                file=sys.stderr,
            )
    players = project(data, scoring, starters)
    players = apply_twist(players, twist, data["teams"])

    # Players lock at kickoff, so anyone whose match has started cannot be added.
    if not args.include_started:
        started = {f["home"] for f in data["fixtures"] if f.get("started")}
        started |= {f["away"] for f in data["fixtures"] if f.get("started")}
        locked = [p for p in players if p["team_id"] in started]
        players = [p for p in players if p["team_id"] not in started]
        if locked:
            print(f"note: {len(locked)} players excluded - match already kicked off\n")

    players = [p for p in players if p["available"] > 0 and p["n_fixtures"] > 0]

    best = solve(players, con)
    if not best:
        print("No legal squad found. Check the gameweek rules.", file=sys.stderr)
        sys.exit(1)

    twist_name = (twist or {}).get("name", "gameweek")
    # Ban the highest-projected pick from each squad in turn, so alternatives
    # differ in shape rather than swapping one marginal player.
    results = [best]
    banned = []
    for _ in range(args.alternatives):
        banned.append(max(results[-1][1], key=lambda p: p["expected"])["code"])
        alt = solve(players, con, banned=banned)
        if not alt:
            break
        results.append(alt)

    if args.json:
        print(json.dumps(
            [
                {
                    "score": r[0],
                    "captain": r[2],
                    "picks": [
                        {k: p[k] for k in
                         ("code", "name", "team", "position", "cost", "expected",
                          "multiplier", "low_confidence")}
                        for p in r[1]
                    ],
                }
                for r in results
            ], indent=1))
        return

    print(f"{ev['name']} - {twist_name}")
    print(f"Rules: {con['size']} players, "
          f"{'no budget limit' if con['budget'] >= 9999 else f'budget {con['budget']/10:.1f}m'}, "
          f"max {con['club_limit']} per club, "
          f"positions " + ", ".join(
              f"{POS_NAME[q]} {a}-{b}" for q, (a, b) in sorted(con["positions"].items())))
    print()

    for idx, (score, picks, cap) in enumerate(results):
        label = "RECOMMENDED SQUAD" if idx == 0 else f"Alternative {idx}"
        counts = {q: sum(1 for p in picks if p["position"] == q) for q in POS_NAME}
        # Formation is outfield only, matching the game's own picker.
        shape = f"{counts[2]}-{counts[3]}-{counts[4]}"
        print(f"{label}  -  formation {shape}  -  projected {score:.1f} pts")
        for p in sorted(picks, key=lambda x: (x["position"], -x["expected"])):
            c = " (C)" if p["code"] == cap else ""
            # Ownership is shown on every pick because it is the quickest way to
            # spot a player the model thinks will start and the market does not.
            own = p.get("owned")
            # Labelled with the game it comes from. Challenge reports 0.0%
            # for every player, so this is main-game ownership, and reading it
            # as "how many rivals own him" is wrong in the one week it matters
            # most - a twist that herds the whole Challenge field into three
            # clubs leaves main-game ownership describing something else
            # entirely.
            own_s = f", {own:.1f}% owned in main FPL" if own is not None else ""
            print(f"  {POS_NAME[p['position']]} {p['name']}{c} ({p['team']}, "
                  f"{p['cost']/10:.1f}m{own_s})")
            print(f"      {reason(p, con, twist_name)}")
        print()


if __name__ == "__main__":
    main()

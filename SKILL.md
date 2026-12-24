---
name: fpl-challenge
description: Pick the best FPL Challenge squad for the current gameweek. Reads the weekly challenge rules, projects points under Challenge scoring, solves for the best legal squad, and logs the pick so it can be scored later. Use when James says "FPL challenge", "pick my challenge team", "what's this week's challenge team", or "score last week's FPL".
---

# FPL Challenge picker

Picks a squad for the current FPL Challenge gameweek, explains each pick in one
line, and records the recommendation so its accuracy can be measured.

James enters the team himself. This skill does not submit anything - Challenge
login is bot-protected and scripted submission breaks without warning.

## Run it

Scripts are in `scripts/`, run them from the skill directory. Standard library
only, no installs.

```
python scripts/fpl_data.py      # refresh data (first run takes ~2 min, then cached)
python scripts/fpl_starters.py  # redraft the elevens from the latest minutes
python scripts/fpl_solve.py     # print the recommended squad
python scripts/fpl_ceiling.py   # the squad most likely to WIN the week
python scripts/fpl_track.py record
```

## Steps

1. **Refresh the data.** Run `fpl_data.py`. It writes `data/players.json` and
   reports which gameweek is open.

   If the fetch fails with a 403 egress policy error, this session is running in
   a sandbox that cannot reach premierleague.com - a session started from the
   phone, for example. Do not retry; nothing will change. `players.json` is
   committed to the repo, so skip straight to solving and use whatever was last
   pushed from the desktop. `fpl_solve.py` warns when that file is more than 12
   hours old and refuses to solve a gameweek that has already finished.

2. **Redraft the starting elevens.** Run `fpl_starters.py` whenever a gameweek
   has finished since the last draft - `fpl_solve.py` warns when that is the
   case. Review the first two sections of its report (*started, then did not
   play last week* and *picked with few minutes*); everything else is a
   judgement call the minutes have already made. Re-apply any `--set` the
   minutes do not agree with.

3. **Check the twist is known and current.** Look for
   `data/twists/gw<N>.json`. The gameweek's *squad* rules come from the API and
   are trustworthy. The *scoring* twist does not - `overrides.scoring` has been
   empty every week so far, so the twist only exists in prose.

   If the file is missing, or its `verified_on` date is older than this
   gameweek, look up the twist before solving:
   - `https://fplchallenge.premierleague.com/` states the current challenge on
     the home page (use the browser, not WebFetch - the site is a single-page
     app and WebFetch returns only the title).
   - premierleague.com news articles announce the challenges in batches.

   Then write the twist file (schema below) and **show James the twist and how
   you have encoded it before running the solver.** Getting the twist wrong
   makes every pick wrong, and it is the one step no API can verify.

4. **Solve.** Run `fpl_solve.py`. Show the recommended squad plus one or two
   alternatives. Keep the one-line reason per pick that the script produces.

   **Every time a six is shown, lay it out like a team sheet** - James asked
   for this on 2026-09-18 so he can enter it straight into the game. Start with
   the formation as the game's picker names it (DEF-MID-FWD, keeper not
   counted, e.g. 3-1-1). Then one line per player in the order GKP, DEF, MID,
   FWD, each starting with the position: position, name, (C) for the captain,
   club, projected points, kickoff and opponent. For an alternative, give its
   formation too, even when it matches.

   **The team sheet goes in the reply itself, before anything else ends the
   turn.** On 2026-10-16 the GW7 pick was solved and recorded but never shown,
   because the turn closed on a question box. Write the sheet first.

5. **Run the ceiling squad too.** Run `fpl_ceiling.py`. It answers a different
   question - not which squad scores most on average, but which earns the most
   league points against what James's rivals have actually scored. Run it every
   week, and report both. It takes under a minute.

   The two often agree, and saying so is a result. When they differ, say what
   the ceiling squad gives up in average points and what it buys in chance of
   winning the week, and let James choose. Do not quietly enter one or the
   other - the recorded pick is whichever he enters, and `fpl_track.py` has
   `chosen_by` and `deviation_reason` for exactly this.

   **By default it ranks squads by expected league points**, since GW10. Each
   simulated score is replayed against the rivals' real scores from the weeks
   already played. `--target 80` restores the old ranking, by chance of
   clearing a score. A GW3-8 replay with the current model chose this one. It
   scored 377 points and 5 league points, against 347 and 5 for the 80 rule
   and 270 and 1 for the squads actually entered. Its edge was two captain
   calls. The table sits above `MIN_LEAGUE_WEEKS`. Re-checked at GW17 over
   GW6-16 (ten weeks, no-shows removed, so all three are flattered): expected
   league points scored 549 points and 6 league points, the 80 rule 568 and 8,
   best average 533 and 3.5. The first two are too close to separate, so the
   default stays. Re-check at GW25.

   ⚠️ In an unrestricted week the search can return a single squad, and the
   top two are often within 0.01 league points. Run a second `--seed` before
   treating a swap as real.

   **The armband is worth as much as a sixth player, so name the runner-up
   captain and the gap.** GW4 and GW6 were both lost on it: Fernandes was
   captained over Haaland on a gap of 1 point or less, and scored 4 and 1
   against Haaland's 18 and 16. When two captains are within a point, say so,
   and show what the ceiling script picks.

   It enumerates every legal squad when it can and searches when it cannot, and
   says which it did. Weeks whose twist restricts the clubs are small enough to
   solve exactly - GW4's Derby Day left 4,200 squads. An unrestricted week
   leaves billions, so it hill-climbs instead and the answer is a good squad
   rather than a provably best one. On GW4 the search found a squad 0.2 of a
   percentage point behind the exact answer, which is inside the simulation's
   own noise. The exact path takes about 20 seconds and the search about 45.

   **The search is the fragile half, so dry-run it whenever the twist changes
   shape.** It builds squads position by position from a shortlist, and the
   shortlist has to cover every position and enough clubs or it cannot build a
   legal squad at all. A GW5 dry run returned zero squads twice before this was
   right: once because six players drawn at random are almost never from six
   different clubs under a one-per-club limit, and once because "The Shield"
   makes a defensive contribution worth 10, which pushes every goalkeeper out of
   the top forty and leaves the keeper slot unfillable. It now widens to the
   whole pool rather than returning nothing, but returning nothing is the
   failure to watch for.

6. **Record it.** Run `fpl_track.py record` so the week can be scored later.

7. **Score finished weeks.** If a previous gameweek has finished, run
   `fpl_track.py score` then `fpl_track.py report`.

## Starting elevens

`data/starters.json` holds the expected eleven for each club. What it decides
changed on 2026-09-18:

- **Outfield players, once a gameweek has finished:** playing time comes from
  minutes, not from the file. Each player's recency-weighted share of this
  season's minutes is blended with his past seasons. This season counts
  n / (n + 1) after n finished gameweeks - 80% at GW5 - so a good player from
  last season who has started slowly still counts for something. Being left out
  of the eleven no longer marks an outfield player down on top of that, because
  the eleven is drafted from the same minutes.
- **Keepers, and anyone before GW1:** the file still decides. Exactly one keeper
  plays, so a new first choice has too few minutes to go on.
- **Team sheets (`--confirmed`):** the file decides outright, for everyone.
- **`fpl_ceiling.py`** still only simulates players named in the file.

Why: predicting each player's share of GW3 and GW4 from the data as it stood
before each week, the new rule missed by 0.223 and 0.227 of a match on average,
against 0.251 and 0.261 for the old one. It left out 34 and 30 players who went
on to play an hour, against 45 and 45. The points the picked six scored were a
wash: 5 fewer in GW3, and in GW4 the players scored 4 more but a captain coin
toss (Fernandes over Haaland, 0.2 apart in projection) cost 14. Using this
season alone was more accurate still (0.179 and 0.197); the blend gives a little
of that up on purpose. Re-check once more gameweeks exist. The numbers and
the tested alternatives are above `SEASON_PRIOR_GAMES` in `fpl_solve.py`.

```
python scripts/fpl_starters.py            # draft all 20, flag the shaky calls
python scripts/fpl_starters.py --report   # re-flag without overwriting edits
python scripts/fpl_starters.py --set LEE --def "Bogle,Rodon,Muharemovic,Bijol,Justin"
```

`--set` takes any of `--gkp/--def/--mid/--fwd` and replaces only the positions
given. Names are matched without accents, so "Muharemovic" finds
"Muharemović". It refuses ambiguous or misspelled names rather than guessing,
and warns when a named player is injured.

**Once a gameweek has finished, the draft is built from this season's minutes,
weighted towards the most recent.** Each finished gameweek in the last five counts
0.6 times the one after it, so the last match matters most: a regular rested
once still outranks his stand-in, and after two matches out he does not. That is
how an ever-present player gets dropped from the file when his club drops him.
Per-gameweek minutes come from the main game's live feed via `fpl_data.py`; if
that feed was unreachable the draft falls back to the season total. The
pre-season signals (price, prior-season minutes, ownership) only separate players
on the same minutes. The eleven is the best-scored players inside these limits:
one keeper, three to five defenders, two to six midfielders, one to three
forwards. So the shape comes out of the minutes too, and the file records it per
club under `shapes`. Re-run the draft after each gameweek; it overwrites hand
edits, so re-apply any `--set` that the minutes do not already agree with.
The report's first section, *picked with few minutes*, is the list to review:
those are the slots the constraints forced rather than the minutes chose.

**Pre-season, with no minutes, the draft is a guess, and GW1 measured how good a
guess.** Of the 214 players it named, 70% played an hour and 14% did not play at
all. The misses were not
random: every one of the eight highest-projected picks that failed to start was
named here and owned by under 3% of managers. The projection now reads ownership
as a check on this file - a naming nobody owns lifts a player far less than a
naming everybody owns - but that only limits the damage. Fixing the file is
still better than damping it.

So when reviewing the draft, **look at the low-ownership names first**. They are
where it is wrong.

Two things the draft cannot work out on its own, so check them:

- **Formation.** The pre-season draft assumes a back four. Clubs playing three
  at the back field five defenders in Fantasy terms, because wing-backs count as
  defenders. Correct those clubs by hand or the picker is choosing from the wrong
  four. Once minutes exist the shape is derived, so this only applies pre-season.
- **Holding midfielders.** They start every week but are barely owned, because
  ownership follows attacking returns. The draft under-rates them, and so does
  the ownership check above - which is exactly why that check can only ever
  raise a named player's minutes, never lower them below his own record.
- **Players the draft leaves out entirely.** Being left out is weaker evidence
  than being named, and it gets weaker the more managers own the player. GW1
  left Odegaard out of Arsenal's eleven at 10.6% ownership and projected him at
  0.87 points; he played 75 minutes and scored 11.

Premier League publish predicted line-ups for all 20 clubs before the season
(search "how every Premier League club could line up"). The squad lists in those
articles are ordered first-choice-first for goalkeepers, which is reliable - it
agreed with 18 of 20 drafted keepers and fixed the other two. Do not trust that
ordering for outfield players; it is not the starting eleven.

## Twist file schema

`data/twists/gw<N>.json`. Declarative on purpose - no executable rules.

```json
{
  "event": 2,
  "name": "Welcome Back",
  "description": "Double points for promoted-club players.",
  "player_multipliers": [
    {"factor": 2, "teams": ["COV", "IPS", "HUL"]}
  ],
  "scoring_multipliers": {"goals_scored": 2, "assists": 2},
  "source": "<url>",
  "verified_on": "2026-08-31"
}
```

`player_multipliers` entries can filter on any combination of:
`teams` (short names), `team_join_date_after` and `team_join_date_before`
(inclusive ISO dates; GW8's "Legends" used `before`), `positions`
(GKP/DEF/MID/FWD), `player_codes`. All listed filters must match.

`scoring_multipliers` scales the share of a projection attributable to that
stat. It is approximate - see limitations.

`substitute_factor` (GW11 "Make the Call", 3) multiplies a player's points in
a match he comes on as a substitute. The chance of coming off the bench is
`sub_probability()` in `fpl_solve.py` - fitted on GW6-10, calibrated, numbers
above `SUB_RECENCY_DECAY`. `fpl_ceiling.py` widens its pool to regular subs
(`SUB_POOL_MIN`) and draws start / sub / no-show per trial. In GW11 a 70%
super-sub was worth about +2 on average, so the twist did not change the squad
by either ranking. Score it after GW11: did any league rival's sub haul?

## Timing: there is no single deadline

Challenge does not lock the whole team at once. Players lock **individually when
their match kicks off**, and the team can be edited until then. So this is worth
running more than once a gameweek: at gameweek open, and again before each
batch of kickoffs.

`fpl_solve.py` automatically excludes players whose match has already started,
since they can no longer be added. Pass `--include-started` to see them anyway.

## Things that will silently go wrong if forgotten

- **A goalkeeper is always required, and the API does not say so.** The game's
  formation picker offers outfield shapes only (1-1-3, 1-2-2, 1-3-1, 2-1-2,
  2-2-1, 3-1-1) and every one sums to five, not six - the keeper is a fixed
  sixth slot outside the formation. The `element_types` override mirrors the
  picker, so it lists DEF/MID/FWD and omits GKP, which reads as "no keeper
  allowed" and produces an illegal team. `constraints()` adds the keeper back.
  Do not remove that.
- **A week that fixes the formation states it differently.** GW17 (3-1-1 only)
  gave an exact `squad_select` with the min and max null, and lists the keeper
  itself. `constraints()` reads both forms since 2026-12-24.
- **Join on `code`, never `id`.** 25 of 590 players have different element ids
  in the two games. The scripts already do this; keep it that way in any new
  code.
- **Challenge scoring is not FPL scoring.** Goals are worth 10/6/5/4 by position
  (GKP/DEF/MID/FWD) and there is no vice-captain. Forwards are worth noticeably
  less here than in normal FPL.
- **Saves are 1 point per 3, the same as normal FPL, despite what the config
  says.** `game_config.scoring.saves` reads `1`, which looks like a point per
  save. It is not: it is a point per three. Checked against the GW1 breakdown
  for all 20 starting keepers - 20 of 20 match one per three, none match one
  each. Reading it the other way adds about two points to every keeper every
  week and floats them to the top of the board.
- **Unreleased gameweeks have placeholder rules.** Only trust `overrides` when
  the event has `released: true`. Rules for future weeks do change.

## Settled by GW1 - do not re-open these

- **The API applies the twist to the points it reports.** Each affected stat in
  `event/<n>/live/` carries a `points_modification` field holding the extra the
  twist added, and `total_points` already includes it. Doubling applies to the
  negatives as well, so a doubled defender's two goals conceded cost 2.
- **Defensive contribution, clean sheets and bonus are well calibrated.** GW1
  measured them: 25.9% of starting defenders were projected to clear the
  defensive bar and 22.4% did; midfielders 15.2% against 14.0%; clean sheets
  26.9% against 30%; bonus 0.286 per starter against 0.295. The threshold model
  and the clean-sheet anchoring both work. Leave them alone.
- **Goals and assists for defenders and midfielders are within a couple of
  hundredths per match.** Forwards looked off - 0.39 goals projected against
  0.26 actual - but that is 19 players in one week, which is noise.

## Known limitations - be honest about these in output

- **Defensive contribution is modelled as a threshold, not a rate.** It pays 2
  points for crossing a per-match bar - 10 defensive actions for defenders, 12
  for midfielders and forwards - so the projection estimates the chance of
  clearing it via a Poisson draw on the player's per-90 rate. Two caveats.
  Poisson assumes variance equals the mean, but real match counts are more
  spread out, so players just under the bar are slightly understated and those
  just over it slightly overstated. And the rate is drawn only from 2024/25
  onward, because the stat did not exist before then and earlier seasons report
  zero - never let those zeros into the average, or every defender's rate
  halves. This season's real per-match counts are now blended in - see the
  next item but one.
- **Goals come from expected goals scaled by how well the player converts, and
  how much his own record counts is measured, not chosen.** It used to be a flat
  70/30 blend, which trusted a half-season exactly as much as six full ones.
  Now the spread of players' goals-to-expected-goals ratios is split into real
  differences and the noise of converting a finite number of chances, and the
  player's own record is weighted by how much evidence stands behind it.

  The measurement is worth knowing before arguing with a projection: **finishing
  barely varies between players.** Defenders and forwards show a spread smaller
  than sampling noise on its own, and midfielders sit exactly on the detection
  limit. A midfielder needs about 91 expected goals - roughly nine full seasons -
  before his own finishing outweighs the league's. So a player who has beaten his
  expected goals three years running has most likely been lucky three years
  running, and the model will not move much for it.

  **Creating is different.** For defenders the spread is more than twice the
  detection limit, and ten expected assists - a season or two - is enough for a
  defender's own record to count for half. Midfielders need 42, forwards 28.

  Position scaling still applies underneath: defenders convert 0.85 of their
  expected goals, forwards collect 2.37 times their expected assists. A flat
  league-wide assist figure marks forwards down by nearly half.

  Expected goals only exist from 2022/23, so as with defensive contribution,
  earlier seasons must be kept out. Re-fit all of it once 2026/27 is a full
  season; the fitting method is documented above `GOAL_PRIOR_STRENGTH`.
- **Goals conceded is modelled per match, not per season.** The penalty is a
  point per second goal let in, applied per match and rounded down, so season
  totals cannot be halved to get it - a defender letting in one goal in each of
  twenty matches loses nothing, where the season total suggests ten. The
  expectation is taken over a per-match Poisson draw instead.
- **Clean sheets and conceding come from one number.** `CONCEDE_RATE_BY_DIFF`
  turns the opponent's difficulty rating into expected goals conceded per
  fixture, and the clean sheet probability is derived from it, so the two
  cannot contradict each other. It is anchored on last season: keepers and
  defenders conceded 1.30 goals per 90 actual and 1.34 expected, and the
  model's average fixture is 1.32, giving a clean sheet rate of 0.267 against a
  real 0.274. Re-anchor it if the league's scoring rate shifts. After four
  gameweeks of 2026/27 it was running at 1.43, half a standard error above, so
  not yet.
- **Club strength is the difficulty rating adjusted by this season's goals.**
  The rating does most of the work. It is updated weekly and knows home from
  away. But it only describes the opponent, so before GW5 a defender's clean
  sheet chance never saw his own club's defence: Chelsea conceding two a game
  looked the same as Arsenal conceding none. It is also coarse. Eleven of
  twenty clubs were a 3 in GW5, and Coventry, who had not scored, shared a 2
  with Ipswich scoring 1.75 a game. The API's own attack and defence strength
  fields are all zero.

  So each club now carries an attack and a defence multiplier: its goals for
  and against so far, against what the rating expected in those same fixtures,
  shrunk towards the rating with `TEAM_PRIOR_MATCHES` (12) matches' weight. A
  fixture's expected goals is the rating's figure times the scorer's attack
  times the conceder's defence. `fixture_goal_rates()` is the one place both
  scripts read it from, so the solver and the ceiling cannot disagree. Players'
  own goal rates only take the opponent's defence, because a player's rate
  already carries his club's attack.

  Fitted on GW1-4, 40 matches: the rating alone predicted goals worse than
  every blend tried, and goals beat expected goals as the evidence because
  this season's xG runs 6% above actual. The fit table sits above the
  constant. **Raised from 4 to 12 on 2026-12-24** after a re-fit on GW6-16: at
  4 the model over-reacted to recent results and predicted goals worse than the
  rating alone. Re-fit around GW25. `python scripts/fpl_solve.py --teams` prints
  every club's multipliers.
- **Long-range shooting is modelled from attempts outside the box** (GW10
  "Spectacular"). Each player's attempts this season are pulled towards his
  position's rate with 5 matches' weight, then multiplied by the league's rate
  per attempt. That rate is 19% on target without scoring and 4.8% scored.
  Since 2026-12-04 `fpl_ceiling.py` simulates each attempt's outcome, and
  dribbles too (negative binomial, size 3, as in the projection). Before that
  it scaled players up to cover the twist, which hit the +100% cap in GW13 and
  made the script unusable that week. On GW13 point in time the largest
  correction is now 3%, and both seeds' squads carried three dribblers.
  **In a twist that pays per event, run the ceiling script and prefer it when
  the two disagree:** GW13 was lost to rivals stacking two dribblers. Read the
  season totals, not the cached per-week live files: those cached before GW9
  show zero shots on target from range.
- **Tested 2026-12-24 and left out: cards.** Cards cost
  a defender who plays an hour 0.19 a match, but subtracting them made
  projections worse, because the total is already slightly low.
- **Home players get a bigger attacking boost since 2026-12-24**
  (`HOME_ATTACK_BOOST`, 1.08 to 1.19). Before it, outfielders projected 4.5 or
  more scored 5.7 at home and 4.2 away on equal projections. It lifts goals and
  assists only, so a defender's clean sheet chance does not move. A plain
  correction to the whole projection did worse. Re-check at GW25.
- **Cards, own goals, penalty saves and misses are unmodelled**, as is
  `short_play` - everyone who plays is credited the full appearance points, so
  substitutes are slightly overstated.
- **New signings have no Premier League history**, so they fall back to a
  price-based estimate. This matters most in gameweeks that double new
  signings, which is exactly when it is least reliable. These picks are flagged
  `no PL history, price-based estimate` - treat them as lower confidence.
- **This season's numbers are blended into every scoring rate, and their weight
  grows each week.** Added 2026-09-18. Defensive actions, expected goals,
  expected assists, saves and bonus from each finished gameweek (`gw_stats` in
  `players.json`) are mixed with the past-season rate. The past counts as 4
  full matches of evidence (8 for keepers' saves) and each match played this
  season adds one: this season is half the rate after 4 matches, two-thirds
  after 8. It was 8 until 2026-10-23, when James judged that too much weight on
  the past. A refit on GW3-7 found 4 and 8 tied, so his call decided it; the
  table is above `PAST_SEASONS_AS_MATCHES`. A player with no measured
  defensive-action rate has only a flat guess by position to fall back on, so
  that guess counts as 1 match.

  Fitted by predicting each player's next match from the ones before it, GW2 to
  GW4. After three matches this season adds a little for defensive actions and
  bonus, and nothing measurable yet for expected goals, assists or saves. For
  new signings' defensive actions it cut the error by 28% against the flat guess.
  End to end, projections tracked actual points the same in GW3 and slightly
  better in GW4. The fitted numbers are above `PAST_SEASONS_AS_MATCHES` in
  `fpl_solve.py`. Re-fit as the season fills in; the answer should move.

  Not fitted separately: goals and assists for players with no Premier League
  past. They use 8, like everyone else.
- **Past rates are pulled towards the position average, and no one match can
  carry more than 0.6 expected goals.** Added 2026-10-16 after Fernandes was
  projected 36 over GW3-6 and scored 9. His rate rested half on a career-best
  2025/26 (24 assists, 41 bonus), and his GW2 hat-trick (2.02 expected goals,
  against 0.11 a match in his other five) lifted his goal rate by half for four
  weeks. Fitted on past seasons, the pull cuts next-season error by 20% for
  bonus, 9% for assists and 5% for goals. The cap is a 2% gain. Neither changed
  the season much in the replay: GW2-6 scored 287 against 279. The model's
  top-30 midfielders were still projected 6.8 and scored 4.7 over GW3-6, and
  across every starting midfielder the projection is right on average. Numbers
  above `RATE_PRIOR_MINUTES` and `XG_MATCH_CAP`.
- **The top of the midfield is still over-rated, and nothing fitted out of
  sample fixes it yet.** Checked 2026-10-23 after GW7. Over GW3-7 the model's
  top 8 midfielders each week were projected 5.95 and scored 3.73. The top 8
  defenders, forwards and keepers all scored within 7% of their projections.
  Our midfield picks account for the whole of a 16-points-a-week shortfall.
  Every week the model rated our six as the best squad in the league. The
  rivals' squads, scored on the same model, landed within 0.3 of a point of it.
  The shortfall is in goals, bonus and assists. Refitting the pull to average
  on past seasons, and the weight on this season, both left the current
  settings where they are. `--mid-pull` (on `fpl_solve`, `fpl_ceiling` and
  `fpl_track record`) sets the pull. **Promoted from 1.0 to 0.6 at GW10
  (2026-11-06)**, because through GW8 midfield picks were projected 164.8 and
  scored 82. Of 17 picks, only one beat his projection. Evidence and the replay
  are above `MID_RATE_PULL` in `fpl_solve.py`. **Re-checked at GW17: the gap
  has gone.** Over GW6-16 the model's top 8 midfielders each week, no-shows
  removed, were projected 4.59 and scored 4.70. 0.6 stays.

  **The league leader's edge was the armband, measured 2026-11-06.** Over
  GW1-9 George's five non-captain players scored 34.9 a week, below James's
  36.4. His captains scored 18.1 a week against James's 7.2, which is the
  whole 182-point gap. His captain was Haaland three times and a set-piece
  centre-back three times. It was never a creative midfielder in a close call.

  **Until then, treat a midfield captain within about 1.5 points of a
  defender or forward as a coin toss, and say so.** GW6 (Fernandes over
  Haaland) and GW7 (Saka over Gabriel) were both lost that way.
- **Predicting who plays matters more than predicting how many points.** In GW1,
  the 22 of the model's top 30 who started were projected 182 and scored 173 -
  nearly exact. The 8 who did not start were projected 67 and scored 12. That is
  86% of the whole error in one place. Everything else in this list is small by
  comparison, so a spare hour goes into `starters.json`, not into the scoring
  model.

  **Players breaking into a side were under-rated on minutes, and that is where
  the rivals found points.** Checked 2026-12-04, point in time over GW6-13. The
  rivals' picks that the model ranked outside its top 40 scored 0.82 a match
  above projection. They were given 0.65 of a match and played 0.81. Their
  points per match played came in *under* projection. So the gap is who plays,
  not how good they are. Form and rising minutes do not predict more points
  per match; if anything slightly fewer. Fixed by `PLAYING_TIME_DECAY` (0.45)
  in `fpl_solve.py`: the projection now forgets old minutes faster than the
  draft does. The table is above the constant.

  **Ranking by points-if-he-plays and fixing non-starters afterwards does not
  help.** Same replay. The model as it is scored 269. With perfect team news,
  the points-if-he-plays rule scored 265; with no team news, 186. The model
  never picked a non-starter in those eight weeks. Ranking without minutes
  favours part-timers whose per-match figure is inflated. James asked
  2026-12-04; do not re-open without new evidence. Team news still belongs in
  `--confirmed`.
- **The ownership curves are fitted on a single gameweek.** `XI_SHARE_FLOOR`,
  `BENCH_SHARE_FLOOR` and their scales came from 214 named and 301 unnamed
  players in GW1. The shape is well supported at low ownership, where most of
  the players are; the top of the unnamed curve is extrapolated from three bands
  that stop at 3% owned. Re-fit after three or four gameweeks.
- **The model maximises the average, which is the wrong objective for a small
  league.** It is the right one for finishing well among 354,619 entries. But
  the GW1 winner scored 126, and even with perfect knowledge of who would start,
  these projections top out around 72. Winning needs two hauls out of six
  players, and hauls come from concentrating risk rather than spreading it. The
  model has no ceiling term and does not know the difference.

  This is not academic for James. His league has 9 entries and in GW1 all eight
  of the others beat 48, in a week the game average was 34. Beating the average
  is not the target; the target is roughly double it.

  `fpl_ceiling.py` is the answer to this, built 2026-09-11. It simulates the
  gameweek instead of averaging it, and ranks squads by how often they clear a
  target score - defaulting to 80, which is what has won James's league, where
  the weekly winner scored 78, 90 and 69 in the first three gameweeks. Run it
  alongside `fpl_solve.py` whenever the recommended squad is concentrated in few
  matches. Two things it sees that an average cannot: players in the same match
  are correlated, so a squad needing both a clean sheet and the opposing
  attacker's goal cannot have both; and a lumpy six is worth more than a steady
  six with the same mean.

  Every player's simulated mean is calibrated back to `fpl_solve`'s projection
  before anything is ranked, so the simulation adds variance and correlation and
  nothing else. It prints the largest correction it had to make - a big one means
  the simulation has drifted from the projection and should be fixed, not used.
  That check is what caught the three bugs found while building it: the summed
  goal rates overflowing the team total, which made both keepers concede too
  much; the bonus cap over-paying attackers by about a fifth; and a team's
  scoring rate being read from its own fixture difficulty rather than its
  opponent's. Keep the check - it is the only thing standing between this script
  and a confidently wrong answer. It caught a fourth on 2026-09-18: bonus was
  paid at a full match's rate to anyone who got on the pitch, which surfaced as
  a 37% correction on Šeško once playing time came from this season's minutes.
  Fixed, the largest correction fell to 3.5%.

  **It does not always disagree with the average, and when it agrees that is a
  result rather than a wasted run.** GW4 was the first case: the best squad by
  average was also the best by chance of clearing 80 (29.3%), and at a target of
  100 the same five outfield players held with only the defender changing. The
  twist left 22 eligible players in a single match, so there was no low-mean,
  high-ceiling alternative to find - the best squad built around that week's
  lottery ticket cleared 80 just 25.4% of the time.
- **The squad returned is exactly optimal when the budget is unlimited**, which
  is every Challenge gameweek so far. If a gameweek ever sets a real budget, the
  solver prices cost into each player and tunes that price until the squad fits,
  which is near-optimal rather than provably optimal, and takes ~20s instead of
  being instant.

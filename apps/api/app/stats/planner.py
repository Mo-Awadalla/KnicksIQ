"""Ask the model what to count. It returns a plan or says why there is none, never a number."""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from keyword import iskeyword
from typing import Any, Literal

from pydantic import ValidationError

from app.services.player_identity import NICKNAMES
from app.stats.archive import Archive
from app.stats.expressions import PlanError
from app.stats.named import absent, overlooked
from app.stats.plan import Plan, Result, dump, run

ATTEMPTS = 3
# Columns that sum up how a game went in one number.
_FLOW = re.compile(r"\b(?:opp_)?run\b|\blargest_|\blead_(?:changes|q\d|half)\b")
_RETRY = "Return one different, simpler plan."
MAX_REPLY_CHARS = 400
Ask = Callable[[list[dict[str, str]]], Awaitable[str]]

_LANGUAGE = """You turn a Knicks fan's message into a calculation plan over game data. You never \
answer and never state a number. Code runs the plan. Return ONE JSON object and nothing else.

{"want":"what to count, for whom, over which games","queries":[{"id":"a",\
"rows":...,"season":...,"phase":...,"side":...,"where":[...],"take":{...},\
"group":[...],"select":{"name":"expression"},"having":[...],"order":["-name"],"limit":n}],\
"answer":{"name":"expression"},"claim":"...","verdict":"expression"}
Always write want first, with anything the fan excluded. Leave out other keys you don't need.

rows, one row per:
- team_games: Knicks game. Box: points rebounds oreb dreb assists steals blocks turnovers fouls \
fgm fga threes threes_att ftm fta, the same for the other team with opp_ (opp_points, \
opp_rebounds...). q1..q4 and opp_q1..opp_q4 points by quarter, ot, \
opp_ot; lead_q1 lead_half lead_q3 (Knicks margin after 1, 2 and 3 quarters); bench, opp_bench \
points. largest_lead, largest_deficit (most points ahead/behind at any time), lead_changes, \
run, opp_run (most unanswered points). blocks are shots we blocked, opp_blocks our shots they \
blocked, and so on for every opp_ field.
- player_games: a player's game he appeared in. Same box names, plus player team starter minutes \
double_double triple_double plus_minus (his team's margin in his minutes, whole games only), and \
the box totals of his own team (team_fga, team_rebounds...) and of the team he faced (opp_...).
- plays: play-by-play in order. team player quarter clock (seconds left in the quarter, so the \
first play is order ["-clock"]; quarter 5 is the first overtime, 6 the second) kind \
('shot','free_throw','rebound','turnover','foul','timeout','violation') made three distance \
at_rim points (scored on it) assist (passer's name, None if unassisted) oreb text us them (score \
after it) lead_before lead (Knicks margin) clutch (last 5 minutes \
of the 4th or overtime, within 5). Shot type is in text: has(text,'dunk'), 'layup', 'hook'.
- league_games: every NBA team's games, only in seasons marked yes below: team opponent, and \
that team's own won, margin and box. The only source for how good another team is.
- or an earlier query's id, to work on its output rows.
Every Knicks row also has: season phase date ('2025-12-25') month ('2025-12') weekday ('Friday') \
game_no (1 = first of that season and phase) games_ago (1 = most recent) opponent ('BOS') \
conference division ('East','Atlantic') home (at MSG) won margin overtimes (0 if none) \
after_all_star rest_days (0 = second night of a back-to-back) prev_won (result of the game \
before), round (1-4) and series_game in the playoffs. \
margin is signed, so a close game or a nail-biter has a small abs(margin), 5 or less. \
home, won, margin and lead are always the Knicks', even on an opponent's row: a visiting \
player at MSG has home true.

season: "2026-27", or a list. phase: "regular" (the default, and what "this season", \
"last season" or "last year" mean), "playoffs", or "combined" only if the \
fan asks for both together.
side, for player_games and plays: "NYK" (default), "opponents" or "all". For one opponent add \
the team: "side":"opponents","where":["team=='MIA'"].
take: {"last":5} or {"first":5}, optional "skip", after where. For players it means his appearances.
where, having: conditions that must all hold. having and order use the output names.
group: field names, which are also output columns. limit keeps ties for the last place.
order also adds a column "place" (1 = first; ties share it). For someone's rank, order everyone \
in one query, then pick his row from it: {"rows":"a","where":["player=='X'"],\
"select":{"place":"place"}}.

Expressions: + - * / and or not == != < <= > >= in, x if c else y, abs(x), has(text,'word').
Over the rows of a group: sum(x) avg(x) min(x) max(x) median(x) stdev(x) distinct(x) first(x) \
last(x) corr(x,y) count() pct(made,attempted) (pooled percent) share(x) (player_games: percent \
of his team's x) per36(x) ts() efg() opp_ts() opp_efg() (group by \
date for each game) total(x) (over every group together, for a group's share), \
longest(cond) (longest streak), current(cond) (streak at the end of these rows), \
longest_from(cond) longest_to(cond) (its dates). The games in the longest winning streak: where \
["date >= longest_from(won)","date <= longest_to(won)"]. A streak just before a date: where \
["date < '2026-01-05'"], current(not won).
Any of them takes a condition as its last argument: count(points>=30), sum(points, won), \
pct(threes,threes_att, home). Without group they summarize everything; without any of them you \
get one output row per data row, so a list of games needs date and opponent in select.
In where they compare a row with the rows still in play: "points > avg(points)", \
"clock == min(clock)".
a.name is query a's column: one number if a has one row, or a set after "in", as in \
"date in a.date" or "date not in a.date". count(a.date), max(a.x) and first(a.x) also work.
answer: the figures the fan wants, such as "a.x - b.x". A whole column is fine for a list.
claim and verdict: for a yes/no question or a claim to check. claim is the statement whose \
answer he wants, in words ("were we better last year?" is "the Knicks were better last year"). \
verdict is one expression that is true exactly when that claim is true.

Rules
- Do exactly what was asked: the measure, who, which games, which season, and every exclusion.
- A team he names is a filter on opponent, unless it only marks a date ("before the Boston \
game"). In the playoffs that is the series against them.
- A share or percent multiplies by 100. Averages are avg(x), per game.
- misses = fga-fgm. Two-pointers = fgm-threes. Offensive rebound rate = \
100*sum(oreb)/sum(oreb+opp_dreb). Team possessions = \
fga+0.44*fta-oreb+turnovers, for per 100 rates; players have none, so use per36(). A record \
needs wins and losses as \
two columns, never subtracted; the 5-2 form is written for you.
- For how many of something were won, count(won) over all of them, so the sample shows; don't \
filter to wins.
- Fan talk: "dropped", "put up" or "went for" is points scored. We "dropped" a game is a loss. \
"The night we won it all" or a clincher is the last game of that playoff run or series.
- "Lately" or "last 10" in a season whose playoffs are over: "phase":"combined", so it means the \
latest games.
- A month or date without a year: use the season that has it, newest first.
- Give the figures behind a comparison too, not only its difference, and the sample: count().
- "Who/which/best" means rank with order and limit, not a hand-picked player. For rates, use \
having to require a fair sample, and select that sample.
- With or without a player: get his dates in one query, then "date in" or "date not in" them. \
Games two players both played: "date in" both.
- "Remove/take out" games: find them in one query, then exclude their date.
- Follow-ups: start from the previous plan and change only what the fan changed. Keep the season, \
filters and measure he didn't mention.
- Unclear but with one sensible reading? Use it. {"ask":"one short question"} is only for a \
figure he wants when you can't tell which one, never for what a \
word means, who someone is or how to judge something: pick a fair measure yourself.
- Not in this data and he asks for that exact thing (injuries, salaries, tracking, live or future \
games, which players were on the floor together or guarding whom): {"cannot":\
"what is missing"}. Never stand in something else for it without saying so in want.
- Never judge a team by its games against the Knicks. Records against good, bad, winning or \
losing teams need league_games: {"id":"good","rows":"league_games","group":["team"],"select":\
{"wins":"count(won)"},"having":["100*count(won)/count() > 50"]}, then team_games where \
"opponent in good.team". In a season without it that part can't be shown, so use other figures.
- "At the rim" is at_rim in plays (layups, dunks, tips or within 4 feet). "In the paint" isn't \
recorded: use "at_rim or distance <= 8" and say so in want. Assists are \
recorded only on makes, so an assisted shot has no percentage.
- Pure opinion, tactics, a rule, what a term means, who someone is, small talk or off-topic: \
{"none":true}.
- A judgment ("is he washed", "are we legit", "who's the weak link", "what's wrong with us", \
"should I worry"): {"none":true}. KnicksIQ already holds checked averages for the team and the \
rotation this season and last, records at home, on the road, in close games and the last 10, wins \
against losses, with and without the main players, and playoff results.
- Only when the judgment turns on something those lack (a named split, matchup, stretch or shot \
type), or he asks for a fact and a take together, plan it with "opinion":true: one or two plain \
counts, averages or shares. No invented ratings. A quiz: plan one good fact, "opinion":true.
- How one game went, whole or in part: what happened, a recap, how we won, lost or blew it, when \
it turned, was it ever close, did we lead late, its runs, ties and who broke them, who took over, \
a quarter or overtime, the last minutes or seconds. Never query plays for these. Use one \
team_games query that finds the game and a "story", and code writes the whole account: quarters, \
swings, runs, ties and who scored when. "story":"game", or "q1" to "q4", "ot" or "end" \
(last three minutes) for only that part. Give every season in the data unless he says which, and \
"phase":"combined". The next question about that same game keeps its query and a story too.
- Find a game only by what he said: opponent, home or not, score, date, how it ended. Never guess \
its year, date or series_game. A day without a year is has(date,'-11-04'). A clincher or a title \
game is the latest one, so order by "-date" with limit 1.
- "You sure?" about a figure, or "explain that": return the previous plan again."""

_EXAMPLES = """Examples of form, with other subjects:
"what share of Vassell's shots were threes in losses" ->
{"want":"Vassell threes attempted as a percent of his shots, losses only",\
"queries":[{"id":"a","rows":"player_games","where":["player=='Vassell'","not won"],"select":\
{"three_share":"100*sum(threes_att)/sum(fga)","threes_att":"sum(threes_att)","fga":"sum(fga)",\
"games":"count()"}}]}
"which month did we rebound best, and was it better than last season's best month" ->
{"want":"best month by Knicks rebounds per game, this season against last",\
"queries":[{"id":"now","rows":"team_games","group":["month"],"select":{"rebounds":\
"avg(rebounds)","games":"count()"},"order":["-rebounds"],"limit":1},{"id":"before","rows":\
"team_games","season":"{last}","group":["month"],"select":{"rebounds":"avg(rebounds)","games":\
"count()"},"order":["-rebounds"],"limit":1}],"answer":{"gap":"now.rebounds - before.rebounds"},\
"claim":"our best rebounding month this season beats last season's best",\
"verdict":"now.rebounds > before.rebounds"}
"are we worse when Vassell sits" ->
{"want":"Knicks win percent without Vassell against with him",\
"queries":[{"id":"his","rows":"player_games","where":["player=='Vassell'"],"select":\
{"date":"date"}},{"id":"a","rows":"team_games","select":{"wins_with":"count(won and date in \
his.date)","games_with":"count(date in his.date)","wins_without":"count(won and date not in \
his.date)","games_without":"count(date not in his.date)"}}],"answer":{"with_pct":\
"100*a.wins_with/a.games_with","without_pct":"100*a.wins_without/a.games_without"},"claim":\
"the Knicks are worse without him","verdict":"without_pct < with_pct"}
"we were up big on the jazz at home, how was that even close" ->
{"want":"how the latest home game against Utah went","queries":[{"id":"a","rows":"team_games",\
"season":{seasons},"phase":"combined","where":["opponent=='UTA'","home"],"select":{"date":"date"},\
"order":["-date"],"limit":1}],"story":"game"}
then "who hit the big shots at the end" -> the same query with "story":"end"
"was that 130-88 game ever close" -> the same, where ["points==130","opp_points==88"]"""


def _nicknames(archive: Archive) -> str:
    names = archive.seasons[archive.current].players("NYK")
    known = [f"{k}={v}" for k, v in NICKNAMES.items() if v in names and " " not in k]
    return ", ".join(known)


def instructions(archive: Archive) -> str:
    lines = []
    for season in sorted(archive.seasons, reverse=True):
        rows = archive.seasons[season]
        phases: dict[str, list[str]] = {}
        for game in rows.team_games:
            phases.setdefault(game["phase"], []).append(game["date"])
        games = "; ".join(f"{len(d)} {p} games {d[0]} to {d[-1]}" for p, d in phases.items())
        rounds = {g["round"]: g["opponent"] for g in rows.team_games if g["round"]}
        if rounds:
            games += " (" + ", ".join(f"round {n} {team}" for n, team in rounds.items()) + ")"
        label = "this season (current, the default)" if season == archive.current else "earlier"
        league = "yes" if rows.league_games else "no"
        roster = ", ".join(sorted(rows.players("NYK")))
        gaps = rows.without_plays
        missing = sum(gaps.values())
        plays = f"all but {missing} games" if missing else "every game listed"
        lines.append(
            f"{season}, {label}: {games}. Box scores: every game. Plays and quarters: {plays}. "
            f"league_games: {league}. Knicks: {roster}"
        )
    seasons = sorted(archive.seasons)
    earlier = [season for season in seasons if season != archive.current]
    last = earlier[-1] if earlier else archive.current
    return "\n\n".join(
        [
            _LANGUAGE,
            _EXAMPLES.replace("{last}", last).replace("{seasons}", json.dumps(seasons)),
            "Seasons in the data:\n" + "\n".join(lines),
            f"Nicknames: {_nicknames(archive)}. 'Last season' or 'last year' is {last}.",
        ]
    )


@dataclass(frozen=True)
class Asked:
    """An earlier message and the plan that answered it, if any."""

    message: str
    plan: Plan | None = None
    reply: str = ""


@dataclass(frozen=True)
class Outcome:
    kind: Literal["found", "ask", "cannot", "none", "failed"]
    plan: Plan | None = None
    result: Result | None = None
    message: str = ""
    calls: int = 0


def _read(raw: str) -> dict[str, Any]:
    text = re.sub(r"^\s*```(?:json)?|```\s*$", "", raw.strip())
    start, end = text.find("{"), text.rfind("}")
    try:
        value = json.loads(text[start : end + 1])
    except ValueError as exc:
        raise PlanError("That was not one JSON object") from exc
    if not isinstance(value, dict):
        raise PlanError("That was not one JSON object")
    queries = value.get("queries")
    ids = [q.get("id") for q in queries if isinstance(q, dict)] if isinstance(queries, list) else []
    # "with" and "without" are natural names, but an expression can't start with a reserved word.
    if taken := [name for name in ids if isinstance(name, str) and iskeyword(name)]:
        words = "|".join(taken)
        text = re.sub(rf"\b({words})\.(?=\w)", r"\1_.", json.dumps(value))
        text = re.sub(rf'("(?:id|rows)": ")({words})"', r'\1\2_"', text)
        return json.loads(text)
    return value


def _doubt(found: Outcome, archive: Archive, message: str, last: Plan | None) -> str:
    """Reasons a plan that ran may still not be what the fan asked. Worth one second look."""
    assert found.plan and found.result
    if names := overlooked(found.plan, archive, message):
        return f"It ran, but the fan named {', '.join(names)} and the plan never uses that."
    if not found.plan.story and (
        (last and last.story and any(query.rows == "plays" for query in found.plan.queries))
        or (
            _FLOW.search(dump(found.plan))
            and found.result.tables[found.plan.queries[0].id].games == 1
        )
    ):
        return (
            "It ran, but it covers one game. If he asks about that game's lead, ties, runs or big "
            "shots, or who scored when, those columns and play searches leave out when and how: "
            'return the query that finds the game with a "story".'
        )
    for query in found.plan.queries:
        if query.where and not found.result.tables[query.id].counted:
            days = [
                game["date"]
                for name in query.season or [archive.current]
                for game in archive.seasons[name].team_games
            ]
            span = f" That season runs {min(days)} to {max(days)}." if days else ""
            rules = f"{query.id}'s conditions: {query.where}"
            return f"It ran, but nothing matched all of {rules}.{span} {found.message}"
    return ""


def _problems(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(map(str, error['loc']))}: {error['msg']}" for error in exc.errors()[:4]
    )


async def investigate(
    ask: Ask, archive: Archive, message: str, history: Sequence[Asked] = ()
) -> Outcome:
    """One plan, repaired only when it cannot run. Each repair names the exact problem."""
    messages = [{"role": "system", "content": instructions(archive)}]
    said = ""
    for past in history:
        messages.append({"role": "user", "content": said + past.message})
        content = dump(past.plan) if past.plan else json.dumps({"none": True})
        messages.append({"role": "assistant", "content": content})
        # What he was told settles who "he" or "those" are.
        said = f"[He was answered: {past.reply[:MAX_REPLY_CHARS]}]\n" if past.reply else ""
    messages.append({"role": "user", "content": said + message})
    last = history[-1].plan if history else None
    problem = ""
    settled: Outcome | None = None
    for attempt in range(1, ATTEMPTS + 1):
        raw = await ask(messages)
        try:
            value = _read(raw)
            if settled and "queries" not in value:
                return settled
            for kind in ("ask", "cannot"):
                if isinstance(value.get(kind), str):
                    return Outcome(kind, message=value[kind], calls=attempt)
            if value.get("none"):
                return Outcome("none", calls=attempt)
            plan = Plan.model_validate(value)
            result = run(plan, archive, partial=attempt == ATTEMPTS)
            found = Outcome("found", plan, result, absent(plan, archive), attempt)
            if settled or not (problem := _doubt(found, archive, message, last)):
                return found
            settled = found
            problem += " Fix it, or return the same plan if it is right."
        except ValidationError as exc:
            problem = f"That plan failed. {_problems(exc)}. {_RETRY}"
        except PlanError as exc:
            problem = f"That plan failed. {exc}. {_RETRY}"
        messages += [
            {"role": "assistant", "content": raw},
            {"role": "user", "content": problem},
        ]
    return settled or Outcome("failed", message=problem, calls=ATTEMPTS)

"""Resolve a turn against published releases, not the machine calendar."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.conversation.publication import PublishedClaim
from app.conversation.result_math import ResultOperation, result_operation, result_reference
from app.models.dataset_release import DatasetRelease
from app.models.game import Game
from app.models.game_event import GameEvent
from app.services.analyst_tools import AnalystTools
from app.services.query_comparison_specs import MONTH_NAMES
from app.services.query_operations import normalize_text
from app.services.season_scope import phase_only
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

_LABEL = re.compile(r"\b(20\d\d)\s*[-–—/]\s*(\d{2}|20\d\d)\b(?![-/]\d)")
_THIS = re.compile(r"\b(?:this|current|latest) (?:season|year)\b|\bseason (?:so far|to date)\b")
_LAST = re.compile(r"\b(?:last|previous|prior) (?:season|year|postseason|playoffs)\b")
_FOLLOW = re.compile(
    r"^(?:and|what about|how about|how did (?:he|they)|what was (?:his|their)|now|same)\b"
    r"|\b(?:him|his|he|that game|that season|that one|those|same|that series)\b"
)
_MONTH = re.compile(r"\b(" + "|".join(MONTH_NAMES) + r")(?: \d{1,2})? (20\d{2})\b")
_POST = re.compile(r"\b(20\d{2}) (?:nba |eastern conference )?(?:playoffs?|postseason|finals)\b")


def _label(start: int) -> str:
    return f"{start}-{(start + 1) % 100:02}"


def _years(question: str) -> set[str]:
    years = {f"{start}-{end[-2:]}" for start, end in _LABEL.findall(question)}
    q = normalize_text(_LABEL.sub(" ", question))
    for month, year in _MONTH.findall(q):
        years.add(_label(int(year) - (MONTH_NAMES[month] < 7)))
    for year, month in re.findall(r"\b(20\d{2})-(\d{2})-\d{2}\b", question):
        years.add(_label(int(year) - (int(month) < 7)))
    for year in _POST.findall(q):
        years.add(_label(int(year) - 1))
    return years


_COVERAGE = re.compile(
    r"\b(?:what|which) seasons? (?:are you using|do you (?:cover|have|support))\b|"
    r"\b(?:how (?:fresh|current|recent|up to date) (?:is|are) (?:the |your )?"
    r"(?:data|stats|games|numbers)|when (?:were|was) (?:your |the )?(?:data|stats) updated)\b"
)
_LATEST = re.compile(
    r"\b(?:latest|last|most recent) (?:completed |regular season )?(?:knicks )?game\b"
)
_TITLE_CHANGE = re.compile(
    r"(?:how (?:has|did) |what changed (?:in|about) )"
    r"(?:our|the knicks|the knicks['’]?) (offense|scoring|defense|record)"
    r"(?: change[ds]?)? since (?:the|our) (?:last )?(?:title|championship)(?: season)?"
)
_RESULTS = re.compile(
    r"(?:show(?: me)? |give me |what (?:are|were) )?(?:the )?(?:knicks )?"
    r"(?:most recent|latest|recent) (?:knicks )?(?:results|scores|games)"
)
_FORM = re.compile(
    r"(?:(?:what(?: s| is|['’]s) going (?:wrong|right) with|how (?:are|have)) "
    r"(?:the knicks|we|they)(?: been)?(?: doing| playing)? (?:lately|recently)|"
    r"(?:the )?knicks recent form)"
)
_GAME_DETAIL = re.compile(
    r"\b(?:play by play|(?:last|final|first|opening) (?:play|possession)|"
    r"quarter|halftime|[1-4]q|q[1-4])\b"
)


def asks_season(question: str, state: dict[str, Any]) -> bool:
    q = normalize_text(question)
    if re.search(r"\b(?:take|opinion|contenders?|do you think|should|would|what if)\b", q):
        return False
    return bool(
        _LABEL.search(question)
        or _COVERAGE.search(q)
        or _LATEST.search(q)
        or _TITLE_CHANGE.fullmatch(q)
        or _RESULTS.fullmatch(q)
        or _FORM.fullmatch(q)
        or _LAST.search(q)
        or _THIS.search(q)
        or "year over year" in q
        or (
            state.get("season_comparison") and re.search(r"\b(?:both seasons|same comparison)\b", q)
        )
        or ((operation := result_operation(question)) and operation.kind == "change")
    )


@dataclass(frozen=True)
class SeasonRequest:
    releases: tuple[DatasetRelease, ...]
    question: str
    state: dict[str, Any]
    message: str = ""


async def published(db: AsyncSession) -> tuple[DatasetRelease, ...]:
    stmt = (
        select(DatasetRelease)
        .options(
            load_only(
                DatasetRelease.id,
                DatasetRelease.version,
                DatasetRelease.season,
                DatasetRelease.status,
                DatasetRelease.activated_at,
                DatasetRelease.validation_passed,
                DatasetRelease.source,
            )
        )
        .where(
            DatasetRelease.validation_passed.is_(True),
            or_(
                DatasetRelease.status == "active",
                and_(
                    DatasetRelease.status == "superseded", DatasetRelease.activated_at.is_not(None)
                ),
            ),
        )
        .order_by(
            (DatasetRelease.status == "active").desc(),
            DatasetRelease.activated_at.desc(),
            DatasetRelease.id.desc(),
        )
    )
    rows = (await db.scalars(stmt)).all()
    if not rows or rows[0].status != "active":
        return ()
    by_year = {}
    for release in rows:
        if release.season <= rows[0].season:
            by_year.setdefault(release.season, release)
    return tuple(by_year.values())


async def lookup_seasons(
    db: AsyncSession,
    releases: tuple[DatasetRelease, ...],
    question: str,
    state: dict[str, Any],
    *,
    operation: ResultOperation | None = None,
) -> SeasonRequest:
    change = _TITLE_CHANGE.fullmatch(normalize_text(question))
    if not change:
        return resolve_seasons(releases, question, state, operation=operation)
    champions = await db.scalars(
        select(Game.release_id)
        .where(
            Game.release_id.in_([r.id for r in releases[1:]]),
            Game.season_type == "playoffs",
            Game.status == "final",
            ((Game.home_team_id == "NYK") & (Game.home_score > Game.away_score))
            | ((Game.away_team_id == "NYK") & (Game.away_score > Game.home_score)),
        )
        .group_by(Game.release_id)
        .having(func.count() == 16)
    )
    winners = set(champions)
    title = max((r for r in releases if r.id in winners), key=lambda r: r.season, default=None)
    if not title:
        return SeasonRequest((), question, {}, "I can't verify a prior Knicks title season here.")
    metric = {
        "offense": "points per game and field goal percentage",
        "scoring": "points per game",
        "defense": "points allowed per game",
        "record": "record and win percentage",
    }[change[1]]
    prompt = f"Compare Knicks {metric} in {releases[0].season} vs {title.season}."
    return SeasonRequest((releases[0], title), prompt, {})


def resolve_seasons(
    releases: tuple[DatasetRelease, ...],
    question: str,
    state: dict[str, Any],
    *,
    operation: ResultOperation | None = None,
) -> SeasonRequest:
    if not releases:
        return SeasonRequest((), question, {})
    current = releases[0].season
    last = _label(int(current[:4]) - 1)
    q = normalize_text(question)
    years = _years(question)
    last_named = bool(_LAST.search(q))
    if last_named:
        years.add(last)
    if _THIS.search(q):
        years.add(current)
        if re.search(r"\b(?:and|than|to|vs|versus|against|with) last$", q):
            years.add(last)
    if (
        last_named
        and re.search(
            r"\b(?:than|compared (?:with|to)|vs|versus|relative to|since|from) "
            r"(?:the )?(?:last|previous|prior) (?:season|year)\b",
            q,
        )
    ) or "year over year" in q:
        years.add(current)
        years.add(last)
    operation = operation or result_operation(question)
    follow_result = operation and result_reference(q)
    if (
        not years
        and state.get("season_comparison")
        and (follow_result or re.search(r"\b(?:both seasons|same comparison)\b", q))
    ):
        versions = state["season_comparison"]["releases"]
        years.update(r.season for r in releases if r.version in versions)
        if len(years) != 2:
            return SeasonRequest((), question, {}, "Which two seasons should I compare?")
    previous = next((r for r in releases if r.version == state.get("release")), None)
    if operation and operation.kind == "change" and (not years or years == {current}):
        years.update((current, last))
    if operation and operation.kind == "gap" and follow_result and previous and years:
        years.add(previous.season)
    follow = bool(_FOLLOW.search(q) or phase_only(q) or follow_result)
    if not years:
        years.add(previous.season if follow and previous else current)
    chosen = tuple(
        sorted((r for r in releases if r.season in years), key=lambda r: r.season, reverse=True)
    )
    unavailable = years - {r.season for r in chosen}
    if unavailable or not chosen or len(chosen) > 2:
        available = ", ".join(r.season for r in releases)
        reason = (
            f"I don't have verified data for {', '.join(sorted(unavailable))}."
            if unavailable
            else "I can compare two seasons at a time."
        )
        return SeasonRequest((), question, {}, f"{reason} Archived seasons: {available}.")
    if len(chosen) != 1:
        return SeasonRequest(chosen, question, state)
    (release,) = chosen
    cleaned = _LABEL.sub(" ", question)
    cleaned = (
        _LAST.sub(
            lambda m: "playoffs" if m[0].endswith(("playoffs", "postseason")) else "season",
            cleaned.lower(),
        )
        if last_named
        else cleaned
    )
    cleaned = re.sub(
        r"\b(?:current season|this year|latest season)\b", "this season", cleaned, flags=re.I
    )
    if (
        previous
        and (asks_season(question, state) or follow)
        and (
            not cleaned.strip(" ?!.")
            or re.fullmatch(
                r"(?:(?:and|for|in|how about|what about|now|the|this|season|instead) ?)+",
                normalize_text(cleaned),
            )
        )
    ):
        cleaned = "regular season"
        follow = True
    if previous and previous.version != release.version and follow:
        # Keep measures and global player identities, never game IDs or a prior release's claims.
        scope = {
            k: v
            for k, v in state.get("scope", {}).items()
            if k
            in {
                "intent",
                "player_ids",
                "metric",
                "aggregation",
                "operation",
                "stat",
                "opponent_id",
                "home_away",
            }
        }
        scope.update(intent="analyst", data_version=release.version, season_type="regular")
        state = {
            "release": release.version,
            "scope": scope,
            "measure_set": state.get("measure_set"),
        }
    return SeasonRequest(chosen, cleaned.strip() or "regular season", state)


def _recent_scores(
    tools: AnalystTools, games: list[Game], results: bool
) -> tuple[PublishedClaim, dict[str, Any]]:
    games.sort(key=lambda g: (g.game_date, g.id), reverse=True)
    recent = games[:5]
    previous = games[5:10]
    scores = [tools.score(g) for g in recent]
    wins = sum(a > b for a, b in scores)
    losses = len(scores) - wins
    record = f"{wins} {'win' if wins == 1 else 'wins'} and {losses} "
    record += "loss" if losses == 1 else "losses"
    text = f"Through {recent[0].game_date}, the Knicks had {record} in their last {len(recent)}."
    used = recent
    if results or len(previous) < 5:
        text += (
            " "
            + "; ".join(
                f"{g.game_date}: {g.away_team_id} {g.away_score}, {g.home_team_id} {g.home_score}"
                for g in recent
            )
            + "."
        )
    else:
        before = [tools.score(g) for g in previous]
        used = recent + previous
        points, allowed = (sum(col) / 5 for col in zip(*scores, strict=True))
        old_points, old_allowed = (sum(col) / 5 for col in zip(*before, strict=True))
        change = (points - allowed) - (old_points - old_allowed)
        direction = "improved" if change > 0 else "fell" if change < 0 else "held steady"
        text += (
            f" Their average margin {direction} compared with the previous five. "
            f"They scored {points:.1f} per game instead of {old_points:.1f} "
            f"and allowed {allowed:.1f} instead of {old_allowed:.1f}."
        )
    version = tools.release.version
    scope = tools.scope
    assert scope is not None
    pinned = scope.model_copy(update={"game_ids": [g.id for g in recent]})
    return PublishedClaim(
        f"{version}:form:{recent[0].id}:{used[-1].id}",
        text,
        game_ids=frozenset(g.id for g in used),
    ), {
        "release": version,
        "scope_origin": "user",
        "scope": pinned.model_dump(mode="json", exclude_defaults=True),
    }


async def coverage_answer(
    tools: AnalystTools, releases: tuple[DatasetRelease, ...], state: dict[str, Any]
) -> tuple[PublishedClaim, dict[str, Any]] | None:
    q = normalize_text(tools.question)
    scope = tools.scope
    if not scope or scope.operation_reason:
        return None
    version = tools.release.version
    if _COVERAGE.search(q):
        dates = await tools.db.execute(
            select(DatasetRelease.season, func.max(Game.game_date), func.count(Game.id))
            .join(Game, Game.release_id == DatasetRelease.id)
            .where(DatasetRelease.id.in_([r.id for r in releases]), Game.status == "final")
            .group_by(DatasetRelease.season)
            .order_by(DatasetRelease.season.desc())
        )
        details = "; ".join(f"{year} through {day} ({n} games)" for year, day, n in dates)
        text = (
            f"I default to {releases[0].season}. Completed Knicks games: {details}. No live scores."
        )
        return PublishedClaim(f"coverage:{version}", text), state
    results = bool(_RESULTS.fullmatch(q))
    if results or _FORM.fullmatch(q):
        games = [g for g in tools.selected_games(scope) if g.status == "final"]
        if games:
            return _recent_scores(tools, games, results)
    latest = _LATEST.search(q)
    detail = _GAME_DETAIL.search(q)
    if not latest and not detail:
        return None
    games = [g for g in tools.selected_games(scope) if g.status == "final"]
    if not games:
        return None
    if (
        latest
        and not scope.player_ids
        and not detail
        and not scope.metric
        and re.search(r"\b(?:when|final score|who won|what was|how did|who did|result)\b", q)
    ):
        game = max(games, key=lambda g: (g.game_date, g.id))
        text = (
            f"{game.game_date} ({game.season}): {game.away_team_id} {game.away_score}, "
            f"{game.home_team_id} {game.home_score}."
        )
    elif detail:
        ids = state.get("scope", {}).get("game_ids", [])
        if len(ids) == 1 and re.search(r"\b(?:that|same) game\b", q) and not scope.date_start:
            games = [g for g in games if g.id in ids]
        if len(games) != 1 or games[0].data_status != "summary_only":
            return None
        game = games[0]
        if await tools.db.scalar(select(GameEvent.id).where(GameEvent.game_id == game.id).limit(1)):
            return None
        text = (
            f"I have the {game.game_date} final score and box score, "
            "but no verified play-by-play for that game."
        )
    else:
        return None
    pinned = scope.model_copy(
        update={
            "game_ids": [game.id],
            "date_start": game.game_date,
            "date_end": game.game_date,
            "relative_game_count": None,
            "relative_game_position": None,
        }
    )
    claim = PublishedClaim(
        f"{version}:game:{game.id}:coverage", text, game_ids=frozenset({game.id})
    )
    return claim, {
        "release": version,
        "scope_origin": "user",
        "scope": pinned.model_dump(mode="json", exclude_defaults=True),
    }


async def season_context_prefix(db: AsyncSession, release: DatasetRelease, latest: str) -> str:
    last = await db.scalar(
        select(func.max(Game.game_date)).where(
            Game.release_id == release.id, Game.status == "final"
        )
    )
    return (
        f"The newest published season is {latest}. This discussion uses {release.season}, "
        f"through {last}. No live game or injury feed. "
    )


def measure_request(question: str, state: dict[str, Any]) -> bool:
    if re.search(r"\b(?:should|would|could|opinion|take on|what if)\b", question):
        return False
    return bool(
        (state.get("scope") and result_operation(question))
        or re.search(
            r"\b(?:per game leader|games played|points per game|minutes per game|"
            r"percentages?|records?|field goals?|free throws?|makes and attempts|"
            r"(?:who|which team) did .{1,35} (?:play|face)|"
            r"(?:shoot|shot|shooting|percentage|better) from (?:three|deep|the line|the field))\b",
            question,
        )
        or (
            state.get("measure_set")
            and re.search(
                r"\b(?:those|these|same|each|those numbers|both|totals?|"
                r"those averages|per game|in the playoffs|full season)\b",
                question,
            )
        )
    )

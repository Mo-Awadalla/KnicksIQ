"""Compare like-for-like archived box-score populations across published seasons."""

from __future__ import annotations

import hashlib
import re
from typing import Any

from app.conversation.measure_calculation import calculate
from app.conversation.measure_request import (
    Measure,
    MeasureSet,
    measures_in,
    mode_for,
    previous_set,
    referenced_shot_measures,
    refers,
    supported,
    switch_mode,
)
from app.conversation.measure_sets import _axes, _populations
from app.conversation.publication import PublishedClaim
from app.conversation.result_math import (
    ResultOperation,
    result_operation,
    result_reference,
    subject_text,
)
from app.conversation.result_values import result_claim
from app.conversation.season_request import _years
from app.models.dataset_release import DatasetRelease
from app.services.analyst_citations import requested_sources
from app.services.analyst_context import load_archive
from app.services.analyst_tools import AnalystTools
from app.services.evidence_contracts import VerifiedClaim
from app.services.query_comparison_specs import MONTH_NAMES
from app.services.query_comparisons import appearance_window
from app.services.query_operations import RANKING_OPERATIONS, normalize_text
from app.services.query_resolution import ResolvedQuery, resolve_query
from app.services.season_scope import explicit_phase, playoff_round
from app.services.team_aliases import team_ids_in_text
from sqlalchemy.ext.asyncio import AsyncSession

_SEASON_REFERENCE = re.compile(
    r"\b(?:(?P<start>20\d{2})\s*[-–—/]\s*(?P<end>(?:20)?\d{2})(?![-/\d])(?:\s+season)?|"
    r"(?P<relative>this|current|latest|last|previous|prior|past) "
    r"(?:(?P<regular>regular) )?(?P<phase>postseason|playoffs|season|year)|"
    r"(?P<bare>last|previous)(?=\s*[?.!]*$)|(?:both|each|the two) seasons)\b",
    re.I,
)
_PLAYER_REFERENCE = re.compile(r"\b(?:he|him|his|that player)\b")
_TEAM_REFERENCE = re.compile(r"\b(?:team|knicks|nyk|we|our|us)\b")
_BARE_COMPARISON = re.compile(
    r"^compare (?:this|the current) season (?:to|with|vs|versus|and) "
    r"(?:the )?(?:last|previous)(?: season)?(?: overall)?$"
)
_CONTINUATION = re.compile(r"\b(?:both seasons|same comparison|each season)\b")
_SEPARATOR = re.compile(
    r"\b(?:versus|vs\.?|compared (?:with|to|against)|relative to|than|to|and)\b", re.I
)
_SCOPE_WORDS = re.compile(
    r"\b(?:home|away|road|regular season|playoffs?|postseason|play in|"
    r"overall|first \w+|last \w+ (?:games|appearances)|" + "|".join(MONTH_NAMES) + r")\b"
)
_SHOOTING = re.compile(r"\b(?:shooting|shoot|shot)\b")
_GENERAL = re.compile(
    r"\b(?:better|averaging|improv\w*|compar\w*|how (?:did|is|are) .* (?:doing|do))\b"
)
_NOT_BOX_SCORE = re.compile(
    r"\b(?:clutch|crunch time|on off|efficien\w*|injur\w*|"
    r"more than \d+|less than \d+|streak|leaderboard|playmaking|midrange|\d+ point games)\b"
)
_CONDITIONAL_RECORD = re.compile(r"\b(?:with|without|when)\b")
_OUTCOME_SCOPE = re.compile(r"\b(?:in|during|only) (?:the )?(?:wins?|loss(?:es)?)\b")
_FULL_SCOPE = re.compile(r"\b(?:overall|(?:full|whole|entire) (?:regular )?season)\b")
_MATCHED_PROGRESS = re.compile(
    r"\b(?:at (?:the )?same point|(?:the )?same number of "
    r"(?P<basis>appearances|(?:team )?games))\b",
    re.I,
)
_TEAM_ONLY = frozenset({"record", "win_percentage", "loss_percentage", "points_allowed", "margin"})
_PLAYER_ONLY = frozenset({"minutes", "plus_minus"})
_TOTAL_MODES = frozenset({"made", "attempted", "total"})
_RECORD_AND_RATE = (
    Measure(key="record", mode="total"),
    Measure(key="win_percentage", mode="percentage"),
)
_PLAYER_RATES = tuple(Measure(key=key, mode="average") for key in ("points", "assists", "rebounds"))
_SHOOTING_RATES = tuple(
    Measure(key=key, mode="percentage") for key in ("field_goals", "three_pointers", "free_throws")
)


def _remove_seasons(question: str) -> str:
    def phase(match: re.Match[str]) -> str:
        if match["regular"]:
            return " regular season "
        if (match["phase"] or "").lower() in {"postseason", "playoffs"}:
            return " playoffs "
        return " "

    return _SEASON_REFERENCE.sub(phase, question)


def _season_clauses(
    question: str, releases: tuple[DatasetRelease, DatasetRelease]
) -> tuple[str, str] | None:
    """Two explicitly separated clauses, ordered by release rather than sentence order."""
    markers = list(_SEASON_REFERENCE.finditer(question))
    newest, older = (release.season for release in releases)
    if not markers:
        for separator in _SEPARATOR.finditer(question):
            left, right = question[: separator.start()], question[separator.end() :]
            left_years, right_years = _years(left), _years(right)
            if left_years == {newest} and right_years == {older}:
                return left, right
            if left_years == {older} and right_years == {newest}:
                return right, left
        return None
    if len(markers) > 2:
        return None
    seasons = []
    for marker in markers:
        if marker["start"]:
            seasons.append(f"{marker['start']}-{marker['end'][-2:]}")
        elif (marker["relative"] or "").lower() in {"this", "current", "latest"}:
            seasons.append(newest)
        elif marker["relative"] or marker["bare"]:
            seasons.append(older)
        else:
            return None
    if seasons == [older]:
        seasons.insert(0, newest)
    if set(seasons) != {newest, older}:
        return None

    lower = markers[0].end() if len(markers) == 2 else 0
    separators = list(_SEPARATOR.finditer(question, lower, markers[-1].start()))
    if not separators:
        return None
    separator = separators[0] if len(markers) == 2 else separators[-1]
    left = _remove_seasons(question[: separator.start()])
    right = _remove_seasons(question[separator.end() :])
    return (left, right) if seasons[0] == newest else (right, left)


def _has_scope(side: str, *, opponent_clause: bool) -> bool:
    q = normalize_text(side)
    return bool(
        _SCOPE_WORDS.search(q)
        or _OUTCOME_SCOPE.search(q)
        or re.search(r"\b20\d{2}-\d{2}-\d{2}\b", side)
        or opponent_clause
        and team_ids_in_text(side) - {"NYK"}
    )


def _measures(
    question: str, q: str, prior: MeasureSet, *, player: bool
) -> tuple[tuple[Measure, ...], bool]:
    named = measures_in(question)
    if named:
        return (switch_mode(named, "average") if mode_for(q) is None else named), False
    if re.search(r"\b(?:defen[cs]e|defensively)\b", q):
        return (), False
    if prior.measures and (named_shots := referenced_shot_measures(question, prior.measures)):
        return named_shots, False
    if _SHOOTING.search(q):
        return _SHOOTING_RATES, False
    if prior.measures and not re.search(r"\b(?:better|improv\w*)\b", q):
        return switch_mode(prior.measures, mode_for(q)), False
    if _GENERAL.search(q) or (not player and re.search(r"\b(?:wins?|losses|won|lost)\b", q)):
        return (_PLAYER_RATES if player else _RECORD_AND_RATE), player
    return (), False


def _scope(
    current: ResolvedQuery,
    previous: ResolvedQuery | None,
    q: str,
    player_ids: list[int],
    spec: MeasureSet,
) -> ResolvedQuery:
    phase = (
        "combined"
        if "phase" in spec.axes
        else explicit_phase(q)
        or (previous.season_type if previous else None)
        or current.season_type
        or "regular"
    )
    interval = current.date_start or current.date_end or current.relative_game_count
    inherited_window = previous if previous and not interval else current
    venue = current.home_away or (previous.home_away if previous else None)
    outcome = current.game_result or (previous.game_result if previous else None)
    return ResolvedQuery(
        data_version=current.data_version,
        intent="analyst",
        operation="player_metric" if player_ids else None,
        player_ids=player_ids,
        opponent_id=current.opponent_id or (previous.opponent_id if previous else None),
        season_type=phase,
        date_start=inherited_window.date_start,
        date_end=inherited_window.date_end,
        relative_game_count=inherited_window.relative_game_count,
        relative_game_position=inherited_window.relative_game_position,
        team_game_window=inherited_window.team_game_window,
        home_away=None if "venue" in spec.axes else venue,
        game_result=None if "outcome" in spec.axes else outcome,
    )


def _reverse(question: str, older: str) -> bool:
    """Direction of 'last season than this' versus 'from last season to this'."""
    markers = list(_SEASON_REFERENCE.finditer(question))
    if len(markers) != 2:
        return False
    first = markers[0]
    old_first = (
        first["start"] == older[:4]
        or bool(first["bare"])
        or (first["relative"] or "").lower() in {"last", "previous", "prior", "past"}
    )
    return not old_first if re.search(r"\bfrom\s*$", question[: first.start()], re.I) else old_first


def _caveat(claims: list[VerifiedClaim], spec: MeasureSet, broad_player: bool) -> str:
    if any(m.mode in _TOTAL_MODES and m.key not in {"record", "games"} for m in spec.measures):
        return (
            "Raw totals can reflect different amounts of playing time. "
            "They do not show improvement on their own."
        )
    if broad_player:
        return "Box-score rates alone don't settle it. A small sample can move them quickly."
    samples = {claim.sample_size for claim in claims}
    if len(samples) > 1:
        return "The samples differ in size. These figures cover only the games observed."
    return ""


async def compare_seasons(
    db: AsyncSession,
    releases: tuple[DatasetRelease, DatasetRelease],
    question: str,
    state: dict[str, Any],
    request_id: str,
    *,
    operation: ResultOperation | None = None,
) -> tuple[PublishedClaim, dict[str, Any]] | None:
    versions = [release.version for release in releases]
    if releases[0].season == releases[1].season or not all(
        release.validation_passed
        and (
            release.status == "active"
            or release.status == "superseded"
            and release.activated_at is not None
        )
        for release in releases
    ):
        return None
    original = normalize_text(question)
    progress = _MATCHED_PROGRESS.search(question)
    if progress:
        question = _MATCHED_PROGRESS.sub(" ", question)
    wording = _remove_seasons(question)
    wording = re.sub(
        r"\bshooting splits\b",
        "field goal percentage, three-point percentage and free-throw percentage",
        wording,
        flags=re.I,
    )
    q = normalize_text(wording)
    if not supported(q) or requested_sources(question) or _NOT_BOX_SCORE.search(q):
        return None

    operation = operation or result_operation(question)
    math_followup = bool(operation and result_reference(original))
    bare_comparison = bool(_BARE_COMPARISON.fullmatch(original))
    continuation = bool(
        refers(original) or _CONTINUATION.search(original) or bare_comparison or math_followup
    )
    memory = state.get("season_comparison", {})
    same_pair = continuation and memory.get("releases") == versions
    prior = (
        MeasureSet.model_validate(state["measure_set"])
        if same_pair and state.get("measure_set")
        else MeasureSet(measures=())
    )
    previous: list[ResolvedQuery | None] = [None, None]
    if same_pair and not _FULL_SCOPE.search(q):
        previous = [ResolvedQuery.model_validate(value) for value in memory["scopes"]]
    elif (bare_comparison or math_followup) and state.get("scope", {}).get("intent"):
        saved = ResolvedQuery.model_validate(state["scope"])
        prior = previous_set(saved, state)
        if math_followup and state.get("release") in versions and not _FULL_SCOPE.search(q):
            # Only share relative filters. Dates and arbitrary game selections
            # are bound to one release and cannot define the matching season.
            if saved.date_start or saved.date_end or saved.threshold or state.get("game_selection"):
                return None
            previous = [saved, saved]
    paired = _season_clauses(question, releases)
    if paired:
        requested_modes = {mode_for(normalize_text(side)) for side in paired} - {None}
        left, right = ({(m.key, m.mode) for m in measures_in(side)} for side in paired)
        if len(requested_modes) > 1 or left and right and left != right:
            return None
    asymmetric = bool(
        paired and all(_has_scope(side, opponent_clause="against" in q) for side in paired)
    )
    sides = paired if paired and asymmetric else (wording, wording)
    scopes = [
        await resolve_query(
            db, subject_text(side, operation), intent="analyst", data_version=version
        )
        for side, version in zip(sides, versions, strict=True)
    ]
    if any(
        scope.operation_reason
        or scope.periods
        or scope.threshold
        or scope.operation in RANKING_OPERATIONS | {"player_leaderboard", "player_game_summary"}
        or scope.clarification_reason not in {None, "ambiguous_metric"}
        or scope.comparison
        and any(
            group.kind not in {"season_phase", "home_away", "opponent"}
            for group in scope.comparison.groups
        )
        for scope in scopes
    ):
        return None

    player_ids = list(dict.fromkeys(pid for scope in scopes for pid in scope.player_ids))
    named_ids = bool(player_ids)
    teams = team_ids_in_text(wording)
    player_reference = bool(_PLAYER_REFERENCE.search(q))
    team_reference = bool(_TEAM_REFERENCE.search(q))
    if not player_ids and (
        player_reference or (same_pair or bare_comparison or math_followup) and not team_reference
    ):
        player_ids = state.get("scope", {}).get("player_ids", [])
    if (player_reference and not named_ids and len(player_ids) != 1) or len(player_ids) > 2:
        return None
    if not player_ids and (
        (teams - {"NYK"} and "NYK" not in teams)
        or not (
            team_reference or same_pair or (bare_comparison or math_followup) and prior.measures
        )
    ):
        return None

    measures, broad_player = _measures(wording, q, prior, player=bool(player_ids))
    keys = {m.key for m in measures}
    if not measures or len(measures) > 6 or keys & (_TEAM_ONLY if player_ids else _PLAYER_ONLY):
        return None
    if "record" in keys and _CONDITIONAL_RECORD.search(q):
        return None
    if not player_ids and len(teams) > 1 and not re.search(r"\b(?:against|versus|vs)\b", q):
        return None
    if operation and len(measures) != 1:
        return None
    if named_ids and len(player_ids) > 1:
        named = set(player_ids)
        if any(set(scope.player_ids) != named for scope in scopes):
            return None
    if previous[0] and previous[0].player_ids != player_ids:
        previous = [None, None]

    side_text = [normalize_text(side) for side in sides]
    axes = _axes(side_text[0], scopes[0], measures, prior)
    if asymmetric and (axes or _axes(side_text[1], scopes[1], measures, prior)):
        return None
    opponents = prior.opponents
    if comparison := scopes[0].comparison:
        if "opponent" in axes:
            opponents = tuple(group.opponent_id for group in comparison.groups if group.opponent_id)
    if len(axes) > 2 or not asymmetric and "opponent" not in axes and len(teams - {"NYK"}) > 1:
        return None
    spec = MeasureSet(
        measures=measures, axes=axes, opponents=opponents if "opponent" in axes else ()
    )
    for index, (scope, side) in enumerate(zip(scopes, side_text, strict=True)):
        updates: dict[str, Any] = {}
        if not player_ids and keys & _TEAM_ONLY and not _OUTCOME_SCOPE.search(side):
            updates["game_result"] = None
        if playoff_round(side):
            updates["season_type"] = "playoffs"
        if player_ids and not scope.relative_game_count and (window := appearance_window(side)):
            updates.update(relative_game_count=window.count, relative_game_position=window.position)
        scopes[index] = _scope(
            scope.model_copy(update=updates), previous[index], side, player_ids, spec
        )
    appearance_progress = bool(progress and (progress["basis"] or "").lower() == "appearances")
    if axes and (progress or any(scope.relative_game_count for scope in scopes)):
        return None
    if appearance_progress and len(player_ids) != 1:
        return None

    text: list[str] = []
    claims: list[VerifiedClaim] = []
    matched_count: int | None = None
    roster: dict[int, str] = {}
    for index, (release, scope) in enumerate(zip(releases, scopes, strict=True)):
        if progress and index == 1:
            if not matched_count:
                return None
            scope = scope.model_copy(
                update={
                    "relative_game_count": matched_count,
                    "relative_game_position": "first",
                    "team_game_window": not appearance_progress,
                }
            )
            scopes[index] = scope
        tools = AnalystTools(db, release, question, release.season, {})
        tools.request_id = request_id
        games, tools.rows, tools.conferences = await load_archive(db, release)
        tools.games = [
            game for game in games if game.status == "final" and game.home_score != game.away_score
        ]
        tools.scope = scope
        if player_ids:
            roster = {p.id: p.full_name for _, p in tools.rows}
            present = [pid for pid in player_ids if pid in roster]
            if not present:
                text.append(
                    f"No appearances for that player in the {release.season} Knicks archive."
                )
                continue
            if len(present) != len(player_ids):
                return None
        season_claims = await calculate(tools, spec, _populations(scope, spec), player_ids)
        if progress and index == 0:
            matched_count = (
                season_claims[0].sample_size
                if appearance_progress
                else len(tools.selected_games(scope))
            )
        claims.extend(season_claims)
        text.extend(claim.statement for claim in season_claims)
    if not claims:
        return None
    serialized = [scope.model_dump(mode="json", exclude_defaults=True) for scope in scopes]
    anchor = {
        "release": versions[0],
        "scope_origin": "verified_followup" if continuation else "user",
        "scope": serialized[0],
        "measure_set": spec.model_dump(mode="json", exclude_defaults=True),
        "season_comparison": {"releases": versions, "scopes": serialized},
    }
    if operation and len({c.season for c in claims}) == 2:
        derived = result_claim(
            operation,
            question,
            spec,
            claims,
            roster,
            {r.season: s for r, s in zip(releases, scopes, strict=True)},
            reverse=_reverse(question, releases[1].season),
        )
        return (derived, anchor) if derived else None
    if operation:
        text.insert(0, "I can't compare both seasons.")
    else:
        text.append(_caveat(claims, spec, broad_player))
    subject = claims[0].subject_id if len({claim.subject_id for claim in claims}) == 1 else None
    identity = hashlib.sha256(" ".join(claim.claim_id for claim in claims).encode()).hexdigest()
    return PublishedClaim(
        authority=f"season-comparison:{identity}",
        text=" ".join(filter(None, text)),
        subject=subject,
        game_ids=frozenset(gid for claim in claims for gid in claim.game_ids or ()),
    ), anchor

"""The operations this service supports and the measures a question can name.

An operation is a fixed vocabulary rather than a model's paraphrase: each one is a
calculation the archive can run over its games. `query_operation_decisions` matches an
asked question to one of them; the threshold, aggregation and statistic parsed here mean
the same thing on every path.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict

Operation = Literal[
    "player_metric",
    "player_threshold",
    "player_leaderboard",
    "player_game_summary",
    "team_record",
    "win_count",
    "loss_count",
    "game_count",
    "points_total",
    "points_average",
    "points_allowed",
    "average_margin",
    "highest_scoring_game",
    "lowest_scoring_game",
    "lowest_opponent_points_game",
    "largest_win_margin",
    "largest_loss_margin",
    "longest_losing_streak",
    "longest_winning_streak",
    "game_swings",
    "score_threshold",
    "period_scoring",
    "result_split",
]
OPERATIONS = frozenset(Operation.__args__)
TEAM_OPERATIONS = OPERATIONS - {
    "player_metric",
    "player_threshold",
    "player_leaderboard",
    "player_game_summary",
}
# Operations that select games out of a considered population instead of summing it.
RANKING_OPERATIONS = frozenset(
    {
        "game_swings",
        "highest_scoring_game",
        "lowest_scoring_game",
        "lowest_opponent_points_game",
        "largest_win_margin",
        "largest_loss_margin",
        "longest_losing_streak",
        "longest_winning_streak",
        "score_threshold",
    }
)
STREAK_OPERATIONS = frozenset({"longest_losing_streak", "longest_winning_streak"})
# Operations an aggregate cannot answer: they name a subject the question itself fixes.
PLAYER_SUBJECT_OPERATIONS = frozenset(
    {"points_average", "points_total", "largest_win_margin", "largest_loss_margin"}
) | {"highest_scoring_game", "lowest_scoring_game"}
# A broad "how did he do" ask names no measure, so one pinned game is answered by that
# game's own box-score line: the basic statline plus the game's final score. The measures
# are finite, and an ask that names one of its own keeps its own operation instead.
GAME_SUMMARY_STATS: tuple[str, ...] = ("points", "rebounds", "assists")
GAME_SUMMARY_METRICS = frozenset(f"{stat}:game" for stat in GAME_SUMMARY_STATS)
GAME_SCORE_METRIC = "game_score"

ThresholdSubject = Literal["own_points", "opponent_points", "margin", "deficit"]
ThresholdComparator = Literal[">=", ">", "<", "<=", "="]
RequestedAggregation = Literal["average", "total"]


class RequestedMeasure(BaseModel):
    """One supported measure the question itself asks for.

    A compound request carries an ordered list of these, so no measure is silently
    replaced by another one that happened to match first.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Operation
    stat: str | None = None
    aggregation: RequestedAggregation | None = None


_COMPARATOR_WORDS: dict[str, ThresholdComparator] = {
    "exactly": "=",
    "equal to": "=",
    "at least": ">=",
    "at most": "<=",
    "more than": ">",
    "over": ">",
    "above": ">",
    "fewer than": "<",
    "less than": "<",
    "under": "<",
    "below": "<",
}
_COMPARATOR_PHRASES: dict[ThresholdComparator, str] = {
    "=": "exactly",
    ">=": "at least",
    ">": "more than",
    "<": "fewer than",
    "<=": "at most",
}
_SUBJECT_PHRASES: dict[ThresholdSubject, str] = {
    "own_points": "points",
    "opponent_points": "points",
    "margin": "points",
    "deficit": "points",
}


class ThresholdSpec(BaseModel):
    """A numeric cutoff with the subject it measures and the comparison it uses."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    subject: ThresholdSubject
    comparator: ThresholdComparator
    value: int

    def accepts(self, measured: float) -> bool:
        if self.comparator == "=":
            return measured == self.value
        if self.comparator == ">=":
            return measured >= self.value
        if self.comparator == ">":
            return measured > self.value
        if self.comparator == "<=":
            return measured <= self.value
        return measured < self.value

    def describe(self, unit: str | None = None) -> str:
        """Describe the cutoff, naming the counting stat the caller actually measured.

        `unit` (for example "assists") replaces the team-points vocabulary only for a
        player's own counting stat; a margin, deficit or opponent cut-off keeps the subject
        it measures. Without a unit the team rendering still says "points".
        """
        phrase = _COMPARATOR_PHRASES[self.comparator]
        subject = unit if unit and self.subject == "own_points" else _SUBJECT_PHRASES[self.subject]
        return f"{phrase} {self.value} {subject}"


@dataclass(frozen=True)
class OperationDecision:
    """The resolved operation, or the honest reason this ask is refused or clarified."""

    operation: Operation | None = None
    reason: str | None = None
    clarification: str | None = None
    options: tuple[str, ...] = ()
    threshold: ThresholdSpec | None = None
    stat: str | None = None
    measures: tuple[RequestedMeasure, ...] = ()
    aggregation: RequestedAggregation | None = None


_THRESHOLD_ASK = re.compile(
    r"\b(?P<comparator>"
    + "|".join(sorted((re.escape(word) for word in _COMPARATOR_WORDS), key=len, reverse=True))
    + r")\s+(?P<value>\d{1,3})\b"
)
_MARGIN_SUBJECT = re.compile(r"\b(?:margin(?: of)?|won by|lost by|win by|lose by|beat\b.*\bby)\s*$")
_AVERAGE_ASK = re.compile(r"\b(?:average|avg|mean|per game|per appearance|[parm]pg)\b")
_TOTAL_ASK = re.compile(r"\b(?:total|totals|combined)\b")
_OPPONENT_SUBJECT = re.compile(
    r"\b(?:allow(?:ed|ing)?|gave up|give up|conced(?:e|ed|ing)|"
    r"(?:hold|held|holding|keep|kept)\s+[\w ]+|opponents?(?:\s+(?:score|scored))?)\s*$"
)
_SCORE_PREDICATE = re.compile(r"\b(?:scores?|scored|scoring|put up)\s*$")
_CUTOFF_CONTEXT = re.compile(
    r"\b(?:in|for|per|at|on|during|against|over|from|by|and|or|this|last)\b"
)
_CUTOFF_WINDOW = re.compile(r"^(?:games?|appearances?|seasons?|years?|months?|weeks?)\b")
# A follow-up that points back at an earlier game, stretch or possession. It is answerable
# only from a verified anchor, never from the transcript or a season-wide metric.
REFERENTIAL_ASK = re.compile(
    r"\b(?:that|this|the same|the other)\s+game\b"
    r"|\bin that game\b|\bduring it\b|\bduring that\b"
    r"|\bafter that\b|\bbefore that\b"
    r"|\bthat (?:run|stretch|sequence|possession|quarter|half|comeback|surge)\b"
    r"|\bthe final possession\b|\bthe final (?:two minutes|minute)\b"
    r"|\btell me more\b|\bshow me the receipts\b|\bwhat happened next\b"
    r"|\bwho was on the floor then\b|\bwhy was that\b|\bhow long did that\b"
    r"|\bdid they recover\b|\bcompare that with\b"
)
CLOSEST_GAME = re.compile(r"\bclosest (?:(?:new york )?knicks |nyk )?game\b")
GAME_CHOICES = re.compile(r"^which (?:\w+ ){0,4}games? (?:do|did) you mean$")
_RANKING_WORD = re.compile(
    r"\b(?:most|best|worst|longest|highest|lowest|fewest|biggest|largest|top|rank|ranked)\b"
)
_RUN_ASK = re.compile(r"\b(?:runs?|stretch(?:es)?|deficits?|collapses?|collpase|droughts?)\b")
_QUARTER_ASK = re.compile(r"\b(?:quarter|q[1-4])\b")
_UNIT_COMPARISON = re.compile(r"\b(?:offense or (?:the )?defense|defense or (?:the )?offense)\b")
_SCORING_RUN = re.compile(r"\b(?:late|scoring|unanswered|opponent|decisive) runs?\b")
_KEY_SEQUENCE = re.compile(r"\b(?:key|decisive) (?:sequences?|possessions?|plays?|moments?)\b")


def needs_game_scope(q: str) -> bool:
    return bool(
        CLOSEST_GAME.search(q)
        or GAME_CHOICES.search(q)
        or re.fullmatch(r"who (?:is|was) (?:better|worse|stronger)", q)
        or _UNIT_COMPARISON.search(q)
        or _KEY_SEQUENCE.search(q)
        or _SCORING_RUN.search(q)
        or (_RUN_ASK.search(q) and REFERENTIAL_ASK.search(q))
        or (_RANKING_WORD.search(q) and (_RUN_ASK.search(q) or _QUARTER_ASK.search(q)))
    )


_PLAYER_STAT_ASKS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"\beffective field[ -]goal\s+(?:percentage|pct|percent)\b"),
        "effective_field_goal_percentage",
    ),
    (
        re.compile(r"\b(?:three|3)[ -]point(?:ers?)?\s+(?:percentage|pct|percent|accuracy)\b"),
        "three_point_percentage",
    ),
    (
        re.compile(r"\bfield[ -]goal\s+(?:percentage|pct|percent)\b"),
        "field_goal_percentage",
    ),
    (re.compile(r"\bfree[ -]throw\s+(?:percentage|pct|percent)\b"), "free_throw_percentage"),
    (re.compile(r"\btrue shooting\b"), "true_shooting_percentage"),
    (re.compile(r"\bassist[ -](?:to[ -])?turnover ratio\b"), "assist_turnover_ratio"),
    (re.compile(r"\btriple[ -]doubles?\b"), "triple_doubles"),
    (re.compile(r"\bdouble[ -]doubles?\b"), "double_doubles"),
)
_THREE_POINT_ACCURACY_SHORTHAND = re.compile(r"\bfrom three\b|\bthree[ -]point shooting\b")
_THREE_POINT_ATTEMPT_SHARE = re.compile(
    r"\b(?:share|percent(?:age)?|fraction|proportion)\s+of\s+"
    r"(?:(?:all|his|her|their|the)\s+)*(?:[a-z]+(?: s|s)\s+)?(?:field goals?\s+)?"
    r"(?:shots?|attempts?)\s+"
    r"(?:(?:came|come|were|are|taken)\s+)?(?:from\s+(?:three|3)|threes)\b"
    r"|\b(?:(?:three|3) point attempt share|3pa rate|3pa fga)\b"
)
_STARTS_ASK = re.compile(
    r"\bhow many (?:games|starts)\b[^.?!]*\bstart(?:ed|s)?\b|\bhow many starts\b"
)
PERCENTAGE_STATS = frozenset(
    {
        "field_goal_percentage",
        "three_point_percentage",
        "free_throw_percentage",
        "true_shooting_percentage",
        "effective_field_goal_percentage",
    }
)
RATIO_STATS = frozenset({"assist_turnover_ratio"})


_WORD_BOUNDARIES = str.maketrans(dict.fromkeys("\u2018\u2019\u02bc\u2010\u2011\u2013\u2014", " "))


def normalize_text(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value.translate(_WORD_BOUNDARIES))
    ascii_value = decomposed.encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", ascii_value.lower()).strip()


_SYMBOLS: dict[str, ThresholdComparator] = {
    ">=": ">=",
    "<=": "<=",
    "=": "=",
    "==": "=",
    ">": ">",
    "<": "<",
    "≥": ">=",
    "≤": "<=",
}
_PREFIX = re.compile(r"(?<!\d)(>=|<=|==|[=><≥≤])\s*(?=\d)")
_POSTFIX = re.compile(
    r"\b(\d{1,3})(?:([+-])(?=\s|$|[?.!,])|"
    r"( (?:points?|pts|assists?|rebounds?|steals?|blocks?|minutes?|threes|turnovers?))?"
    r" or (more|less|fewer)\b)",
    re.I,
)


def threshold_text(question: str) -> str:
    """Keep comparison signs before punctuation and spacing are normalized away."""

    def postfix(m: re.Match[str]) -> str:
        comparison = "at least" if m[2] == "+" or (m[4] or "").lower() == "more" else "at most"
        return f"{comparison} {m[1]}{m[3] or ''}"

    question = _POSTFIX.sub(postfix, question)
    question = _PREFIX.sub(lambda m: f" {_COMPARATOR_PHRASES[_SYMBOLS[m[1]]]} ", question)
    return normalize_text(question.replace("%", " percent "))


_TRACKING = re.compile(
    r"\b(?:defender distance|distance (?:to|from) (?:the |his )?(?:closest |nearest )?defender|"
    r"average (?:running |movement )?speed|optical tracking|tracking (?:data|stats|numbers)|"
    r"touches per (?:game|possession)|(?:average|total|how many) touches)\b"
)


def tracking_limit(q: str) -> str | None:
    if _TRACKING.search(q):
        return "I don't have player tracking data for that. The box score can't tell us."
    return None


_OUTCOME_RATE = re.compile(
    r"\b(?:win(?:s|ning)?|loss(?:es)?|losing|w|l)\s+(?:percentage|percent|pct|rate)\b"
)
_WIN = re.compile(r"\bwins?\b")
_LOSS = re.compile(r"\bloss(?:es)?\b")
_US = r"(?:we|they|you|(?:(?:the|this|our) )?(?:knicks|team|group|squad)|new york|nyk)"
_WIN_OPINION = re.compile(
    r"\bwin (?:it all|(?:(?:the|a|an|another|nba) )*"
    r"(?:titles?|championships?|rings?|chip|cup|finals|east|conference))\b|"
    r"\b(?:enough|takes?) to win\b|"
    rf"\breasons? (?:(?:that|why) )?{_US} win\b"
)
_WIN_FORECAST = re.compile(
    rf"\b(?:can|could|will|would|should) {_US} (?:(?:ever|actually|really|still|even) )?win\b"
)
_EXPLICIT_RESULT = re.compile(
    r"\b(?:in|only|during)\s+(?:(?:their|its|the|knicks|new york|nyk|s)\s+)*"
    r"(?:wins?|loss(?:es)?)\b"
)
_RECORD_NOUN = re.compile(
    r"^record\b|\b(?:the|their|our|your|a|s|win loss|w l|overall|"
    r"home|road|away|season|playoff|postseason)\s+record\b"
)
_RECORD_VERB = re.compile(r"\b(?:did|does|do|can|could|would|will)\b.*\brecord\b")


def names_outcome_rate(normalized_question: str) -> bool:
    return bool(_OUTCOME_RATE.search(normalized_question))


def without_outcome_rates(normalized_question: str) -> str:
    return _OUTCOME_RATE.sub("", normalized_question)


def without_win_opinions(normalized_question: str) -> str:
    return _WIN_OPINION.sub("", normalized_question)


def is_record_request(question: str) -> bool:
    """A record spans both outcomes; explicit subsets still take precedence."""
    return _is_record_request(without_outcome_rates(normalize_text(question)))


def _is_record_request(q: str) -> bool:
    if _EXPLICIT_RESULT.search(q):
        return False
    both = re.search(r"\b(?:wins?|won)\b", q) and re.search(r"\b(?:loss(?:es)?|lose|lost)\b", q)
    if both and re.search(r"\b(?:compare|comparison|versus|vs|better|by average|per game)\b", q):
        return False
    noun = _RECORD_NOUN.search(q) or (re.search(r"\brecord\b", q) and not _RECORD_VERB.search(q))
    return bool(noun or both)


def result_filter(normalized_question: str) -> Literal["W", "L"] | None:
    """A rate is a measure, not a result; a split needs both results."""
    population = _WIN_FORECAST.sub(
        "", without_win_opinions(without_outcome_rates(normalized_question))
    )
    if _is_record_request(population):
        return None
    wins, losses = _WIN.search(population), _LOSS.search(population)
    if bool(wins) == bool(losses):
        return None
    return "W" if wins else "L"


def _threshold(
    q: str, *, counting_units: tuple[str, ...]
) -> ThresholdSpec | Literal["unsupported"] | None:
    threshold = None
    for match in _THRESHOLD_ASK.finditer(q):
        predicate = q[: match.start()]
        suffix = q[match.end() :].lstrip()
        if _CUTOFF_WINDOW.match(suffix):
            continue
        unit = _CUTOFF_CONTEXT.split(suffix, maxsplit=1)[0].strip()
        if threshold is not None:
            return "unsupported"
        subject: ThresholdSubject
        if _MARGIN_SUBJECT.search(predicate):
            subject = (
                "deficit" if re.search(r"\b(?:lost|lose|losing|losses?)\b", predicate) else "margin"
            )
        elif _OPPONENT_SUBJECT.search(predicate):
            subject = "opponent_points"
        else:
            subject = "own_points"
        if unit and unit not in {"point", "points"}:
            if subject != "own_points" or unit not in counting_units:
                return "unsupported"
        elif not unit and subject == "own_points" and not _SCORE_PREDICATE.search(predicate):
            return "unsupported"
        threshold = ThresholdSpec(
            subject=subject,
            comparator=_COMPARATOR_WORDS[match.group("comparator")],
            value=int(match.group("value")),
        )
    return threshold


def names_three_point_attempt_share(normalized_question: str) -> bool:
    return bool(_THREE_POINT_ATTEMPT_SHARE.search(normalized_question))


def _player_stat(q: str) -> str | None:
    for pattern, stat in _PLAYER_STAT_ASKS:
        if pattern.search(q):
            return stat
    if re.search(r"\bhow many threes\b.*\b(?:make|made|hit)\b", q):
        return None
    if _THREE_POINT_ACCURACY_SHORTHAND.search(_THREE_POINT_ATTEMPT_SHARE.sub("", q)):
        return "three_point_percentage"
    return "starts" if _STARTS_ASK.search(q) else None


def player_stat(question: str) -> str | None:
    """The specific canonical shooting stat a question names, if any."""
    return _player_stat(normalize_text(question))


def requested_aggregation(question: str) -> RequestedAggregation | None:
    """The aggregation the question itself asks for, never a model's suggestion."""
    q = normalize_text(question)
    if _AVERAGE_ASK.search(q) and not re.search(r"\btotals?\b", q):
        return "average"
    if _TOTAL_ASK.search(q):
        return "total"
    if re.search(r"\bhow many\b", q):
        return "total"
    return None


_MEASURE_CLAUSE = re.compile(r"[,;]|\band\b", re.IGNORECASE)
_POINTS_ALLOWED = re.compile(r"\bpoints? allowed\b|\ballowed\b")
_MARGIN_MEASURE = re.compile(r"\b(?:margin|margins|point differential|differential)\b")
_SCORING_WORD = re.compile(r"\b(?:scor\w*|points?)\b")


def _requested_measures(question: str) -> tuple[RequestedMeasure, ...]:
    """Keep each raw clause's own operation and aggregation."""
    aggregation = requested_aggregation(question)
    if aggregation is None:
        return ()
    found: list[RequestedMeasure] = []
    for clause in _MEASURE_CLAUSE.split(question):
        clause_aggregation = requested_aggregation(clause) or aggregation
        normalized = normalize_text(clause)
        if _MARGIN_MEASURE.search(normalized):
            candidate = RequestedMeasure(operation="average_margin", aggregation=clause_aggregation)
        elif _POINTS_ALLOWED.search(normalized) and _SCORING_WORD.search(normalized):
            candidate = RequestedMeasure(operation="points_allowed", aggregation=clause_aggregation)
        elif _SCORING_WORD.search(normalized):
            candidate = RequestedMeasure(
                operation=("points_average" if clause_aggregation == "average" else "points_total"),
                aggregation=clause_aggregation,
            )
        else:
            continue
        if candidate not in found:
            found.append(candidate)
    return tuple(found) if len(found) > 1 else ()

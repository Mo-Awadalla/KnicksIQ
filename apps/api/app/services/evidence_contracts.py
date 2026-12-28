"""Backend-owned claims, evidence and read-only tool contracts."""

from __future__ import annotations

import hashlib
import json
from datetime import date
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class VerifiedClaim(Contract):
    claim_id: str
    subject_id: str | None
    metric_id: str
    metric_definition_version: str
    value: float | int | str | dict[str, Any]
    unit: str | None
    population: str
    filters: dict[str, Any]
    season: str
    season_type: str | None
    game_ids: list[int] | None
    window: dict[str, Any] | None
    sample_size: int | None
    denominator: float | int | None
    baseline_claim_ids: list[str]
    calculation_version: str
    release_id: str
    supporting_evidence_ids: list[str]
    coverage_limitations: list[str]
    eligibility: dict[str, Any]
    statement: str

    @classmethod
    def create(cls, **values: Any) -> VerifiedClaim:
        # Include every semantic field, so changed definitions and values cannot collide.
        raw = json.dumps(values, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return cls(claim_id="claim:" + hashlib.sha256(raw.encode()).hexdigest(), **values)


class Evidence(Contract):
    evidence_id: str
    release_id: str
    text: str
    game_id: int | None = None
    source_name: str | None = None
    source_url: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class Candidate(Contract):
    fact_id: str
    fact_family: str
    subject_id: str | None
    metric: str
    window: dict[str, Any]
    baseline: list[str]
    claim_ids: list[str]
    selection_reason: str
    extreme_selected: bool


class ToolResult(Contract):
    status: Literal[
        "ok",
        "ambiguous_entity",
        "no_matching_results",
        "incomplete_coverage",
        "unsupported_metric_or_scope",
        "dependency_failure",
    ]
    message: str
    claims: list[VerifiedClaim] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    candidates: list[Candidate] = Field(default_factory=list)
    choices: list[str] = Field(default_factory=list)
    scope: dict[str, Any] = Field(default_factory=dict)


class ToolCall(Contract):
    name: Literal["get_player_stats", "get_team_stats", "discover_facts", "search_archive"]
    question: str = Field(max_length=1200)
    aggregation: Literal["average", "total"] = "average"


class StatWindow(Contract):
    type: Literal[
        "first_n",
        "last_n",
        "pre_asb",
        "post_asb",
        "date_range",
        "season",
        "league_avg",
        "opponents",
        "home",
        "away",
        "wins",
        "losses",
    ]
    value: Annotated[int, Field(strict=True, ge=1, le=40)] | tuple[str, str] | None = None

    @model_validator(mode="after")
    def _window_value(self) -> StatWindow:
        if self.type in {"first_n", "last_n"}:
            if not isinstance(self.value, int):
                raise ValueError("Appearance windows require an integer count")
        elif self.type == "date_range":
            if not isinstance(self.value, tuple):
                raise ValueError("Date ranges require [start, end]")
            start, end = self.value
            if any(date.fromisoformat(day).isoformat() != day for day in self.value) or start > end:
                raise ValueError("Expected ordered ISO calendar dates")
        elif self.value is not None:
            raise ValueError("Named windows take no value")
        return self


class SampleFloor(Contract):
    games: int = Field(default=5, strict=True, ge=4, le=40)
    minutes: int = Field(default=0, strict=True, ge=0, le=2400)


class OpponentFilter(Contract):
    team_ids: tuple[Annotated[str, Field(pattern=r"^[A-Z]{3}$")], ...] = Field(
        default=(), max_length=29
    )
    archetype_label: str | None = Field(default=None, min_length=1, max_length=64)


class CohortCall(Contract):
    name: Literal["compare_stats"]
    entity_type: Literal["player", "team", "lineup"]
    entity_id: str = Field(min_length=1, max_length=64)
    target_window: StatWindow
    baseline_window: StatWindow
    opponent_filter: OpponentFilter = OpponentFilter()
    min_sample: SampleFloor = SampleFloor()
    metrics: list[
        Literal[
            "3pa_per_game",
            "3pa_per_36",
            "3pa_rate",
            "fg_pct",
            "fg3_pct",
            "ft_pct",
            "ft_rate",
            "efg_pct",
            "ts_pct",
            "steals_per_game",
            "turnovers_per_game",
            "blocks_per_game",
            "rebounds_per_game",
            "steals_per_36",
            "turnovers_per_36",
            "blocks_per_36",
            "rebounds_per_36",
            "minutes_per_game",
            "points_per_game",
            "points_per_36",
            "assists_per_game",
            "assists_per_36",
        ]
    ] = Field(min_length=1, max_length=3)

    @property
    def split(self) -> str:
        return {
            ("first_n", "last_n"): "first_last",
            ("pre_asb", "post_asb"): "all_star",
            ("away", "home"): "home_away",
            ("losses", "wins"): "wins_losses",
            ("season", "opponents"): "opponents",
        }.get((self.baseline_window.type, self.target_window.type), "custom")

    @model_validator(mode="after")
    def _bounded_comparison(self) -> CohortCall:
        if self.entity_type == "player" and not (
            self.entity_id.isascii()
            and self.entity_id.isdecimal()
            and not self.entity_id.startswith("0")
            and len(self.entity_id) <= 10
        ):
            raise ValueError("Expected a player id from the archive")
        if self.split == "custom" and (
            self.baseline_window.type not in {"pre_asb", "season", "league_avg", "date_range"}
            or self.target_window.type not in {"last_n", "pre_asb", "post_asb", "date_range"}
        ):
            raise ValueError("Unsupported window combination")
        teams = self.opponent_filter.team_ids
        if self.split == "opponents" and not teams:
            raise ValueError("Opponent comparisons require a non-empty team list")
        if len(set(teams)) != len(teams) or "NYK" in teams:
            raise ValueError("Opponent IDs must be distinct opponents of NYK")
        if len(set(self.metrics)) != len(self.metrics):
            raise ValueError("metrics must be distinct")
        return self

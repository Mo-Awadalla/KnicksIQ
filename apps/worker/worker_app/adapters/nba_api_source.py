"""Live NBA.com data source backed by `swar/nba_api`.

This module is a pure I/O adapter — it does not touch the database.
It satisfies the `NBADataSource` protocol declared in
`worker_app.adapters` and returns dicts in the same shape as
`StaticSeedDataSource` so the rest of the pipeline (jobs, parsers,
DB layer) can be source-agnostic.

# Why an explicit normalization layer?

nba_api's `playbyplayv3` returns actions in the NBA's "v3" format
(camelCase fields like `teamTricode`, `shotResult`, ISO-8601 clocks).
The rest of the worker pipeline expects the seed-shaped event dict
that `StaticSeedDataSource` produces (lowercase event_type strings,
"MM:SS" clocks, nba_player_id ints, etc.).

We translate v3 → seed shape here so `packages/basketball-core`'s
`play_by_play.parse_events()` doesn't have to learn a new format.

The job resolves player IDs against the database; team IDs are
already trigraphs in the normalized events.
"""

from __future__ import annotations

import json
import logging
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

import requests
from nba_api.stats.endpoints import (
    boxscoresummaryv3,
    boxscoretraditionalv3,
    commonteamroster,
    leaguegamefinder,
    playbyplayv3,
)

from worker_app.adapters.nba_normalization import (
    normalize_season_type,
    parse_nba_game_date,
    parse_pbp_v3_action,
)
from worker_app.core.config import NbaApiSettings

log = logging.getLogger(__name__)

T = TypeVar("T")


class NbaApiDataSource:
    """Live data source backed by stats.nba.com via swar/nba_api.

    Satisfies the `NBADataSource` protocol structurally (does not
    inherit from it to avoid a circular import).

    Constructor does not perform any network I/O — it only loads the
    trigraph-to-team-ID mapping from `seed/teams.json`.
    """

    def __init__(self, settings: NbaApiSettings, seed_dir: Path) -> None:
        self._settings = settings
        self._trigraph_to_nba_id = self._load_team_ids(seed_dir)
        self._knicks_nba_team_id = self._trigraph_to_nba_id.get("NYK")
        if self._knicks_nba_team_id is None:
            raise ValueError(
                f"Knicks ('NYK') not found in {seed_dir / 'teams.json'}; "
                "the live data source requires all 30 NBA teams to be seeded."
            )
        # Sliding-window timestamps (monotonic seconds) for rate limiting.
        self._call_timestamps: deque[float] = deque()

    @staticmethod
    def _load_team_ids(seed_dir: Path) -> dict[str, int]:
        with (seed_dir / "teams.json").open() as f:
            teams = json.load(f)
        trigraph_to_id: dict[str, int] = {}
        for row in teams:
            nba_id = row.get("nba_team_id")
            tri = row.get("id")
            if nba_id is not None and tri:
                trigraph_to_id[tri] = int(nba_id)
        return trigraph_to_id

    # -- NBADataSource protocol -------------------------------------------------

    def list_seasons(self) -> list[str]:
        return [s.strip() for s in self._settings.seasons.split(",") if s.strip()]

    def list_games(self, season: str, *, include_playoffs: bool = False) -> list[dict[str, Any]]:
        """Return seed-shaped game dicts for Knicks games in `season`.

        Each entry: `nba_game_id`, `season`, `game_date`, `home_team_id`
        (trigraph), `away_team_id` (trigraph), `home_score`, `away_score`,
        `status`.

        Combines the per-team double rows that `LeagueGameFinder`
        returns (one row for the home team, one for the away team) by
        assigning each row's PTS to the slot it represents (home or
        away) and merging per GAME_ID.
        """
        season_types = ["Regular Season"]
        if include_playoffs:
            season_types.extend(["PlayIn", "Playoffs"])

        frames = []
        for season_type in season_types:
            df = self._call_with_retry(
                lambda season_type=season_type: leaguegamefinder.LeagueGameFinder(
                    player_or_team_abbreviation="T",
                    team_id_nullable=str(self._knicks_nba_team_id or ""),
                    season_nullable=season,
                    season_type_nullable=season_type,
                    proxy=self._settings.proxy_url,
                    headers=self._build_headers(),
                    timeout=self._settings.timeout_seconds,
                ).league_game_finder_results.get_data_frame()
            )
            if not df.empty:
                df = df.copy()
                df["KNICKSIQ_SEASON_TYPE"] = season_type
                frames.append(df)

        if not frames:
            return []

        import pandas as pd

        df = pd.concat(frames, ignore_index=True)

        # Each game appears twice (one row per team). Parse the
        # matchup to determine the home/away slot, then assign this
        # row's PTS to the matching score. Merge at the end.
        partials: dict[str, dict[str, Any]] = {}
        for _, row in df.iterrows():
            game_id = str(row.get("GAME_ID") or "").strip()
            if not game_id:
                continue
            matchup = str(row.get("MATCHUP") or "")
            team_abbrev = str(row.get("TEAM_ABBREVIATION") or "").strip()
            pts = int(row.get("PTS") or 0)
            try:
                plus_minus = int(row.get("PLUS_MINUS") or 0)
            except (TypeError, ValueError):
                plus_minus = 0
            if " vs. " in matchup:
                home_abbrev, away_abbrev = [s.strip() for s in matchup.split(" vs. ")]
            elif " @ " in matchup:
                away_abbrev, home_abbrev = [s.strip() for s in matchup.split(" @ ")]
            else:
                continue  # unknown matchup format; skip
            row_slot = "home" if team_abbrev == home_abbrev else "away"

            game_date_str = str(row.get("GAME_DATE") or "").strip()
            try:
                game_date = parse_nba_game_date(game_date_str)
            except ValueError:
                log.warning("Could not parse game_date %r for %s; skipping", game_date_str, game_id)
                continue

            entry = partials.setdefault(
                game_id,
                {
                    "nba_game_id": game_id,
                    "season": season,
                    "game_date": game_date,
                    "home_team_id": home_abbrev,
                    "away_team_id": away_abbrev,
                    "home_score": 0,
                    "away_score": 0,
                    "status": "final",
                    "season_type": normalize_season_type(
                        str(row.get("KNICKSIQ_SEASON_TYPE") or "")
                    ),
                },
            )
            entry[f"{row_slot}_score"] = pts  # type: ignore[literal-required]
            if plus_minus != 0:
                opponent_slot = "away" if row_slot == "home" else "home"
                entry[f"{opponent_slot}_score"] = pts - plus_minus  # type: ignore[literal-required]

        return list(partials.values())

    def get_game(self, nba_game_id: str) -> dict[str, Any] | None:
        """Return normalized play-by-play for one game."""
        try:
            pbp_ds = self._call_with_retry(
                lambda: (
                    playbyplayv3.PlayByPlayV3(
                        game_id=nba_game_id,
                        end_period="14",
                        start_period="1",
                        proxy=self._settings.proxy_url,
                        headers=self._build_headers(),
                        timeout=self._settings.timeout_seconds,
                    ).play_by_play
                )
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("playbyplayv3 fetch failed for %s: %s", nba_game_id, exc)
            return None

        # nba_api flattens the v3 JSON into a tabular (headers, rows) form.
        # Reconstruct each row as a dict keyed by the column name.
        headers: list[str] = list(pbp_ds.data.get("headers") or [])
        rows: list[list[Any]] = list(pbp_ds.data.get("data") or [])
        events: list[dict[str, Any]] = []
        for row in rows:
            action = dict(zip(headers, row, strict=True))
            parsed = parse_pbp_v3_action(action, self._trigraph_to_nba_id)
            if parsed is not None:
                events.append(parsed)

        return {
            "nba_game_id": nba_game_id,
            "events": events,
        }

    def get_game_box_score(self, nba_game_id: str) -> dict[str, Any]:
        """Fetch box-score and period data without re-downloading play-by-play."""
        traditional = self._call_with_retry(
            lambda: boxscoretraditionalv3.BoxScoreTraditionalV3(
                game_id=nba_game_id,
                proxy=self._settings.proxy_url,
                headers=self._build_headers(),
                timeout=self._settings.timeout_seconds,
            )
        )
        summary = self._call_with_retry(
            lambda: boxscoresummaryv3.BoxScoreSummaryV3(
                game_id=nba_game_id,
                proxy=self._settings.proxy_url,
                headers=self._build_headers(),
                timeout=self._settings.timeout_seconds,
            )
        )
        if traditional.player_stats is None or traditional.team_stats is None:
            raise ValueError(f"Traditional box score missing for {nba_game_id}")
        if summary.line_score is None:
            raise ValueError(f"Line score missing for {nba_game_id}")
        player_stats = traditional.player_stats.get_data_frame().to_dict(orient="records")
        team_stats = traditional.team_stats.get_data_frame().to_dict(orient="records")
        line_scores = summary.line_score.get_data_frame().to_dict(orient="records")

        return {
            "player_stats": player_stats,
            "team_stats": team_stats,
            "line_scores": line_scores,
        }

    def list_team_roster(self, team_trigraph: str, season: str) -> list[dict[str, Any]]:
        """Return a season roster for one team from `commonteamroster`."""
        team_id = self._trigraph_to_nba_id.get(team_trigraph)
        if team_id is None:
            raise ValueError(f"Unknown NBA team trigraph: {team_trigraph}")
        df = self._call_with_retry(
            lambda: commonteamroster.CommonTeamRoster(
                team_id=team_id,
                season=season,
                proxy=self._settings.proxy_url,
                headers=self._build_headers(),
                timeout=self._settings.timeout_seconds,
            ).common_team_roster.get_data_frame()
        )
        if df.empty:
            return []
        return df.to_dict(orient="records")

    # -- Internals -------------------------------------------------------------

    def _build_headers(self) -> dict[str, str] | None:
        """Return extra headers (e.g. User-Agent) for the nba_api call, or None."""
        user_agent = self._settings.user_agent or (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/126.0.0.0 Safari/537.36"
        )
        return {
            "Accept": "application/json, text/plain, */*",
            "Accept-Encoding": "gzip, deflate, br",
            "Accept-Language": "en-US,en;q=0.9",
            "Connection": "keep-alive",
            "Host": "stats.nba.com",
            "Origin": "https://www.nba.com",
            "Referer": "https://www.nba.com/",
            "User-Agent": user_agent,
            "x-nba-stats-origin": "stats",
            "x-nba-stats-token": "true",
        }

    def _call_with_retry(self, fn: Callable[[], T]) -> T:
        """Call `fn` with rate limiting and transient-error retry.

        Transient errors (5xx, 429, network errors) are retried with
        exponential backoff. Other exceptions are also retried because
        nba_api doesn't call `raise_for_status()` — a non-2xx response
        typically surfaces as a `ValueError` on JSON parsing, which we
        can't distinguish from a transient network glitch without
        peeking at the response object. The cost of over-retrying a
        bug is bounded by `retry_attempts` (default 3).
        """
        attempts = max(1, self._settings.retry_attempts)
        backoff = max(0.0, self._settings.retry_backoff_seconds)
        attempt = 1
        while True:
            self._wait_for_rate_budget()
            self._call_timestamps.append(time.monotonic())
            try:
                return fn()
            except requests.exceptions.HTTPError as exc:
                status = exc.response.status_code if exc.response is not None else None
                if status not in (429, 500, 502, 503, 504) or attempt >= attempts:
                    raise
            except Exception:  # noqa: BLE001
                # Network errors and non-JSON error responses from nba_api are transient.
                if attempt >= attempts:
                    raise
            self._sleep_backoff(backoff, attempt)
            attempt += 1

    def _wait_for_rate_budget(self) -> None:
        """Sleep just enough to keep under the configured per-minute budget."""
        rate = self._settings.rate_remaining_per_minutes
        if rate <= 0:
            return
        now = time.monotonic()
        # Drop entries older than 60s.
        while self._call_timestamps and (now - self._call_timestamps[0]) > 60.0:
            self._call_timestamps.popleft()
        if len(self._call_timestamps) >= rate:
            sleep_for = 60.0 - (now - self._call_timestamps[0]) + 0.05
            if sleep_for > 0:
                log.debug("Rate limit reached; sleeping %.2fs", sleep_for)
                time.sleep(sleep_for)

    @staticmethod
    def _sleep_backoff(base: float, attempt: int) -> None:
        delay = base * (2 ** (attempt - 1))
        log.debug("Retry attempt %d failed; sleeping %.2fs", attempt, delay)
        time.sleep(delay)

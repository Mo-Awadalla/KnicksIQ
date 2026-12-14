"""Exercise the Radar source-to-archive transaction against PostgreSQL."""

import json
import os
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import urlsplit

import asyncpg
import pytest

from tools.radar import events as radar_events

pytestmark = pytest.mark.asyncio
SEASON = "2026-27"
NBA_ID = "0022600272"


@pytest.mark.parametrize("cache_error", ("swapped_scores", "fractional_score"))
async def test_verified_play_feed_stages_exact_facts_and_leaves_other_games_alone(
    tmp_path, monkeypatch, cache_error
):
    from tools.radar.chat_events import stage_events

    url = os.getenv("RADAR_EVENT_TEST_DATABASE_URL")
    if url is None:
        pytest.skip("RADAR_EVENT_TEST_DATABASE_URL must point to a restored disposable archive")
    parsed = urlsplit(url)
    assert parsed.hostname == "127.0.0.1" and parsed.path.startswith("/knicksiq_rehaul_")
    assert not parsed.query and parsed.scheme == "postgresql"
    db = await asyncpg.connect(url)
    tx = db.transaction()
    await tx.start()
    try:
        release = await db.fetchval(
            """INSERT INTO dataset_releases
               (version, season, source, manifest_sha256, manifest_json, validation_json,
                validation_passed, status)
               VALUES ('event-stage-test', $1, 'test', 'event-stage-test', '{}', '{}', false,
                       'staged') RETURNING id""",
            SEASON,
        )
        player = await db.fetchval(
            "INSERT INTO players (nba_player_id, full_name) "
            "VALUES (99900001, 'Test Shooter') RETURNING id"
        )
        other = await db.fetchval(
            "INSERT INTO players (nba_player_id, full_name) "
            "VALUES (99900002, 'Test Blocker') RETURNING id"
        )
        game_ids = {}
        for suffix in (272, 273, 274, 275):
            nba = f"0022600{suffix:03}"
            game_ids[nba] = await db.fetchval(
                """INSERT INTO games
                   (release_id,nba_game_id,season,game_date,home_team_id,away_team_id,
                    home_score,away_score,status,season_type,data_status)
                   VALUES ($1,$2,$3,$4,'MIN','NYK',6,9,'final','regular','summary_only')
                   RETURNING id""",
                release,
                nba,
                SEASON,
                date(2026, 11, 19),
            )
        game = game_ids[NBA_ID]
        await db.executemany(
            """INSERT INTO player_game_stats
               (release_id,game_id,player_id,team_id,starter,minutes,points,
                field_goals_made,field_goals_attempted,three_pointers_made,
                three_pointers_attempted,free_throws_made,free_throws_attempted,
                offensive_rebounds,defensive_rebounds,rebounds,assists,steals,blocks,
                turnovers,personal_fouls,plus_minus)
               VALUES ($1,$2,$3,$4,false,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0)""",
            [(release, game, player, "NYK"), (release, game, other, "MIN")],
        )
        events = []
        for period in range(1, 6):
            home = min(period, 3) * 2
            away_before = min(period - 1, 3) * 2
            if period <= 3:
                events += [
                    [
                        period,
                        "9:30",
                        "MIN",
                        "Jump Shot",
                        "Test Blocker makes jump shot",
                        home,
                        away_before,
                    ],
                    [period, "8:00", "NYK", "Layup Shot", "Test Shooter makes layup", home, home],
                ]
            if period == 2:
                events += [
                    [
                        period,
                        "7:00",
                        "NYK",
                        "Jump Shot",
                        "Test Blocker blocks Test Shooter's 18-foot jump shot",
                        home,
                        home,
                    ],
                    [period, "6:20", None, "Delay of Game", "delay of game violation", home, home],
                ]
            if period == 5:
                events.append(
                    [
                        period,
                        "3:08",
                        "NYK",
                        "Jump Shot",
                        "Test Shooter makes 26-foot three point jumper",
                        6,
                        9,
                    ]
                )
            events.append(
                [
                    period,
                    "0.0",
                    None,
                    "End Period",
                    "End of quarter",
                    home,
                    9 if period == 5 else home,
                ]
            )
        events.append([5, "0.0", None, "End Game", "End of Game", 6, 9])
        cache: list[dict] = [
            dict(
                zip(
                    (
                        "actionNumber",
                        "period",
                        "clock",
                        "teamTricode",
                        "actionType",
                        "description",
                        "scoreHome",
                        "scoreAway",
                    ),
                    (i, *event),
                    strict=True,
                )
            )
            for i, event in enumerate(events, start=1)
        ]
        # ESPN's later edit has a lower source sequence and an ID from a different namespace.
        cache[-3]["actionNumber"] = 0
        source_teams = dict(home="MIN", away="NYK")
        if cache_error == "swapped_scores":
            cached_plays = [
                dict(p, scoreHome=p["scoreAway"], scoreAway=p["scoreHome"]) for p in cache
            ]
        else:
            cached_plays = [*cache[:-1], dict(cache[-1], scoreAway=9.5)]
        (tmp_path / f"espn-{NBA_ID}.json").write_text(
            json.dumps(
                dict(
                    date="2026-11-19",
                    scores={"NYK": 9, "MIN": 6},
                    events=cached_plays,
                    espn_id="401910021",
                    teams=source_teams,
                )
            )
        )
        fetched_plays = [
            dict(
                sequenceNumber=p["actionNumber"],
                period={"number": p["period"]},
                clock={"displayValue": p["clock"]},
                text=p["description"],
                type={"text": p["actionType"]},
                homeScore=p["scoreHome"],
                awayScore=p["scoreAway"],
                team={"id": {"MIN": "16", "NYK": "18"}.get(p["teamTricode"])},
                participants=[{"athlete": {"id": "99900002"}}] if p is cache[-3] else [],
            )
            for p in cache
        ]
        scoreboard = {
            "events": [
                {
                    "id": "401910021",
                    "status": {"type": {"completed": True}},
                    "competitions": [
                        {
                            "competitors": [
                                dict(
                                    id="16",
                                    team={"abbreviation": "MIN"},
                                    score="6",
                                    homeAway="home",
                                ),
                                dict(
                                    id="18", team={"abbreviation": "NY"}, score="9", homeAway="away"
                                ),
                            ]
                        }
                    ],
                }
            ]
        }

        requested = []

        class Feed(BaseHTTPRequestHandler):
            def do_GET(self):
                requested.append(self.path)
                data = (
                    scoreboard if self.path.startswith("/scoreboard?") else {"plays": fetched_plays}
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(data).encode())

        source_rows = [
            dict(
                game_id=NBA_ID,
                entity_type="team",
                team_id=team,
                opponent_team_id=opp,
                game_date="2026-11-19",
                points=points,
            )
            for team, opp, points in (("NYK", "MIN", 9), ("MIN", "NYK", 6))
        ]
        with ThreadingHTTPServer(("127.0.0.1", 0), Feed) as server:
            monkeypatch.setattr(radar_events, "_ESPN", f"http://127.0.0.1:{server.server_port}")
            server_thread = Thread(target=server.serve_forever)
            server_thread.start()
            try:
                plays = radar_events.knicks_events(tmp_path, SEASON, source_rows, live=True)
            finally:
                server.shutdown()
                server_thread.join()
        assert requested == ["/scoreboard?dates=20261119", "/summary?event=401910021"]
        assert plays == radar_events.knicks_events(tmp_path, SEASON, source_rows)
        wrong_score = [
            (row[0], "0022600273", *row[2:-1], row[-1] - 1 if row[3] == 5 else row[-1])
            for row in plays
        ]
        missing_period = [(row[0], "0022600274", *row[2:]) for row in plays if row[3] != 4]
        await stage_events(
            db,
            release,
            game_ids,
            {99900001: player, 99900002: other},
            plays + wrong_score + missing_period,
        )

        staged = await db.fetch(
            """SELECT period, clock, event_type, player_id, shot_type, shot_result,
                      shot_distance_ft, home_score, away_score, score_margin
               FROM game_events WHERE game_id=$1 AND (shot_distance_ft IS NOT NULL OR period=5)
               ORDER BY sequence""",
            game,
        )
        assert [tuple(row) for row in staged] == [
            (2, "7:00", "missed_shot", player, "unknown", "missed", 18, 4, 4, 0),
            (5, "3:08", "made_shot", player, "3pt", "made", 26, 6, 9, -3),
            (5, "0:00", "period_end", None, None, None, None, 6, 9, -3),
        ]
        assert await db.fetchval("SELECT count(*) FROM game_events WHERE game_id=$1", game) == 13
        assert [
            tuple(row)
            for row in await db.fetch(
                "SELECT team_id,period,points FROM period_scores WHERE release_id=$1 ORDER BY 1,2",
                release,
            )
        ] == [
            ("MIN", 1, 2),
            ("MIN", 2, 2),
            ("MIN", 3, 2),
            ("MIN", 4, 0),
            ("MIN", 5, 0),
            ("NYK", 1, 2),
            ("NYK", 2, 2),
            ("NYK", 3, 2),
            ("NYK", 4, 0),
            ("NYK", 5, 3),
        ]
        assert [
            tuple(row)
            for row in await db.fetch(
                "SELECT nba_game_id,data_status FROM games WHERE release_id=$1 ORDER BY 1", release
            )
        ] == [
            (NBA_ID, "events_ready"),
            ("0022600273", "summary_only"),
            ("0022600274", "summary_only"),
            ("0022600275", "summary_only"),
        ]
        assert not await db.fetchval(
            "SELECT EXISTS (SELECT FROM game_events WHERE game_id=ANY($1::int[]))",
            [gid for nba, gid in game_ids.items() if nba != NBA_ID],
        )
    finally:
        await tx.rollback()
        await db.close()

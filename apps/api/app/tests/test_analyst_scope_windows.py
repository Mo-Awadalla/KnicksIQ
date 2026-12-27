"""Window, filter and game-reference workflows through the private factual boundary."""

from app.tests.support.analytics_workflows import (
    ask,
    claims,
    comparison_archive,
    query_in_release,
    scope_archive,
)


async def test_final_regular_window_excludes_playoffs(db_session):
    version, ids = await comparison_archive(db_session)
    body = await ask("What was their record over the final 2 regular-season games?", version)
    result = claims(body)
    assert (result["wins"]["value"], result["losses"]["value"]) == (1, 1)
    assert result["wins"]["game_ids"] == sorted(ids[d] for d in ("2026-02-10", "2026-02-20"))
    assert ids["2026-06-10"] not in result["wins"]["game_ids"]
    assert result["wins"]["release_id"] == version


async def test_after_all_star_record_uses_post_break_population(db_session):
    version, ids = await comparison_archive(db_session)
    body = await ask("What was their record after the All-Star break?", version)
    result = claims(body)
    assert set(result) == {"wins", "losses"}
    assert (result["wins"]["value"], result["losses"]["value"]) == (0, 1)
    expected = [ids["2026-02-20"]]
    assert result["wins"]["game_ids"] == expected
    assert result["losses"]["game_ids"] == expected
    assert result["wins"]["release_id"] == result["losses"]["release_id"] == version


async def test_road_wins_inside_month_keep_both_filters(db_session):
    version, ids = await scope_archive(db_session)
    body = await ask("How many road games did they win in January?", version)
    claim = claims(body)["wins"]
    assert claim["value"] == 1
    assert claim["game_ids"] == [ids["2026-01-03"]]
    assert claim["release_id"] == version


async def test_last_window_average_margin_uses_requested_games(db_session):
    version, ids = await comparison_archive(db_session)
    body = await ask("What was their average margin over the last 2 games?", version)
    claim = claims(body)["margin_per_game"]
    assert claim["value"] == -0.5
    assert claim["denominator"] == 2
    assert claim["game_ids"] == sorted(ids[d] for d in ("2026-02-10", "2026-02-20"))
    assert claim["release_id"] == version


async def test_game_reference_requires_anchor_and_inherits_a_verified_game(db_session):
    version, ids = await scope_archive(db_session)
    unanchored = await ask("How did JB play in that game?", version)
    assert unanchored.status == "ambiguous_entity" and not claims(unanchored)
    _, state = await query_in_release("What happened on 2026-01-11?", version)
    body, _ = await query_in_release("How did JB play in that game?", version, state)
    result = claims(body)
    assert (
        result["points:game"]["value"],
        result["rebounds:game"]["value"],
        result["assists:game"]["value"],
    ) == (15, 4, 10)
    assert all(claim["game_ids"] == [ids["2026-01-11"]] for claim in result.values())
    assert all(claim["release_id"] == version for claim in result.values())

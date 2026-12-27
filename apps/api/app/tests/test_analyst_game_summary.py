"""One-game player answers and follow-ups through the private factual boundary."""

import pytest
from app.tests.support.analytics_workflows import (
    ask,
    claims,
    player_archive,
    query_in_release,
    scope_archive,
)
from app.tests.support.factual_queries import text


async def test_game_summary_uses_the_selected_box_score_and_scoreline(db_session):
    version, ids = await player_archive(db_session)
    body = await ask("What did Towns do in the biggest win?", version)
    result = claims(body)
    assert set(result) == {"points:game", "rebounds:game", "assists:game", "game_score"}
    assert (
        result["points:game"]["value"],
        result["rebounds:game"]["value"],
        result["assists:game"]["value"],
    ) == (18, 10, 3)
    assert result["game_score"]["value"]["home_score"] == 113
    assert result["game_score"]["value"]["away_score"] == 100
    for claim in result.values():
        assert claim["game_ids"] == [ids["2026-01-03"]]
        assert claim["release_id"] == version
    assert "18 points" in text(body) and "10 rebounds" in text(body)
    assert "per appearance" not in text(body).lower()


async def test_requested_measure_does_not_add_unrequested_statline(db_session):
    version, _ = await player_archive(db_session)
    body = await ask("How many points did Towns score in the biggest win?", version)
    assert set(claims(body)) == {"points:total"}
    assert claims(body)["points:total"]["value"] == 18


async def test_requested_average_stays_an_average(db_session):
    version, _ = await player_archive(db_session)
    body = await ask("What was Towns' scoring average in the biggest win?", version)
    assert set(claims(body)) == {"points:average"}
    assert claims(body)["points:average"]["value"] == 18


async def test_key_sequence_without_event_measure_clarifies(db_session):
    version, _ = await scope_archive(db_session)
    body = await ask("What was the key sequence in the Boston loss on 2026-01-11?", version)
    assert body.status == "ambiguous_entity"
    assert not claims(body)


@pytest.mark.parametrize(
    "question", ["What was Towns' stat line?", "What did Towns do in that game?"]
)
async def test_unanchored_game_summary_clarifies(db_session, question):
    version, _ = await player_archive(db_session)
    body = await ask(question, version)
    assert body.status == "ambiguous_entity"
    assert not claims(body)


async def test_game_summary_does_not_invent_a_quality_judgment(db_session):
    version, _ = await player_archive(db_session)
    body = await ask("Did Towns play well in the biggest win?", version)
    assert claims(body)["points:game"]["value"] == 18
    assert not any(
        word in text(body).lower() for word in ("well", "great", "badly", "poorly", "excellent")
    )


async def test_new_game_and_season_followups_do_not_reuse_old_anchor(db_session):
    version, ids = await player_archive(db_session)
    first, state = await query_in_release("What did Towns do in the biggest win?", version)
    assert state["release"] == version
    assert claims(first)["points:game"]["value"] == 18
    second, state = await query_in_release("What did Towns do on 2026-01-01?", version, state)
    assert claims(second)["points:game"]["value"] == 16
    assert all(claim["game_ids"] == [ids["2026-01-01"]] for claim in claims(second).values())
    third, state = await query_in_release(
        "What was his average points over the whole season?", version, state
    )
    season = claims(third)["points:average"]
    assert season["value"] == 17
    assert season["sample_size"] == 3
    assert season["game_ids"] == sorted(ids.values())
    assert season["release_id"] == version

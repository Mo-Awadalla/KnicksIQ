"""Observe the production turn log alongside streamed and replayed replies."""

import json

from app.tests.support.chat_client import (
    client_for,
    message,
    plan,
    plan_call,
    public_only,
    settled,
    text_call,
    token,
    turn,
)
from app.tests.support.conversation_runtime import ConversationRuntime


async def test_turn_log_distinguishes_published_facts_from_interrupted_generation(tmp_path, capfd):
    runtime = ConversationRuntime(tmp_path, overrides={"LOG_JSON": "true"})
    headers = token()
    question = "How many points did Jalen Brunson score against Boston on January 1, 2026?"
    direct = message(question)
    try:
        await runtime.start()
        await plan(
            runtime,
            [
                plan_call(
                    {
                        "want": "Brunson points against Boston",
                        "queries": [
                            {
                                "id": "a",
                                "rows": "player_games",
                                "where": [
                                    "player=='Brunson'",
                                    "opponent=='BOS'",
                                    "date=='2026-01-01'",
                                ],
                                "select": {"points": "sum(points)"},
                            }
                        ],
                    }
                ),
                text_call("Brunson had {a.points} on Boston."),
                {"status": 503},
            ],
        )
        async with client_for(runtime) as client:
            events = await turn(client, headers, direct)
            public_only(events)
            snapshot = settled(events)
            reply = snapshot["exchanges"][-1]["reply"]
            assert (reply["status"], reply["text"]) == ("complete", "Brunson had 20 on Boston.")
            assert settled(await turn(client, headers, direct)) == snapshot
            follow_up = message("What exactly is a fast break?", snapshot["revision"])
            interrupted = await turn(client, headers, follow_up)
            assert not any(name == "delta" for name, _ in interrupted)
            assert settled(interrupted)["exchanges"][-1]["reply"]["status"] == "interrupted"
    finally:
        await runtime.stop()

    output = capfd.readouterr().out
    for private in ("brunson", "fast break", headers["X-Chat-Token"].lower(), "fixture-key"):
        assert private not in output.lower()
    first, second = (
        event
        for line in output.splitlines()
        if line.startswith("{") and (event := json.loads(line)).get("event") == "conversation.turn"
    )
    for event, command in ((first, direct), (second, follow_up)):
        assert event["command_id"] == command["request_id"]
        encoded = json.dumps(event).lower()
        for sensitive in ("brunson", "boston", "fast break", "127.0.0.1", headers["X-Chat-Token"]):
            assert sensitive.lower() not in encoded
    assert first["route"] == "found" and first["outcome"] == "complete"
    assert first["calls"] == 2 and first["evidence_available"] is True
    assert first["evidence_count"] == 1
    assert 0 <= first["first_content_ms"] <= first["finalization_ms"]
    assert second["route"] == "none" and second["outcome"] == "interrupted"
    assert second["calls"] == 2 and second["evidence_available"] is False
    assert second["evidence_count"] == 0
    assert second["first_content_ms"] is None and second["finalization_ms"] >= 0

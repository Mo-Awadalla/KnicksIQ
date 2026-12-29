"""Observe the production turn log alongside streamed and replayed replies."""

import json

import httpx
from app.tests.support.chat_client import message, plan, public_only, settled, token, turn
from app.tests.support.conversation_runtime import ConversationRuntime


async def test_turn_log_distinguishes_published_facts_from_interrupted_generation(tmp_path, capfd):
    runtime = ConversationRuntime(tmp_path, overrides={"LOG_JSON": "true"})
    headers = token()
    question = "How many points did Jalen Brunson score against Boston on January 1, 2026?"
    direct = message(question)
    try:
        await runtime.start()
        await plan(runtime, [{"status": 503}])
        async with httpx.AsyncClient(
            base_url=runtime.base_url, headers={"X-Forwarded-Proto": "https"}, timeout=20
        ) as client:
            events = await turn(client, headers, direct)
            public_only(events)
            snapshot = settled(events)
            reply = snapshot["exchanges"][-1]["reply"]
            assert reply["status"] == "complete" and reply["text"]
            assert settled(await turn(client, headers, direct)) == snapshot
            follow_up = message("What exactly is a fast break?", snapshot["revision"])
            interrupted = await turn(client, headers, follow_up)
            assert not any(name == "delta" for name, _ in interrupted)
            assert settled(interrupted)["exchanges"][-1]["reply"]["status"] == "interrupted"
    finally:
        await runtime.stop()

    first, second = (
        event
        for line in capfd.readouterr().out.splitlines()
        if line.startswith("{") and (event := json.loads(line)).get("event") == "conversation.turn"
    )
    for event, command in ((first, direct), (second, follow_up)):
        assert event["command_id"] == command["request_id"]
        encoded = json.dumps(event).lower()
        for sensitive in ("brunson", "boston", "fast break", "127.0.0.1", headers["X-Chat-Token"]):
            assert sensitive.lower() not in encoded
    assert first["route"] == "direct" and first["outcome"] == "complete"
    assert first["calls"] == 0 and first["evidence_available"] is True
    assert first["evidence_count"] > 0
    assert 0 <= first["first_content_ms"] <= first["finalization_ms"]
    assert second["route"] == "discussion" and second["outcome"] == "interrupted"
    assert second["calls"] == 1 and second["evidence_available"] is False
    assert second["evidence_count"] == 0
    assert second["first_content_ms"] is None and second["finalization_ms"] >= 0

"""Evaluation transport boundary for the public chat event stream."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from typing import Any

EVENTS = {"accepted", "checking", "delta", "settled", "recovery", "evaluation_proof"}


def frame(raw: str) -> tuple[str, dict[str, Any]] | None:
    name, data = "", []
    for line in raw.splitlines():
        if not line or line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        value = value.removeprefix(" ")
        if field == "event" and not name:
            name = value
        elif field == "data":
            data.append(value)
        else:
            raise ValueError("invalid chat frame field")
    if not data:
        return None
    payload = json.loads("\n".join(data))
    if name not in EVENTS or not isinstance(payload, dict):
        raise ValueError("invalid chat event")
    return name, payload


def _id(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return str(uuid.UUID(value)) == value.lower()
    except ValueError:
        return False


def _revision(value: Any) -> bool:
    return type(value) is int and value >= 0


def _text(value: Any, limit: int = 32_000) -> bool:
    return isinstance(value, str) and len(value) <= limit


def validate_snapshot(snapshot: Any) -> None:
    if (
        not isinstance(snapshot, dict)
        or set(snapshot) != {"revision", "exchanges"}
        or not _revision(snapshot["revision"])
        or not isinstance(snapshot["exchanges"], list)
        or len(snapshot["exchanges"]) > 40
    ):
        raise ValueError("invalid chat snapshot")
    exchange_ids, reply_ids = set(), set()
    for exchange in snapshot["exchanges"]:
        if (
            not isinstance(exchange, dict)
            or set(exchange) != {"id", "message", "reply"}
            or not _id(exchange["id"])
            or exchange["id"] in exchange_ids
            or not _text(exchange["message"], 1200)
        ):
            raise ValueError("invalid chat exchange")
        exchange_ids.add(exchange["id"])
        reply = exchange["reply"]
        if (
            not isinstance(reply, dict)
            or not _id(reply.get("id"))
            or reply["id"] in reply_ids
            or not _text(reply.get("text"))
            or reply.get("status") not in ("writing", "complete", "stopped", "interrupted")
        ):
            raise ValueError("invalid chat reply")
        reply_ids.add(reply["id"])
        keys = {"id", "text", "status"}
        if reply["status"] == "interrupted":
            keys.add("reason")
            if reply.get("reason") not in (
                "disconnected",
                "expired",
                "unavailable",
                "budget",
                "deadline",
                "incomplete",
            ):
                raise ValueError("invalid interruption reason")
        if set(reply) != keys:
            raise ValueError("invalid chat reply fields")


def response_from_events(
    events: list[tuple[str, dict[str, Any]]],
    command: dict[str, Any] | None = None,
) -> dict[str, Any]:
    fields = {
        "accepted": {"request_id", "exchange_id", "revision"},
        "checking": {"request_id"},
        "delta": {"request_id", "text"},
        "settled": {"request_id", "snapshot"},
        "recovery": {"request_id", "code", "retryable"},
    }
    terminal, terminal_name, proof_seen = None, "", False
    request_id = command["request_id"] if command else None
    expected_revision = command["expected_revision"] if command else None
    deltas = []
    accepted = None
    for name, data in events:
        if name == "evaluation_proof":
            if terminal is None or proof_seen:
                raise ValueError("chat proof must follow one terminal event")
            proof_seen = True
            continue
        if terminal is not None or name not in fields or set(data) != fields[name]:
            raise ValueError("invalid chat event sequence or fields")
        if not _id(data.get("request_id")):
            raise ValueError("invalid chat request identity")
        if request_id is None:
            request_id = data["request_id"]
        if data["request_id"] != request_id:
            raise ValueError("foreign chat request identity")
        if name == "accepted":
            if (
                accepted is not None
                or not _id(data["exchange_id"])
                or not _revision(data["revision"])
                or (expected_revision is not None and data["revision"] != expected_revision + 1)
            ):
                raise ValueError("invalid chat acceptance")
            accepted = data
        if name in {"delta", "checking"} and accepted is None:
            raise ValueError("chat content before acceptance")
        if name == "delta":
            if not _text(data["text"]):
                raise ValueError("invalid chat delta")
            deltas.append(data["text"])
        if name in {"settled", "recovery"}:
            terminal, terminal_name = data, name
    if terminal is None:
        raise ValueError("chat stream did not terminate exactly once")
    if terminal_name == "recovery":
        if (
            terminal["code"] not in ("outcome_unknown", "fenced")
            or terminal["retryable"] is not False
        ):
            raise ValueError("invalid chat recovery")
        return {"request_id": request_id, "recovery": terminal, "delta_count": len(deltas)}
    snapshot = terminal["snapshot"]
    validate_snapshot(snapshot)
    terminal_revision = (
        accepted["revision"] + 1
        if accepted is not None
        else expected_revision + 2
        if expected_revision is not None
        else None
    )
    if terminal_revision is not None and snapshot["revision"] != terminal_revision:
        raise ValueError("chat terminal revision does not match the command")
    matches = [item for item in snapshot["exchanges"] if item["reply"]["id"] == request_id]
    if len(matches) != 1:
        raise ValueError("chat terminal must identify exactly one reply")
    exchange = matches[0]
    if accepted and accepted["exchange_id"] != exchange["id"]:
        raise ValueError("chat acceptance identifies another exchange")
    if command and (
        exchange["id"] != command.get("exchange_id", request_id)
        or (command["kind"] == "message" and exchange["message"] != command["message"].strip())
    ):
        raise ValueError("chat reply belongs to a different command")
    reply = matches[0]["reply"]
    if reply["status"] == "writing" or (
        reply["status"] == "complete" and not reply["text"].strip()
    ):
        raise ValueError("chat terminal does not contain a finished reply")
    if deltas and "".join(deltas) != reply["text"]:
        raise ValueError("chat terminal content differs from streamed reply")
    return {
        "request_id": request_id,
        "text": reply["text"],
        "status": reply["status"],
        "reason": reply.get("reason"),
        "revision": snapshot["revision"],
        "snapshot": snapshot,
        "delta_count": len(deltas),
    }


async def stream_turn(
    client: Any,
    command: dict[str, Any],
    token: str,
    *,
    on_event: Callable[[str, dict[str, Any]], None] | None = None,
) -> tuple[dict[str, Any], list[tuple[str, dict[str, Any]]]]:
    events = []
    async with client.stream(
        "POST", "/chat/turns", json=command, headers={"X-Chat-Token": token}
    ) as response:
        response.raise_for_status()
        media_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if media_type != "text/event-stream":
            raise ValueError("chat response is not an event stream")
        lines = []
        async for line in response.aiter_lines():
            if line:
                lines.append(line)
            else:
                event = frame("\n".join(lines))
                if event:
                    events.append(event)
                    if on_event:
                        on_event(*event)
                lines = []
        if lines:
            raise ValueError("unterminated chat frame")
    body = response_from_events(events, command)
    if "snapshot" not in body:
        raise ValueError("chat stream requires recovery")
    return body, events

"""Scripted upstream stages for public chat HTTP regressions."""

import json

from app.tests.support.chat_client import text_call

PASS = '{"assignments":true,"consequence":true,"answers_question":true}'
FAIL = '{"assignments":false,"consequence":false,"answers_question":true}'


def action(move, coverage, **roles):
    return json.dumps({"action": move, "coverage": coverage, **roles})


def reviewed(play, text):
    return [text_call(play), text_call(text), text_call(PASS)]

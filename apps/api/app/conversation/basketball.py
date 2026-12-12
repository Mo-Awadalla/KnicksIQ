from __future__ import annotations

import re
from typing import Any

from app.conversation.domain import Exchange
from app.models.box_score import PlayerGameStat
from app.models.game import Game
from app.models.player import Player
from app.services.query_operations import normalize_text
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

_QUIZZES = tuple(
    f"Who led the Knicks in total {stat} in the regular season?"
    for stat in ("points", "assists", "rebounds", "steals", "blocks")
)


def quiz_turn(history: tuple[Exchange, ...], message: str) -> tuple[str, bool] | None:
    q = normalize_text(message)
    if re.fullmatch(r"(?:quiz me|give me (?:a |another )?quiz)(?: on (?:the |this )?season)?", q):
        asked = sum(any(question in item.reply.text for question in _QUIZZES) for item in history)
        return _QUIZZES[asked % len(_QUIZZES)], False
    if not history or history[-1].reply.status != "complete":
        return None
    if len(q.split()) > 6 or re.search(r"\b(?:why|how|what|when|show|change|stop|instead)\b", q):
        return None
    for question in _QUIZZES:
        if question in history[-1].reply.text:
            return question, True
    return None


def quiz_messages(question: str, guess: str | None, answer: str, ref: str) -> list[dict[str, Any]]:
    if guess is None:
        instruction = "Ask this Knicks trivia question exactly. Do not reveal the answer."
        content = question
    else:
        instruction = (
            f"You asked: {question} The correct player is {answer}. "
            "The fan is guessing. Accept a correct surname. In a few words, tell them if they "
            f"got it. Then put [[{ref}]] on its own line. It expands to the verified answer. "
            "Do not add any other text or numbers."
        )
        content = guess
    return [{"role": "system", "content": instruction}, {"role": "user", "content": content}]


async def team_context(db: AsyncSession, release_id: int) -> str:
    players = await db.execute(
        select(Player.full_name, Player.position)
        .join(PlayerGameStat, PlayerGameStat.player_id == Player.id)
        .where(
            PlayerGameStat.release_id == release_id,
            PlayerGameStat.team_id == "NYK",
            PlayerGameStat.minutes > 0,
        )
        .group_by(Player.id, Player.full_name, Player.position)
        .order_by(func.sum(PlayerGameStat.minutes).desc(), Player.id)
        .limit(10)
    )
    names = ", ".join(f"{name} ({position})" if position else name for name, position in players)
    if not names:
        return ""
    wins = await db.scalar(
        select(func.count())
        .select_from(Game)
        .where(
            Game.release_id == release_id,
            Game.season_type == "playoffs",
            Game.status == "final",
            ((Game.home_team_id == "NYK") & (Game.home_score > Game.away_score))
            | ((Game.away_team_id == "NYK") & (Game.away_score > Game.home_score)),
        )
    )
    context = f"Some players who actually played for these Knicks: {names}."
    if wins == 16:
        context += " The Knicks won the championship that season. Speak in hindsight."
    return context

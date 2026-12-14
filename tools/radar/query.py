"""Explore numeric profiles without sending chat, text embeddings, or inference requests."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from urllib.parse import urlsplit

from app.services.analyst_matchups import matchup_report
from app.services.analyst_profiles import custom_neighbors, drifts
from qdrant_client import QdrantClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine


async def query(args: argparse.Namespace) -> None:
    dsn, url = os.environ["RADAR_DATABASE_URL"], os.environ["RADAR_QDRANT_URL"]
    if not all(urlsplit(u).hostname in {"localhost", "127.0.0.1", "::1"} for u in (dsn, url)):
        raise ValueError("The offline query command accepts only loopback services")
    client = QdrantClient(url=url, timeout=10)
    engine = create_async_engine(dsn.replace("postgresql://", "postgresql+asyncpg://", 1))
    try:
        async with AsyncSession(engine) as db:
            await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            if args.command == "matchup":
                result = await matchup_report(db, client, args.season, args.entity, args.opponent)
            elif args.command == "neighbors":
                result = await custom_neighbors(
                    db,
                    client,
                    args.season,
                    args.side,
                    args.entity,
                    args.start,
                    args.end,
                    style=args.style,
                    reference_season=args.reference_season,
                )
            else:
                result = await drifts(db, client, args.season, args.release)
            if not result:
                raise SystemExit("No compatible profiles or insufficient verified coverage")
            print(json.dumps(result, indent=2, allow_nan=False))
    finally:
        await engine.dispose()
        client.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--season", required=True)
    modes = parser.add_subparsers(dest="command", required=True)
    drift = modes.add_parser("drift")
    drift.add_argument("--release", required=True)
    neighbors = modes.add_parser("neighbors")
    neighbors.add_argument("--entity", required=True)
    neighbors.add_argument("--side", choices=("player", "offense", "defense"), required=True)
    neighbors.add_argument("--start", required=True)
    neighbors.add_argument("--end", required=True)
    neighbors.add_argument("--style", action="store_true")
    neighbors.add_argument("--reference-season")
    matchup = modes.add_parser("matchup")
    matchup.add_argument("--entity", required=True)
    matchup.add_argument("--opponent", required=True)
    asyncio.run(query(parser.parse_args()))


if __name__ == "__main__":
    main()

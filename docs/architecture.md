# KnicksIQ architecture

## Production system

KnicksIQ is one conversation backed by published season archives.
Render hosts a static React chat and a FastAPI service. Neon Free
Postgres is the authoritative store. Render Free Key Value holds conversation
records, owner leases, shared rate limits and the application AI budget ledger.
Qdrant Cloud holds release-versioned retrieval indexes. OpenRouter streams the
conversational replies. Sentry receives scrubbed errors and low-sample traces.

Postgres and one validated active `dataset_releases` row are required for
data readiness and for exact facts. Team opinions use the latest published stats
when available. Without Redis the chat is unavailable; without the provider a reply
settles interrupted rather than falling back to a mock.

## Immutable release boundary

NBA access, normalization, reconciliation, report generation, and manual report
review happen offline. The release tools export a versioned bundle containing
games, events, period scores, team and player box scores, teams, players, and
one hash-bound reviewed report per game. The loader verifies the supplied
SHA-256, validates the bundle, and imports it transactionally and idempotently.

Answers default to the active validated release. Historical comparisons can
use previously activated seasons but never staged or unvalidated data. The
API does not run migrations or mutate archive data at startup. Because Render's
Free tier does not support pre-deploy commands, the release operator runs the
expand-only Alembic migration against Neon before deployment.

Bundle loading and nightly Radar publication share a transaction-scoped PostgreSQL
lock and switch to a validated release atomically. The bundle CLI can reactivate
a previous release for rollback. Nightly publication requires a current archive,
rejects retired candidates and older seasons, and preserves completed games and
verified play feeds within the same season.

## Runtime request flow

The web application is one chat. It calls `POST /chat/turns`, `GET /chat/current`
and `POST /chat/cancel` with a per-tab capability in `X-Chat-Token`. Redis holds
the conversation record and the live owner lease; every transition is an atomic
script in `app/conversation/store.py`. A turn selects one answer path. Exact
answers can be returned directly from checked facts. Private `lookup` calls
use release-pinned calculations, Postgres and optional Qdrant search. Team
opinions and play decisions are checked before publication. General discussion
can stream sentence by sentence.
See `docs/conversation.md` for the lifecycle and `docs/api.md` for the contract.

Production routing exposes only health probes and the conversation. It
excludes archive, game, player, team and report reads, ingestion, job enqueue,
run detection, report creation, Swagger, and OpenAPI. Workers and MCP are
offline/development packages, not deployed production services.

## Data model

`dataset_releases` owns activation and validation metadata. Basketball rows are
release-scoped through `release_id`; a game identity is unique inside a release.
The core hierarchy is:

```text
dataset_releases
  games
    game_events
    period_scores
    team_game_stats
    player_game_stats
    scoring_runs
    bad_stretches
    reports
```

Teams and players supply entity metadata. Documents/chunks support offline
index generation. Jobs exist for offline/development workflows only.

The CLI registers jobs in SQL and runs them directly. Only a queued job may
start, and work completion requires a started job. Terminal jobs cannot restart.
Event replacement and feature detection lock the same game row.
Replacing events invalidates cached runs and bad stretches in the same transaction.
The season-cache CLI still gates overall readiness on successful analysis and RAG
artifacts; NBA retries each acquire their own rate-window admission.
See `docs/data-model.md` for field-level detail.

## RAG indexing

The offline indexer builds immutable Qdrant collections for game summaries,
box-score facts, reviewed reports, and possession chunks, then emits validated
candidate aliases. Promotion changes stable aliases in one operation and refuses
missing targets or physical-collection name collisions without deleting data.
Legacy name migration is a separate maintenance operation. Possession-boundary or
window-metadata changes require rebuilt, verified index candidates before promotion.
Production uses Qdrant Cloud Inference with the configured 384-dimensional MiniLM
model; the API image contains no PyTorch or local model weights. Postgres remains
the authoritative source and can rebuild every collection.

## Safety and operations

- Data readiness requires Postgres and a validated active release. Deployment
  also checks chat session access and the model configuration.
- Anonymous clients are protected by per-minute and per-day limits using a
  daily HMAC of the resolved client address.
- API responses include request IDs and hardened security headers.
- Sentry scrubbing removes request data, headers, cookies, environment, user
  data, prompt text, and breadcrumb details; replay is disabled.
- Migrations are expand-only so the previous image and release remain available
  for rollback.
- Rollout records persist attempted components before external I/O, so interrupted
  or uncertain publication retains the restoration scope.

Operational procedures and launch gates live in
`docs/production-runbook.md` and `docs/release-checklist.md`.

# KnicksIQ production runbook

KnicksIQ reads published season archives. The API does not migrate, seed or ingest at startup. Chat needs Redis for conversation state and the spending limit. It needs an allowed model for replies. A ready database alone does not prove chat works.

## Liveness, readiness, and the container probe

`GET /health/live` is process liveness only. It touches no dependency, and Render uses
it as the deploy health check so a first deploy can complete before release data is
loaded. `GET /health/ready` checks Postgres, a validated active release and production
configuration. It returns 503 while a required data check fails. A 200 alone is not
enough for promotion: require `chat.store` to be `ok` and `chat.provider` to be
`configured`. These check a real session read and model configuration without
calling the provider. The approved conversation checks still establish actual
answer quality.

```bash
curl -sS -H 'X-Forwarded-Proto: https' "$API/health/live"
curl -sS -H 'X-Forwarded-Proto: https' "$API/health/ready"
```

Production redirects plaintext HTTP to HTTPS, and that redirect stays in force. The
container `HEALTHCHECK` runs inside the container against its own loopback port, where
no TLS terminator exists, so it presents the same scheme header a trusted edge sends
and requires HTTP 200 from `/health/live`:

```bash
docker exec knicksiq-api python -m app.api.health_probe
```

A redirect, a timeout, or any other status exits non-zero and the container is marked
unhealthy. The probe never disables the redirect and never sends a public caller's
header. It trusts the scheme header only because it connects from loopback, so if
`FORWARDED_ALLOW_IPS` is narrowed to the edge address, loopback must remain in that
list or the probe will be redirected and the container will report unhealthy.

## Verification requirements

These are controls that must be confirmed in the deployed environment. They are
requirements, not claims about the current deployment.

1. **Independent provider cap.** The application reserves against a shared Redis
   ledger using `OPENROUTER_MONTHLY_CUTOFF_USD=2`. A missing ledger restarts at zero.
   Confirm a provider-side limit bounds total charges to the owner's approved
   amount. Record the value and its verification date. Do not infer it from
   application logs or raise either limit automatically.
2. **Proxy trust.** The container must receive traffic only through the Render edge.
   Confirm the edge's `X-Forwarded-Proto` is honored (otherwise every public request
   is redirected) and that `request.client.host` is the end-user address (otherwise all
   users share one rate-limit identity). Both depend on uvicorn's trusted
   forwarded-for addresses (`FORWARDED_ALLOW_IPS`, default loopback). Verify by
   comparing observed per-client limiting in production with the edge's forwarding
   configuration.
3. **Runtime database grants.** The API never writes basketball data or schema. Confirm
   the runtime role holds only `SELECT` on the application tables and views and cannot
   run DDL, then record the observed grants. Do not assume least privilege from the
   connection string alone.
4. **Container health contract.** Confirm the deployed container reports `healthy` and
   that the probe succeeds from inside the container using the command above, not only
   through the public edge.
5. **Rate-limit storage bound.** The in-process limiter tracks at most 10,000 client
   identities. Timestamps older than the minute or day window are trimmed on amortized
   sweeps, and a client's state is dropped once both windows are empty, so an abandoned
   day-rotating HMAC identity is pruned instead of accumulating. Live windows are never
   evicted. When the table is full, a request from an untracked identity is refused with
   the public `429` and allocates nothing, while an identity that is already tracked
   keeps the minute and day debt it has accrued. Redis remains the authoritative shared
   limiter when it is configured. Confirm the process' resident memory stays flat under
   sustained distinct-source traffic, and that a source refused at the cap stays refused
   instead of being admitted after another client's window is dropped.

## Repeatable local production scenario

`tools/release/production_e2e.py` starts an isolated Postgres, Redis, production-profile
API, and built frontend on fresh ports `19430`–`19433` and writes its evidence to
`release-artifacts/production-completion/`. It uses no provider traffic.

```bash
uv run --frozen --all-packages python tools/release/production_e2e.py
```

## Bounded analyst evaluation

`tools/release/eval_runner.py` evaluates the current worktree against an isolated local
restore. The disabled profile records all 120 cases without provider traffic. The proposed
label-enrichment tool adds identity metadata only; it does not freeze labels or approve
semantic targets. Keep unresolved gold blockers visible.

Service mode is separate and never reads keys from `.env`. An operator must issue a
`evaluation-budget-approval-v4` binding the evaluation identity, candidate commit and source
digest, model, upstream and spend bound, and must provide a provider-side billing limit
independently. Changed source requires a new approval. The runner
uses loopback Redis and the evaluation-only signed-proof entrypoint. Every attempt is
persisted before network IO. A local fake proves the bounded request boundary only, not
provider quality, and is blocked by the scorer.

Do not deploy or promote from local evidence. The provider-side cap, edge behavior, runtime
database grants, hosted health and directory membership remain separate production checks.

## Failed deployment and rollback

1. Stop promotion if readiness, the chat shell, the retired routes or the approved chat checks fail.
2. Keep the previous Render image active. Migrations are expand-only, so the previous image remains compatible.
3. A code release never changes data. For a bad data publish, disable `RADAR_NIGHTLY_ENABLED`, then restore the matching archive and `radar` tables from the same backup.
4. After a data restore, verify the restored data version and totals against the approved bundle. With provider approval, ask for a specific play and the score of the same game. Refresh and confirm both replies remain visible.

## Database restore and rebuild

1. Preserve the failed database and record the active release version and bundle SHA-256.
2. Create or reset the Neon database, run `alembic upgrade head`, then run `knicksiq-load-release <bundle> --sha256 <sha> --activate`.
3. The loader is transactional and idempotent. It must complete without NBA.com access.
4. Target core archive RPO is zero from the immutable bundle and RTO is under four hours.

## Dependency outage

- If Redis fails, recover conversation storage before retrying any uncertain request. A lost ledger restarts at zero. Verify the independent provider cap.
- If the provider fails or the budget runs out, expect an interrupted reply. Preserve any delivered text. Never treat an HTTP 200 stream as proof of a complete answer.

### Nightly publishing

The nightly job publishes completed Knicks games to chat. It also stores the league's box scores in Postgres. Chat reads those only while they match the active release. Without them, questions that compare the Knicks with the league cannot be answered.

The `stat-radar.yml` workflow runs daily at 12:45 UTC when `RADAR_NIGHTLY_ENABLED=true`.
Restrict the `radar-production` environment to the `main` branch. Supply
`RADAR_DATABASE_URL` for the separate database publisher there. Keep it out of the
web build and the chat API. The worker needs the existing archive tables and radar
schema.

The job commits the new active season, box scores, eligible plays and league box
scores in one transaction, so a failure leaves the previous archive active. It
retains the previous season. A rerun with the same games changes nothing.
An unavailable or inconsistent play feed leaves the game with a box score only.
The job does not generate scouting reports.
Deploy the API change first (no migration). Confirm that
`https://api.knicksiq.win/health/ready` includes `archive` for the active release
before rolling out the workflows. Missing or null coverage is unverified, not a
pass. Readiness checks availability; they never contact GitHub or decide freshness.

After publication, **Verify hosted archive** compares the current attempt's
`coverage.json` → `archive` (Knicks season, through date, count and game ID digest)
to that endpoint. `report.json` must match the hosted version and play count.
An unchanged date is fine on an off-day. Fewer verified plays than games means
some games have box scores only. This proves agreement with the observed feed,
not that the upstream feed itself is current.

Subscribe to Actions failures for both workflows. At 17:15 UTC **Check nightly
archive observation** requires today's latest scheduled `main` run to have
completed successfully, including the hosted proof. Manual publications don't
count. A paused publisher (`RADAR_NIGHTLY_ENABLED` off) still alerts. If GitHub
stops both schedules, neither can alert; check run history independently.

On failure, inspect the publish log and that attempt's `radar-verification-<run>-<attempt>`
artifact. Reconcile the active version before retrying any write. To recheck without
publishing, extract just that artifact and run
`python -m tools.radar.freshness archive <extracted-root>` (contains one season
directory). This compares that snapshot to the live API now, not the schedule.
Check a current vs previous comparison. To recover a previous release, restore its
archive and `radar` tables from the same backup before restarting the schedule.

To rehearse a publish, restore the approved archive to a disposable loopback database
and set `RADAR_DATABASE_URL` to it. Take `kaggle_version` and `nba_data_revision` from the
`report.json` saved with those sources, then run
`uv run --frozen --package knicksiq-worker python -m tools.radar.refresh --season <season> --version <kaggle_version> --revision <nba_data_revision> --publish --source <saved-sources> --out <directory>`
twice. The second report must say `"changed":false`. So may the first, when the restored
archive already holds that snapshot.

### After this deploys: retire Qdrant

Chat and the nightly job no longer use Qdrant. The API ignores its old settings, so
nothing has to be deleted at deploy time. Rolling back to an older release needs
everything below. Delete it only once no rollback target needs it, in this order:

1. Confirm one scheduled nightly run published and passed **Verify hosted archive**.
2. In GitHub's `radar-production` environment, delete the `RADAR_QDRANT_URL` and
   `RADAR_QDRANT_API_KEY` secrets.
3. In Render's `knicksiq-api` environment, delete `QDRANT_URL`, `QDRANT_API_KEY`,
   `RAG_QDRANT_ENABLED`, `RAG_QDRANT_CLOUD_INFERENCE`, `RAG_HYBRID_ENABLED` and any
   other `QDRANT_*` or `RAG_*` variable. Removing them from the blueprint does not
   delete them.
4. Delete the Qdrant Cloud cluster and its API keys.

Leave the `radar` tables in place. Chat still reads `radar.game_stats` and
`radar.embedding_models`.

If you roll the nightly job back to an older commit, first give the new row the one
field the older publisher needs, as a database operator:

`UPDATE radar.embedding_models SET metadata = metadata || '{"matchup_games": 0}' WHERE season = '<season>' AND NOT metadata ? 'matchup_games';`

Never delete the row instead. It is what stops a publisher from replacing a newer
snapshot with an older one.

### Analyst reports “Model or budget unavailable”

Budget reservations are atomic and idempotent per reservation identity. A reservation
is charged before the call and settled to the reported cost afterwards; unknown or
timed-out calls stay charged. The ledger is `ai-budget:YYYY-MM` with the outstanding
`ai-budget:YYYY-MM:reservations` hash, and it is `PERSIST`ed on every reservation.

The recorded owner decision favors availability when the ephemeral ledger is lost.
A missing ledger starts at zero. Preserve that policy unless the owner replaces it.

The application cutoff bounds reservations only while the ledger survives.
`allkeys-lru` eviction and restarts can repeatedly reset it within one month.
`PERSIST` removes expiry but does not prevent LRU eviction.
A verified provider-side limit must independently bound total billed usage.

Check the latest reply in the settled snapshot. A budget stop interrupts the reply.
Use **Retry reply** to start another attempt after the problem is resolved.
Replaying a request reads the saved conversation without starting another generation.

Historical record (policy since superseded): on 2026-09-22 the production ledger was
absent while Redis sessions worked; provider monthly usage was $0, lifetime usage was
$0.00084725, the reservation hash was empty, and the missing ledger was restored at
$0.07 against the then-current $8 cutoff. The current blueprint cutoff is $2 and a
missing ledger no longer blocks reservations.

## Elevated errors

Correlate the public `request_id` with scrubbed API logs. Do not request or copy user prompts. Check Postgres pool saturation and statement timeouts first, then optional dependency timeouts. Roll back when the error rate exceeds 1% and the cause is release-specific.

## Conversation provider outage or spend stop

Every new reply needs the provider. Clearing `AI_API_KEY` or reaching the Redis
cutoff interrupts new replies. History stays readable in both cases.
Do not raise `OPENROUTER_MONTHLY_CUTOFF_USD`
or change `AI_CHAT_MODEL` and `OPENROUTER_ALLOWED_MODELS` without owner approval.
Investigate with the per-attempt `conversation.turn` log fields (outcome, reason,
route, calls, corrections); they contain no user text.

## Secret rotation

Rotate one secret at a time: database, Redis, OpenRouter, Sentry, Formspree, then the IP-HMAC secret. The HMAC secret intentionally invalidates rate-limit keys. Redeploy the same immutable image, run smoke checks, and revoke the old secret.

## Backups and monitoring

Neon Free does not replace an application-owned backup. Retain the validated,
hash-bound release bundle as the source of truth and rehearse rebuilding a new
Neon project from it. Sentry must have API/frontend exception alerts, latency
tracing, and an external `/health/live` uptime check. Session replay stays
disabled and `before_send` removes requests, headers, cookies, users, prompts,
and breadcrumbs.

## Verification and promotion

Use the [release checklist](release-checklist.md) to verify the tested commit.

The streaming capability probe and repeated conversation check both use the configured
provider. Get approval for the provider and budget before running either. Use a private
API and the same model as the candidate:

```sh
uv run --package knicksiq-api python -m app.evaluation.analyst_evaluation \
  --base-url http://127.0.0.1:8000 --repetitions 5 \
  --output docs/release-evidence/analyst-evidence-v1/conversations.json
```

The harness stops if provider capability fails. Automated protocol tests use
scripted models and actual local Redis; they do not measure provider answer
quality or count toward LLM release success. Human review, held-out reviewer
calibration, answerable completion, naturalness and latency classifications must be
supplied separately. Missing measurements fail the gate helper. Existing release
approvals remain required; this implementation does not automatically promote or deploy.

Check `AI_CHAT_MODEL` against `OPENROUTER_ALLOWED_MODELS` in the blueprint and on the
running service. The app uses streamed replies. A capability probe cannot approve the
quality of a reply or its supporting facts. Use the [service evaluation procedure](evaluation-service.md)
for the signed run and independent review.

Development conversations and a separate held-out reviewer challenge draft live
under `app/evaluation/analyst-fixtures/`. Draft expected verdicts are explicitly
marked `human_reviewed: false`; they must be reviewed by a person before they can
satisfy the calibration gate. The held-out set includes causal claims hidden in
otherwise correct prose, hedged causation, subject/sign/scope swaps, retrieval
as a denominator, extreme-selection overclaims and injected source instructions.

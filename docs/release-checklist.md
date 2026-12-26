# Release verification

Use the [versioned release record](release-evidence/release-record.json) and
[generated owner review view](release-evidence/release-record.md) as the source of
release status. Historical local preflight results do not establish current deployment readiness.

Generate the view and run the same gate as deployment from the evidence checkout.
Use `--tested-root` for the separate clean checkout at the commit being released:

```sh
uv run --project ../tested --package knicksiq-api python -m app.services.release_evidence \
  docs/release-evidence/release-record.json --tested-root ../tested --render
```

The launch configuration is the streamed season conversation on the allowlisted model. Automatic
Render deployments stay disabled. Both NOW workstreams block deployment. NEXT and LATER are
outside this release gate and hosting remains unchanged.

The gate validates the `$2` `OPENROUTER_MONTHLY_CUTOFF_USD` and that `AI_CHAT_MODEL`
is inside `OPENROUTER_ALLOWED_MODELS` in `render.yaml`, not just the record. The deployment command reads that blueprint
from `--tested-root` while resolving evidence artifacts from the evidence checkout.
A missing or invalid blueprint blocks promotion.

The record certifies application code, not season data. The nightly publisher validates and
activates data separately, so a new game never makes a code release stale. A release never
changes the active season or search aliases.

Keep the tested checkout clean. Set `tested_commit` and `candidate.source_sha256`
from that checkout's `candidate_identity()`. Set `evaluation_archive.data_version` to the
frozen archive used for scoring. Both `evaluation_archive.bundle_sha256` and `hashes.bundle`
must identify its bundle. This archive does not need to match the live one.

The launch approval is a JSON file with `"approved": true` and the exact `tested_commit`.
An approval for another commit is rejected.

Point `checks.evaluation.path` to the full provider scorer report. Use that file's SHA-256
for both `checks.evaluation.sha256` and `hashes.evaluation`. A label file or a copied
score summary cannot replace the report. The deploy command checks the clean checkout,
question IDs, scored denominators, provider proofs and separate narrative results.

Point `checks.fan_conversations.path` to the reviewed conversation report. See
[fan conversations](evaluation.md#fan-conversations) for collection and the pass mark.

On a clean candidate, run the provider outage check against a disposable local archive
restore and a dedicated loopback Redis instance. Run the separate retry rehearsal too.

```sh
uv run --frozen --all-packages python tools/release/provider_outage.py \
  --db-url "$LOCAL_API_DB_URL" --redis-port "$LOCAL_REDIS_PORT" \
  --output release-artifacts/provider-outage.json
uv run --frozen --all-packages python tools/release/provider_outage.py \
  --rehearse-recovery --output release-artifacts/retry-rehearsal.json
```

The first report covers all 120 interruptions, refreshes and replays. The second uses
a scripted local provider to check that retry replaces the interrupted reply exactly once.
Neither measures live answer quality.

The published October 28 observations remain in
[the historical readiness snapshot](release-evidence/readiness-20261028.json).
They do not replace current-worktree checks, exact-commit CI or owner approval.

The complete provider-disabled evaluation is a candidate diagnostic, not a release pass.
Its 120-case denominators remain fixed. The 302-fact enriched proposal is still
unapproved and unfrozen, and all 50 original semantic targets are unresolved.
The recorded owner decision keeps unresolved semantic cases release-blocking.
Local signed-service tests use a fake upstream and never establish provider quality.
Do not create approval or freeze records, set semantic targets, or promote the answer mode.

The October 30 public-source check recalculates all 302 proposed factual values.
It uses ESPN box scores for 100 games and Basketball Reference for the remaining game,
with fresh NBA pages recorded separately as same-origin consistency checks.
The turnover comparison needs its player-attributed definition stated explicitly because
Basketball Reference team totals also include unassigned team turnovers.
Local evidence is saved in
`release-artifacts/production-completion-20261030/independent-web-label-validation.json`.
This verifies values over declared source populations, not every question interpretation,
semantic relevance target, owner approval or candidate whole-answer review.

Repeatable production scenario (isolated Postgres, Redis, production-profile API, and
built web app on ports `19430`–`19433`, no provider traffic):

```sh
uv run --frozen --all-packages python tools/release/production_e2e.py
```

Verify these checks against the deployment and save the results with the release record:

- An independent provider-side monthly limit exists and is consistent with the $2
  `OPENROUTER_MONTHLY_CUTOFF_USD` application cutoff. A missing Redis ledger restarts
  at zero by recorded owner decision, so the provider limit is the only independent stop.
- The Render edge's forwarded scheme and client address reach the container: without
  the scheme every public request is redirected, and without the address every user
  shares one rate-limit identity.
- The runtime database role holds only `SELECT` on application tables and views.
- The deployed container reports healthy through its own health probe, and
  `/health/ready` returns 200 with the expected data version. Liveness alone is not a
  go-live gate. Verify `chat.store` is `ok` and `chat.provider` is `configured`.
- Send `GET` to `/games`, `/players`, `/teams`, `/reports`, `/analysis`,
  `/api/games`, and `/api/reports` on the hosted API. Each must return `404`,
  `405`, or `410` without serving records.
- In the hosted chat, ask for one checked play, then ask a follow-up about the
  same game. Refresh the page and confirm that both answers remain in the thread.

See `docs/production-runbook.md` for the exact commands and procedures.

Evaluation labels require owner approval in batches. Do not fill approvals on the owner's
behalf. The tested commit, evaluation and bundle hashes, environment checks, deployment IDs
and application rollback targets belong in the record. Report approvals belong to the archive
bundle: `knicksiq-build-release` rejects unreviewed reports.

Application deployment rebuilds the exact tested Git commit on existing Render services;
these rebuilt artifacts are not asserted identical to CI artifacts. Capture both existing
application deployments before promotion. The live API must be ready before a release starts.
Smoke-test both resulting services. The check accepts newly published data but rejects an
earlier season. Restore both changed services on failure; restoration is not atomic and
never changes data. Stop promotion and alert the owner if any restoration fails.

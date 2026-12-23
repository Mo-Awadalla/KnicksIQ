# KnicksIQ

KnicksIQ is an anonymous, unofficial place to talk about the Knicks.
Chat defaults to the latest published season, not a live scoreboard.
Ask for a previous season by name or compare two seasons. Ask “What season are you using?”
to check the last completed game in each published season.
One chat supports takes, disagreements, relevant basketball history, hypotheticals and quizzes.
Replies stream from the model. Read-only tools check exact season facts quietly;
game records, reports, receipts and source panels are not public browsing surfaces.

## Production shape

- `apps/web`: one fixed-light React chat built with Vercel UI SDK.
- `apps/api`: conversation streaming, recovery, health and private read-only factual tools.
- Neon Free Postgres: authoritative factual data and active release metadata.
- Render Free Key Value: ephemeral shared rate limits, response caching, and AI budget state. A lost monthly ledger restarts at zero under a recorded owner decision. The `$2` application cutoff applies while that ledger survives. Repeated losses can reopen spending, so a verified provider-side limit must bound total monthly charges.
- Qdrant Cloud provides optional hybrid retrieval; Postgres/lexical retrieval remains authoritative when it is unavailable.
- OpenRouter: conversational replies and bounded internal fact lookup. Missing credentials produce honest unavailability, not a mock or stat-only answer.
- Sentry: optional scrubbed monitoring. The browser does not enable session replay or performance tracing.

Workers, ingestion, report generation, MCP, admin routes, Swagger, and runtime data mutations are
not part of the production deployment. NBA ingestion and release construction are offline tools.

`apps/web` is the only maintained frontend. The retired frontend remains available
in Git history; historical release evidence is kept unchanged. Install frontend
dependencies from `apps/web/pnpm-lock.yaml`; `node_modules/` is ignored repository-wide.

## Current release candidate

The recovered 2025–26 candidate is under `release-artifacts/2025-26`:

- 101 canonical games: 82 regular season and 19 postseason.
- 46,500 normalized play-by-play events.
- 202 team box-score rows and 2,748 player box-score rows.
- 816 period-score rows, including overtime recovery from cumulative play-by-play.
- 101 deterministic report drafts and a hash-bound manual review pack.
- Data-only bundle SHA-256: `55d6aa90c206f3b3386cb4b8d056fb84ae51f5482a86e8c2ee920c72378c385c`.

Code release eligibility is tracked in the [machine-readable release record](docs/release-evidence/release-record.json)
and its [generated review view](docs/release-evidence/release-record.md). Local archive counts
above do not establish active production identity or approval. The replacement report review policy
requires agent verification of every report and owner approval of the template, exceptions and
content-bound audit summary. Unresolved report checks block that archive bundle, not a code release.

## Local development

Enable the repository's pre-commit hook once per clone with `make hooks`.
`make install` also enables it. The hook requires Git and Python 3.10+ and checks
only added, modified, renamed, or type-changed regular files in the index, using
their staged contents. Each authored text file must be at most 5,000 tokens,
calculated as bytes / 4, or 20,000 bytes. Unstaged and unchanged files are ignored.

Lockfiles, generated output, and vendored dependencies are excluded through the
staged `.gitattributes` rules. Binary blobs, symlinks, and submodules are skipped.
For additional machine-generated output, add a narrowly scoped
`linguist-generated=true` rule and stage it alongside the output. Authored text is
checked regardless of whether an agent or a human wrote it.

If a commit is blocked, split code into cohesive sibling modules and documents by
topic, update imports or links, and keep every resulting file within the limit.
Run the relevant E2E checks, stage the split files with `git add`, and retry.
To verify the hook with real commits in temporary repositories, run
`python3 tools/hooks/e2e.py`. Repeatable results and rejection messages are saved
to `release-artifacts/hooks/e2e.json`.

Audit all existing authored files, including untracked source, with
`python3 tools/hooks/inventory.py release-artifacts/hooks/inventory.json`.
This uses worktree contents and attributes, reports each file above the same
20,000-byte limit, and exits unsuccessfully if any remain.

Start the read stack:

```bash
docker compose up -d postgres redis qdrant api web
```

Useful URLs:

- Web: `http://localhost:8080`
- API liveness: `http://localhost:8000/health/live`
- API readiness: `http://localhost:8000/health/ready`
- API docs in development only: `http://localhost:8000/docs`
- Qdrant: `http://localhost:6333`

Readiness intentionally returns 503 until a validated release is active. API startup never creates
tables, runs migrations, seeds data, ingests games, or generates reports.

## Release recovery workflow

Back up and migrate the cached database first, then fetch only the missing release dimensions:

```bash
DB_URL=postgresql+asyncpg://knicksiq:knicksiq@localhost:5432/knicksiq \
uv run alembic upgrade head

DB_URL=postgresql+asyncpg://knicksiq:knicksiq@localhost:5432/knicksiq \
NBA_API_RATE_REMAINING_MINUTES=30 \
uv run --package knicksiq-worker knicksiq-fetch-release-boxes \
  --season 2025-26 \
  --out-dir release-artifacts/2025-26/box-scores

DB_URL=postgresql+asyncpg://knicksiq:knicksiq@localhost:5432/knicksiq \
uv run --package knicksiq-worker knicksiq-export-release \
  --season 2025-26 \
  --version 2025-26.20260714.1 \
  --box-dir release-artifacts/2025-26/box-scores \
  --review-manifest release-artifacts/2025-26/report-approvals.json \
  --output release-artifacts/2025-26/release-candidate.json
```

Generate the review pack and strict production bundle:

```bash
uv run --package knicksiq-worker knicksiq-create-report-review-pack \
  release-artifacts/2025-26/release-candidate.json \
  --markdown release-artifacts/2025-26/reports-review.md \
  --approvals release-artifacts/2025-26/report-approvals.json

uv run --package knicksiq-worker knicksiq-build-release \
  release-artifacts/2025-26/release-candidate.json \
  release-artifacts/2025-26/knicksiq-2025-26.json.gz
```

`knicksiq-build-release` rejects unreviewed reports. Candidate-only data validation can explicitly
use `--allow-unreviewed-reports`; such a bundle cannot be loaded or activated by the production
loader.

Load the final bundle transactionally and idempotently:

```bash
DB_URL=postgresql+asyncpg://USER:PASSWORD@HOST/DATABASE \
uv run --package knicksiq-worker knicksiq-load-release \
  release-artifacts/2025-26/knicksiq-2025-26.json.gz \
  --sha256 SHA256_FROM_BUILD \
  --activate
```

## Verification

Backend:

Backend HTTP tests require an existing loopback PostgreSQL database named
`knicksiq_rehaul_*`. Before `make test`, set `CHAT_E2E_DATABASE_URL` and
`READINESS_TEST_DATABASE_URL` to its database URL. Use a test role that can create
and drop databases. Do not use production credentials.

```bash
uv run ruff format --check apps packages migrations
uv run ruff check apps packages migrations
uv run pyright apps packages migrations
make test
```

The backend suite checks public HTTP/tool workflows and distinct arithmetic,
security, and concurrency boundaries. `make test` also runs provider-free
evaluation CLI scenarios; these replace duplicate evaluator helper tests rather
than weakening citation, budget, or label-integrity gates. Add regression cases
at the public boundary that owns the behavior, not at every internal layer.


Frontend:

```bash
cd apps/web
pnpm lint
pnpm format:check
VITE_API_URL=/api pnpm build
pnpm test
```

See [frontend verification](apps/web/README.md) for the separate telemetry-enabled build
and actual SDK envelope-redaction probe. Scripted upstream tests prove delivery and recovery,
not the real model's voice or answer quality.

Production images:

```bash
docker compose build api web
```

Production behavior scenarios. The first command starts isolated Postgres, Redis, a
production-profile API, and the built web app on fresh ports `19430`–`19433` and saves
its evidence under `release-artifacts/production-completion/`; it uses no provider
traffic. The second runs the release-membership, container health-probe, real local
HTTP, and rate-limit memory scenarios.

```bash
uv run --frozen --all-packages python tools/release/production_e2e.py

uv run pytest \
  apps/api/app/tests/test_live_release_scenarios.py \
  apps/api/app/tests/test_directory_release_scope.py \
  apps/api/app/tests/test_rate_limit_state.py
```

Liveness is not a go-live gate. Confirm `GET /health/ready` returns 200 with the
expected data version, and confirm the container reports healthy from inside itself:

```bash
docker exec <api-container> python -m app.api.health_probe
```

Check a running local production-profile API against the approved archive:

```bash
uv run --package knicksiq-api python tools/release/readiness.py \
  --base-url http://127.0.0.1:8000 --local-https-proxy \
  --dsn "$LOCAL_API_DB_URL" --api-pid "$LOCAL_API_PID" \
  --bundle release-artifacts/2025-26/reliability-approved-20260928.json.gz \
  --sha256 549af2edd0d195eff60bb318bdc58a8c8e217ea0359c0684d492d5292dcb595b \
  --output release-artifacts/readiness.json
```

Use empty provider keys, disabled Qdrant, and a dedicated Redis database.
Set `LOCAL_API_DB_URL` to the explicit loopback PostgreSQL `DB_URL` supplied when
launching the API. Set `LOCAL_API_PID` to the worker PID, not a launcher or proxy.
The verifier requires a direct loopback listener and checks that worker's database
configuration. The same local user must be able to inspect it through `lsof` and
`ps` or `/proc`. No `.env` database fallback or stored mapping report is accepted.
It compares every canonical game field, player identity, box score, period score,
and event through a PostgreSQL-enforced read-only snapshot using the private runtime
mapping authority. The bundle hash and sole active release must agree.
It also checks release health, private routes, and security headers. It does not
check report text, provider answers, session behavior, or deployment readiness.
Use `--local-https-proxy` only with this direct local origin to supply the HTTPS
header. It does not support inspecting an API behind a separate proxy process.

Local embedding and reranking dependencies are an explicit offline extra:

```bash
uv sync --package knicksiq-api --extra local-rag
```

The production API does not include PyTorch or local model weights. See
`docs/production-runbook.md`, `docs/release-checklist.md`, and `docs/evaluation.md` for operational,
quality, recovery, and owner sign-off gates.

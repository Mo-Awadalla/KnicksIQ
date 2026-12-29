# Render deployment

KnicksIQ ships from the root `render.yaml` blueprint as a manually promoted,
immutable archive.

The web build invokes pnpm through Corepack directly, using the version pinned in
`apps/web/package.json`. Do not run `corepack enable` on Render: it attempts to
write package-manager shims beside Node in the read-only system directory. For an
existing service whose build command is managed in the dashboard, set
`knicksiq-web` → **Settings** → **Build & Deploy** → **Build Command** to:

```bash
cd apps/web && corepack pnpm install --frozen-lockfile && corepack pnpm build
```

Save the command and deploy only after the normal release approval.

## Services

- `knicksiq-api`: Dockerized FastAPI read service.
- `knicksiq-web`: static Vite frontend.
- `knicksiq-redis`: ephemeral Render Free Key Value runtime state.
- Neon Free Postgres: external authoritative store supplied through `DB_URL`.
- Qdrant Cloud: external release-versioned vector store supplied through
  `QDRANT_URL` and `QDRANT_API_KEY`.

Chat answers from Postgres. Qdrant Cloud holds the retrieval indexes and is reported by the
readiness check, but no reply depends on it. Redis holds conversation
records (24 hour retention), owner leases, rate limits and the budget ledger;
without Redis the chat is unavailable. Without OpenRouter replies settle
interrupted instead of falling back to a mock. The free Key Value instance is
intentionally non-persistent: losing it loses current conversations and resets
rate-limit and budget state. A lost monthly budget ledger restarts at zero under a recorded owner
decision. The `$2` application cutoff applies while that ledger survives.
Repeated restarts or LRU evictions can reopen spending within the same month.
A separately verified provider-side limit must bound total monthly charges.
See `docs/production-runbook.md`.

## Before creating the blueprint

1. Complete every owner gate in `docs/release-checklist.md`.
2. Confirm the `knicksiq.win` DNS values, Formspree endpoint, and configured model
   allowlist in the blueprint and public files.
3. Create a Neon Free project and Qdrant Cloud cluster. In Render, set `DB_URL`
   to Neon's direct connection string and set `QDRANT_URL`, `QDRANT_API_KEY`,
   OpenRouter, and Sentry secrets. Never store those values in the blueprint.
   For an existing Blueprint service, open `knicksiq-api` → **Environment**,
   enter the values in the existing `QDRANT_URL` and `QDRANT_API_KEY` rows,
   then choose **Save and deploy**. A `sync: false` Blueprint entry is only a
   secret placeholder; syncing the Blueprint does not populate its value.
4. Free Render services do not support pre-deploy commands. Run migrations
   against Neon from the local release environment before deploying:

   ```bash
   DB_URL="$NEON_DIRECT_CONNECTION_STRING" uv run alembic upgrade head
   ```

5. Build, validate, and manually approve the immutable release bundle.
6. Build and scan the exact API image that will be promoted.

## Deployment and activation

1. Create the Render blueprint from `render.yaml`. Automatic deploys are
   intentionally disabled.
2. Confirm the local Neon migration completed. Application startup never
   creates tables, runs migrations, seeds data, ingests games, or generates
   reports.
3. Load the validated bundle with `knicksiq-load-release <bundle> --sha256
   <sha>`. Stage it first; do not activate it until the image and deterministic
   retrieval checks have passed.
4. Build Qdrant from the active Neon release using
   `knicksiq-build-rag-index --season 2025-26 --data-version <version>
   --reset-qdrant`. Validate counts and Recall@5 before promoting its aliases.
5. Activate the matching Postgres release and Qdrant aliases.
6. Manually deploy the immutable API and web artifacts.
7. Render uses `GET /health/live` for deploy health checks so the first deploy
   can complete before release data is loaded. That probe is liveness only:
   before go-live, require `GET /health/ready` to return 200 with the expected data
   version, and require the container to report healthy from inside the container
   (`docker exec <container> python -m app.api.health_probe`). Real-provider chat
   acceptance needs its own bounded owner approval; the release smoke never sends
   a paid question.

Production redirects plaintext HTTP to HTTPS. Confirm the Render edge's
`X-Forwarded-Proto` reaches the container and that `request.client.host` resolves to
the end-user address; both depend on the edge being a trusted forwarded-for peer, and
without the first every public request would be redirected. Without the second, every
user shares one rate-limit identity. Record the observed behavior; do not infer it.

The runtime database role is expected to hold only `SELECT` on application tables and
views. Verify the actual grants on the Neon role; the API never writes data or schema.

Before promotion, also run the repeatable local production scenario, which starts
isolated Postgres, Redis, the production-profile API, and the built web app on ports
`19430`–`19433` without provider traffic:

```bash
uv run --frozen --all-packages python tools/release/production_e2e.py
```

When migrating an existing Blueprint, Render does not delete the old managed
Postgres instance or replace an existing `sync: false` value automatically.
Set `DB_URL` to the Neon direct connection string in the API dashboard, then
delete the old `knicksiq-postgres` resource and downgrade `knicksiq-api` to Free
to stop paid compute charges.

Production exposes only `GET /health/live`, `GET /health/ready` and the three
`/chat` routes. Archive reads, Swagger, ingestion, job, report-generation,
deletion, and run-detection routes are excluded from the production router. The worker and MCP packages remain
offline/development tools and are not Render services.

See `docs/production-runbook.md` for rollback, restore, dependency-outage,
monitoring, and secret-rotation procedures.

## Verified parity release workflow

Current eligibility lives in [the release record](release-evidence/release-record.json),
not historical deployment claims. `Manual verified release` is workflow_dispatch-only.
The workflow currently has no GitHub environment reviewer or separate record-digest
secret. The release record still requires evidence and content approvals, including
evaluation labels and launch. Set the Render service IDs and URLs in `services.api`
and `services.web`. Supply `RENDER_API_KEY` as a GitHub Actions secret available to the
repository. The release job needs no database or Qdrant credentials.

Keep code and evidence commits distinct: the workflow checks out the selected tested code
commit under `tested/` and the workflow's evidence commit under `evidence/`. This avoids
asking a record committed inside Git to contain its own commit hash. Every passing check
must reference the tested code commit and a hashed artifact in the evidence checkout.
The gate reads the deployment blueprint from the tested checkout. Changing only
the evidence checkout's blueprint cannot authorize a different serving mode.

The coordinator sends Render the exact tested `commitId`, records both returned deployment
IDs and verifies the deployed commits. It never changes the active archive or search aliases;
the nightly publisher owns season data. Its preflight rejects stale application rollback
targets, automatic deploys and an API that is not ready. Failures trigger restoration of each attempted service and produce
workflow failure annotations; configure owner notifications for failed workflow runs.
Never continue after `restoration_failed` without owner incident handling.

Render rebuilds from Git, so artifact identity with CI is not asserted. API references:
[trigger deploy](https://api-docs.render.com/reference/create-deploy) and
[rollback](https://api-docs.render.com/reference/rollback-deploy).

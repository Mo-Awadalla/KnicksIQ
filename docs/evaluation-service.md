# Approved service evaluation

Back to the [evaluation guide](evaluation.md).

Real provider traffic requires an explicit operator intent and credentials.
`evaluation-budget-approval-v4` is separate from gold-label approval.
It binds the evaluation identity, candidate commit and source-worktree digest, exact upstream,
model, attempt cap and aggregate dollar bound. Older approvals cannot authorize a run.
The digest covers relevant tracked and untracked executable source and dependency configuration,
including dirty changes, but excludes credentials, generated graphs and release evidence.
Relevant source symlinks are refused rather than followed outside the candidate worktree.
Preparation, preflight and candidate startup must see the same candidate; source drift requires
a fresh operator approval. The approval and run summary report the commit, digest and dirty flag,
not source contents or local source paths. Git and a valid commit are required.
The current verified profile permits at most $2 and 720 upstream attempts.
The approved DeepSeek V4.1 Flash route is `wafer/us` on OpenRouter. The limits
are $0.05 per million input tokens and $0.48 per million output tokens, with
no request fee, reasoning or provider fallback. The driver rechecks the live
route and prices before startup. A change requires fresh price evidence.
Before HTTP, the ledger reserves the published model input context plus the output ceiling.
Only valid prompt and completion token counters release the unused reservation.
Missing usage and failed calls keep their full reservation. The same ledger
covers each streamed chat attempt, including lookups and repairs. A reservation
is a conservative upper bound, not the amount OpenRouter billed.
Checked answers can precede the first paid case. After each case the collector
stops if any attempt lacks a receipt. The ledger keeps the full reservation.
A run with outstanding charges or no metered calls cannot pass.
An attempt ceiling alone is not a dollar bound.

The funding check normalizes provider URLs and permits exemptions only for local fakes.
An empty or unverifiable account stops before the candidate acquires its authority.

Use `app.evaluation.provider_funding.live_spend_bound(limit_nano_usd).payload()`
for the intent's `spend_bound` after the operator approves a dollar limit.
The quote reads public endpoint metadata and makes no inference call.

Prepare the content-bound artifact with `--profile service --prepare-approval "$INTENT"`
and `--approval "$APPROVAL"`, using the same database, mapping and expectations arguments.
Then run `--profile service --approval "$APPROVAL" --redis-url "$LOCAL_REDIS"`.
The Redis URL must also be loopback.
The driver reads the provider key from `KNICKSIQ_EVAL_PROVIDER_KEY`, never from `.env`.

The evaluation-only entrypoint binds a durable ledger before readiness.
Admission is persisted before HTTP. Failures consume attempts and refusals never reach the wire.
A new output directory or restarted process cannot reset either limit.
Shutdown seals and attests a claimed ledger even if collection fails or is interrupted.
Exhausted or unverifiable runs fail instead of publishing successful service evidence.

A signed live challenge must verify before the first chat POST.
Each successful stream forwards every chunk without buffering or delay. After settlement,
the evaluation wrapper appends an `evaluation_proof` SSE event. It binds the exact command,
HTTP status and normalized reply text/status/reason/revision/snapshot/delta count.
It does not attest timing or individual network chunk boundaries. JSON errors retain header proofs.
The v5 run configuration binds the candidate identity, Ed25519 public key and spend profile.
The private seed travels only in candidate memory and `EVAL_RUN_PROOF_KEY`.
Never publish that seed or operational configs containing private filesystem paths.
Offline scoring re-verifies every row from the bound public key.
Missing, changed, replayed or foreign proofs receive no metric credit.

Public chat exposes no model stages. Upstream attempts come only from private ledger attestation. A loopback fake proves boundary behavior only.
Its `local_fake` scope always blocks provider-quality promotion.

```bash
uv run --frozen --package knicksiq-api python tools/release/eval_scenarios.py
```

These adversarial scenarios are synthetic integrity checks, not release measurements.
The 50 original semantic cases receive route-aware behavior scoring.
The separate narrative corpus requires source-first document labels and actual hybrid traces.
Owner approval and a successful funded provider run remain separate release requirements.

The internal evidence grounding gate requires bound answer reviews and checked
source rows. Public citations are not required.

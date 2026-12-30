# Season conversation backend

The public product is one Knicks conversation. This page describes how the API
owns it. The wire contract is in `docs/api.md`.

## Modules

- `app/api/chat.py` owns HTTP: capability header, body validation, rate limits,
  status codes and SSE framing. Its stream response runs each attempt in a task
  it owns and cancels on client disconnect, then waits (shielded) for bounded
  finalization.
- `app/conversation/store.py` is the only writer of conversation state. All
  transitions are Lua scripts over Redis.
- `app/conversation/turn.py` runs one attempt: load the published games, plan, calculate,
  write, save. It enforces the call budget and the deadline.
- `app/stats/` answers questions about the numbers. `planner.py` asks the model for a
  calculation plan, `plan.py` runs it over the rows from `store.py` and `archive.py`, and
  `facts.py` names each result. When a fan asks how a game went, `story.py` works out its
  quarters, swings, runs, ties and late scores from the plays. The `reports` table isn't used.
- `app/conversation/writer.py` holds the voice, asks the model for the reply and checks
  its figures.
- `app/conversation/provider.py` speaks incremental OpenAI-compatible SSE.
- `app/services/analyst_budget.py` reserves and settles provider spending.

## State and transitions

Record `chat:session:<sha256(token)>` is a hash: `revision`, `count`, `x:<n>`
exchange JSON, `pending` (`{attempt, index}`), `cmd:<request_id>` command
digests, `commands` and private `facts`, the plans behind recent replies. `<record>:lease` stores the owner
secret of the pending attempt with a TTL of the turn deadline plus 5 seconds.

| Script | Arguments | Effect |
| --- | --- | --- |
| `BEGIN` | request_id, digest, kind, expected_revision, message, exchange_id, owner, lease_ms | Reconciles an orphan, then: recorded command with another digest gives `request_conflict`; the same command still writing gives `reply_pending`; a recorded command gives `replay` with the current snapshot. Otherwise checks no pending attempt (`conversation_busy`), revision (`revision_conflict` plus revision), capacity (`conversation_full`) and the retry target (`not_retryable`), writes the writing reply, `pending`, the command digest and the lease, and advances revision. Returns `begun`, revision, saved plans and snapshot. |
| `CHECKPOINT` | attempt, owner, base_revision, text | Saves the reply prefix only when the lease holds this owner, `pending` is this attempt and revision equals the base. Returns 1 or 0. Never advances revision. |
| `SETTLE` | attempt, owner, base_revision, status, reason, text, facts | Same ownership checks, then writes the terminal reply, stores the plans, clears `pending` and the lease, advances revision. Re-running an identical settlement after it applied returns the same result. Otherwise returns `fenced`. |
| `CANCEL` | attempt, expected_revision | Reconciles an orphan; the exact pending attempt at that revision becomes `stopped` with its saved prefix, revision advances and the lease is deleted. Otherwise `not_pending` or `revision_conflict`. |
| `READ` | none | Reconciles an orphan (pending attempt without a lease becomes `interrupted`/`expired`, revision advances) and returns the snapshot. |

Every write renews the 24 hour retention; a read without reconciliation does
not. Only these scripts change revision, so a stopped, expired or superseded
owner cannot publish: its next checkpoint or settlement is fenced.

## One attempt

1. `BEGIN` resolves replay before any provider configuration, database or budget work.
2. Missing provider configuration or a model outside
   `OPENROUTER_ALLOWED_MODELS` settles `interrupted`/`unavailable`. There is no
   mock fallback; `report_llm` keeps its separate offline report adapter.
3. The turn loads every published season's games once. A nightly update takes effect on the
   next turn. No database connection is held while the model works.
4. The model turns the message into a plan: which rows, which filters, what to add up. It
   sees the last five messages with their plans, so a follow-up can change one part. It
   never supplies a result. Code checks the plan and runs it. If the plan fails, matches
   nothing or leaves out a player or team the fan named, the model gets the reason and
   another try, three at most.
5. The model can also answer that the message needs no figures, that the data doesn't cover
   it, or that it needs one short question answered first. That question is the reply.
6. The writer gets the checked results, the current roster and, for opinions, a season
   summary. It puts figures in as tags such as `{a.points}`, and code replaces each tag with
   the checked value and its scope. A sentence with an unknown tag, a figure that isn't in
   the facts or the fan's own words, or an invented quote is dropped, and the writer gets
   one retry. If nothing usable is left, chat gives the checked figures on their own.
7. The whole reply is saved with `CHECKPOINT`, then sent as one `delta`.
8. Each provider call first reserves `ANALYST_CALL_RESERVATION_USD` against the
   monthly cutoff and settles in `finally`. Only a reported `usage.cost`
   lowers the charge; unknown, cancelled, malformed and usage-less calls keep
   the full reservation. The Redis ledger is an application cutoff, not a
   billing ceiling.
9. Bounds: `ANALYST_MAX_MODEL_CALLS` provider calls (6; planning and writing use at most 5),
   600 output tokens per call, 4,000 reply characters, and a generation deadline
   3 seconds inside `ANALYST_DEADLINE_SECONDS`.
10. Finalization has 5 seconds inside the lease to `SETTLE`.
    A lost acknowledgement yields `recovery`/`outcome_unknown`; the next
    read establishes the outcome.

Each attempt logs `conversation.turn` with its route (`found`, `ask`, `cannot`, `none` or
`failed`), calls, number of facts, corrections, timing and outcome. It never logs message
or reply text.

## What the checks cannot prove

The writer check covers figures, tags and quotes. It can't tell whether a plan measured what
the fan meant, or whether an opinion, cause or tactical claim is right. Those need
reviewed answers from the real model; scripted upstream fixtures prove only the protocol.

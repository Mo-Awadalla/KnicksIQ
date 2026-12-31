# KnicksIQ: bottom-up release plan

A fan should be able to ask for a fact, argue a take, challenge the evidence and pick up the same conversation after a reload. A completed stream is not the acceptance test. The answer has to address the request, use the right games and distinguish what happened from what we think.

## Premise and falsification

Premise: once the statistics are checked, better wording and another review pass are enough to make a basketball answer trustworthy. If so, varying instructions, lookup advice and review should move most misses between questions, and completed answers should rarely contain unsupported reasoning.

The paired development experiment contradicts that premise. On the same 20 two-turn conversations the original four variants all missed seven conversations. Four of those had an identical bad turn with **no provider call**. Across all five variants, 32 of the 34 conversations flagged for unsupported statements completed normally. Seven of 29 preferred answers in a separate blind comparison still contained unsupported explanations. These are historical diagnostics, not production estimates. Fix the earliest shared decision that makes a good answer impossible. If two fixes fail the same gate, write down their shared premise, predict a distinguishing observation and test it before making another change.

## Operating rules

- Work from a clean mainline baseline. Keep one implementation per responsibility. Migrate callers and remove superseded paths, rather than layering new judges, prompts, agents or parallel calculators on top.
- Change one behavior at a time. First specify its failure modes and write the failing end-to-end regression. Judge public behavior through the publisher, streamed chat, saved conversation, replay, browser and release commands. Save repeatable evidence with the source identity and inputs. Keep development diagnostics separate from release approval.
- Test classes of requests: substitute subjects, reverse operands, vary the window, paraphrase, interrupt and follow up. Never branch on a player, a benchmark ID or the wording of one failing example. No extra model call without measured benefit. Preserve privacy, existing budgets, thresholds, denominators and abstention behavior.
- No feature expansion or stack replacement. Do not deploy, change hosted grants, publish remote data, activate indexes, spend provider credit or approve evidence without the appropriate authorization.

## 0. Establish a baseline

Pin commit, source digest, archive and the existing question/rubric hashes. Keep a separate blind evaluation set out of development. Attribute each failure to the earliest known decision: source, interpretation, retrieval, calculation, reasoning, expression or delivery. Use unknown when evidence cannot distinguish causes. Observe route, evidence availability, provider calls, latency and outcome without logging fan text.

**Exit:** repeatable baseline, unchanged scoring inputs, and a distribution of failures rather than a list of anecdotes.

## 1. Publish trustworthy snapshots

One publisher stages and validates completed games, box scores, play coverage and league box scores. Activate them together using the restricted publisher, never the read-only API role. Check the same permissions and transaction in local PostgreSQL that the scheduled worker needs. Keep the prior generation when verification or activation fails. A replay of identical content is safe. Reconcile uncertain outcomes before retrying.

Separate process health, ability to serve the active archive and freshness. Compare the observed completed game set with the active snapshot; off-days are not lag. Surface the actual coverage date and distinguish missing games from unavailable plays or an unverified feed. Alert on publication failure or missed observation, even when readiness stays green.

**Exit:** prove initial publish, no-op replay, a new game, rejected regression, failed activation, recovery and chat readback against the intended version. Verify live catch-up separately.

## 2. Use one basketball truth

Build on the calculation plans in `app/stats`. Keep subject, metric, units, population, season/window, numerator and denominator where applicable, source and coverage together until rendering. Pin the snapshot for the turn. Select games before calculating. Compare unrounded operands and round only for display. Never substitute an appearance for a team game, a missing row for a verified absence, or an unavailable measure for zero.

**Exit:** exact, comparison, lookup and follow-up paths agree for the same population. Reversals, ties, unequal samples, missing data and cross-season changes are checked through HTTP.

## 3. Understand the whole question

Resolve the subject, request, measurement, scope, opinion or hypothetical, and what can be inherited from the last published answer before choosing a delivery path. A mixed question can require both a calculation and a judgment. Clarify only what is genuinely missing. A bounded interpreter can choose among supported operations; it never supplies values, subjects or populations. Retire competing route decisions as their responsibilities move.

**Exit:** equivalent wording keeps the same intent, reversals change the answer appropriately, a topic change discards stale scope, and challenges keep the right player, play, side and sample. Unpublished drafts do not become evidence.

## 4. Ground basketball judgment

Separate observations, derived findings, interpretations and recommendations. Supply relevant evidence and its limits before composition. Require support for factual premises; a count alone cannot establish defensive coverage, intent, health or causality. Still give a concrete basketball opinion when requested, making assumptions conditional. Keep numeric, quotation, identity and scope safeguards. A rejected sentence must not leave an unrelated stat line as the answer.

**Exit:** contrast supported and unsupported premises, follow-up challenges and partial evidence. Independently review unseen real-provider answers; no invented facts. Controlled drafts verify mechanics only.

## 5. Make answers readable

Lead with the answer. Present comparable values together, qualify the sample once, explain only the limitation that matters and avoid repeating earlier answers. Preserve exactness without asking a model to rewrite checked numbers. Keep the chat usable on narrow screens and with a keyboard, with honest archive coverage, loading, recovery and retry states.

**Exit:** inspect the built browser, restore the same answer after refresh, and check accessibility. Blind preference must improve without factual regressions.

## 6. Measure actual delivery

Separate cold start, readiness, exact archive answers and generated discussion. Measure time to first useful content and settlement; report per-path failures and latency under concurrent realistic conversations. Never use readiness traffic as archive performance or dilute failed chats with probes. Investigate measured bottlenecks before adding caches, retries or calls. Preserve the Redis owner, lease, checkpoint, cancellation and replay rules.

**Exit:** prove disconnect, dependency outage, retry, duplicate input, lost acknowledgement and reload without duplicate replies. At concurrency 10, p95 within 6 s for stat questions and for discussion, error rate <1%. Report cold starts separately.

## 7. Qualify one candidate

Use the [release checklist](release-checklist.md) and [evaluation rules](evaluation.md). Bind results to a clean commit, source digest, frozen evaluation archive, configuration and deployed model. Code certification does not freeze nightly live data. Keep all 120 approved and reviewed questions, including the original 50 semantic cases. Require 100% numerical, entity, scope, disposition and abstention accuracy, no unsupported facts, and at least 95% paraphrase and grounding. Verify service-disabled recovery separately.

Run all 80 fan conversations at least three times. Every run must complete and pass at least 19/20 in each of casual, passionate, statistical and judgment, with zero fabrications. No best-of selection. Require zero serious or critical accessibility findings, candidate CI, real-provider quality and costs, independent spending cap, hosted configuration, alerts, snapshot restoration and coordinated rollback proof. The owner's launch bar for unseen everyday questions, graded by two independent judges, is at least 95% of main answers right and no wrong stats. Report wrong side details separately; they do not decide launch. Report missing evidence as blocked, not failed behavior or implicit approval. With owner approval, invite 20–30 fans for an uncoached beta before public promotion.

**Exit:** signed evidence and a separate explicit deployment decision. A clean local run alone does not authorize release.

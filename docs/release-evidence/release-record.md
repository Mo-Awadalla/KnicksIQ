# Release evidence

Record: `2025-26-fan-chat-d3747df0`
Tested commit: `d3747df00225e9184302dc31fd4dfc4c2f8deba9`
Deployment gate: **BLOCKED**

Generated from release-record.json; this view is not approval evidence.

- missing evaluation hash
- evaluation: missing passing evidence for tested commit
- rollback_snapshot: missing passing evidence for tested commit
- evaluation_labels: missing owner approval bound to content
- launch: missing owner approval bound to content
- missing coordinated rollback targets

Agents verify every report against canonical evidence. The owner
approves the template, exceptions, and final content-hash-bound audit
summary. Reviewed flags do not establish approval; unresolved checks block release.

Render rebuilds the tested commit. Artifacts are not claimed identical to CI builds.
Rollback coordinates restoration of services, dataset activation and alias mappings;
not atomically. Stop promotion and alert the owner on any restoration failure.

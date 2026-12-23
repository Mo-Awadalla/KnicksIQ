# Release evidence

Record: `code-release-next`
Tested commit: `unverified`
Deployment gate: **BLOCKED**

Generated from release-record.json; this view is not approval evidence.

- missing exact tested Git commit
- missing evaluation hash
- evaluation: missing passing evidence for tested commit
- evaluation_services_disabled: missing passing evidence for tested commit
- fan_conversations: missing passing evidence for tested commit
- production_router_contracts: missing passing evidence for tested commit
- backend: missing passing evidence for tested commit
- frontend: missing passing evidence for tested commit
- migrations_loader: missing passing evidence for tested commit
- security: missing passing evidence for tested commit
- desktop_mobile_keyboard: missing passing evidence for tested commit
- accessibility: missing passing evidence for tested commit
- warm_load: missing passing evidence for tested commit
- conversation_protocol: missing passing evidence for tested commit
- rollback_snapshot: missing passing evidence for tested commit
- warm latency/concurrency/error gates not met
- accessibility: zero serious/critical findings required
- evaluation_labels: missing owner approval bound to content
- launch: missing owner approval bound to content
- missing coordinated rollback targets

This record certifies application code only. The nightly publisher validates and
activates season data separately. The evaluation archive is a frozen scoring input,
not the live archive. Unresolved checks block release.

Render rebuilds the tested commit. Artifacts are not claimed identical to CI builds.
Rollback restores the API and web deployments, not atomically. It never changes data.
Stop promotion and alert the owner on any restoration failure.

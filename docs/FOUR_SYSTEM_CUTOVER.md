# Four-System Operating Contract

## Operating model

The project has exactly four operational systems:

1. **Watchdog** — schedules production work, monitors workflow health, detects stalled or failed runs, and dispatches recovery.
2. **Production** — discovers sources, collects candidates, filters, classifies, validates, builds, and publishes DIRECT and PROXY rules automatically. New REJECT rules pass deterministic screening and require explicit user approval before publication.
3. **Storage Management** — owns the durable task queue, leases, checkpoints, and runtime incident state.
4. **Dashboard** — read-only visibility into system health, queue state, releases, and runtime exceptions.

## Human involvement

Human review is required for every new REJECT rule after deterministic secondary screening. Existing published REJECT rules remain preserved unless a separately verified lifecycle decision authorizes removal. DIRECT and PROXY candidates continue through automated evidence, syntax, provenance, duplicate, scope, conflict, freshness, and publication-integrity checks.

Human attention is also required for automation runtime exceptions that cannot be safely recovered, including stalled tasks, repeated workflow failures, queue/CAS corruption, expired or conflicting leases, failed output verification, and failed publication.

The REJECT recheck queue is an automated deterministic re-evaluation queue; it is not itself an approval ledger. The approval ledger is a separate read-only production input.

## Queue state

The repository JSON queue is the authoritative durable task state. Historical tasks and terminal outcomes are retained as audit history; they are not replayed as active work. New work is created only by the current Watchdog/Production flow and persisted by Storage Management through Contents API SHA-CAS with read-after-write verification.

The old Issue-comment queue backend and its index are retired. GitHub Issues are not used as the durable task queue.

## Write boundaries

- `modules/uu.conf` is user-owned and read-only to automation.
- Modules and their scripts are not production write targets.
- Production publishes only the explicitly allowlisted `rulesets/**` outputs and release metadata.
- Storage Management owns queue, lease, checkpoint, and incident persistence.
- Dashboard has no write authority.

## Acceptance

The system is not considered fully healthy merely because workflows start. Acceptance requires successful unattended discovery-to-publication runs for eligible DIRECT/PROXY candidates, deterministic REJECT screening followed by explicit approval for new REJECT publication, verified queue transitions, lease recovery, bounded retries, post-publication verification, and automatic recovery from runtime failures. Human attention is reserved for REJECT approval and exceptions the automation cannot safely resolve.

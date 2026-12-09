# Service Centre Queue & Token Manager

A zero-dependency Python prototype for managing walk-in visitor tokens, priority queues, service counters, and waiting-time analytics at a public service centre.

## Core Capabilities

1. **Unique Token Generation & Arrival Tracking**: Auto-generates unique prefixed tokens (`PAS-001`, `LIC-001`, ...) and records service category, priority, and arrival timestamp. Rejects duplicate custom token IDs.
2. **Per-Service Priority Queues with Configurable Rules**: Maintains separate queues per service category, ordered by configurable priority weights (`STANDARD`, `SENIOR_OR_DISABLED`, `PRIORITY`, `EMERGENCY`), optional anti-starvation aging (`aging_seconds`), and deterministic FIFO tie-breaking (`arrival_time`, `sequence_number`).
3. **Counter Calling & Service Completion**: Calls the next eligible token across a counter's supported services, prevents calling onto busy/closed counters, and records completion timestamps.
4. **Waiting Time & Queue Length Reporting**: Computes queue length (overall and by priority), active counters, average wait time, average service duration, and longest current wait per service category.

## Edge Cases Handled

- **Priority visitor arrives while queue exists**: Jumps ahead of lower-priority waiting visitors in call order without interrupting any token currently in service.
- **Duplicate token**: Explicit `DuplicateTokenError` on duplicate token IDs; auto-generator skips already-used IDs.
- **No waiting visitors**: `call_next` / `call_next_for_service` return `None` cleanly.
- **Service category has no counter**: Raises `NoCounterAvailableError` when issuing or calling for a service with zero open counters, and flags unserved services in `overall_summary()` / `unserved_services()`.

## Usage

Start the interactive web console (opens at `http://127.0.0.1:8765`):
```bash
python3 -m queue_manager.web
```

Run unit tests:
```bash
python3 -m unittest discover -s tests -v
```

Run the scripted demo (demonstrates normal workflow + all edge cases):
```bash
python3 -m queue_manager.cli --demo
```

Run the interactive operator CLI:
```bash
python3 -m queue_manager.cli
```

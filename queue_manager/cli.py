"""Interactive CLI and deterministic demo for the Service Centre Queue Manager."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from typing import Optional

from .manager import QueueManager
from .models import (
    DuplicateTokenError,
    NoCounterAvailableError,
    Priority,
    QueueManagerError,
)


def format_duration(seconds: Optional[float]) -> str:
    """Format seconds into a readable mm:ss or human string."""
    if seconds is None:
        return "N/A"
    total = int(round(seconds))
    mins, secs = divmod(total, 60)
    hours, mins = divmod(mins, 60)
    if hours > 0:
        return f"{hours}h {mins:02d}m {secs:02d}s"
    return f"{mins}m {secs:02d}s"


def print_board(manager: QueueManager, now: Optional[datetime] = None) -> None:
    """Display active counters and waiting queues to keep visitors informed."""
    print("\n=== SERVICE CENTRE DISPLAY BOARD ===")
    print("Counters:")
    for counter in manager.list_counters():
        state = "OPEN" if counter.is_open else "CLOSED"
        serving = counter.current_token_id or "Idle"
        services = ", ".join(sorted(counter.supported_services)) or "None"
        print(f"  - {counter.counter_id} ({counter.name}) [{state}] | Services: {services} | Serving: {serving}")

    print("\nWaiting Queues (in call order):")
    for svc in manager.list_services():
        queue = manager.get_queue(svc.code, now=now)
        if not queue:
            print(f"  - {svc.code} ({svc.name}): [Empty]")
        else:
            items = ", ".join(
                f"{t.token_id}({t.priority.name})" for t in queue
            )
            print(f"  - {svc.code} ({svc.name}) [{len(queue)} waiting]: {items}")


def print_report(manager: QueueManager, now: Optional[datetime] = None) -> None:
    """Print average waiting time and queue length per service category."""
    reports = manager.report_by_service(now=now)
    summary = manager.overall_summary(now=now)

    print("\n=== SERVICE METRICS REPORT ===")
    header = (
        f"{'Service':<10} {'Name':<22} {'Queue':>5} {'Active':>6} "
        f"{'Done':>5} {'Counters':>8} {'Avg Wait':>10} {'Avg Svc':>10}"
    )
    print(header)
    print("-" * len(header))
    for r in reports.values():
        print(
            f"{r.service_code:<10} {r.service_name[:22]:<22} "
            f"{r.queue_length:>5} {r.in_service_count:>6} "
            f"{r.completed_count:>5} {r.active_counters:>8} "
            f"{format_duration(r.average_wait_seconds):>10} "
            f"{format_duration(r.average_service_seconds):>10}"
        )

    print("-" * len(header))
    print(
        f"Total Issued: {summary['total_tokens_issued']} | "
        f"Waiting: {summary['total_waiting']} | "
        f"In Service: {summary['total_in_service']} | "
        f"Completed: {summary['total_completed']} | "
        f"Overall Avg Wait: {format_duration(summary['average_wait_seconds'])}"
    )
    if summary["unserved_services"]:
        print(f"WARNING - Services with no open counter: {', '.join(summary['unserved_services'])}")


def run_demo() -> None:
    """Run a deterministic scenario covering all core features and edge cases."""
    base = datetime(2026, 12, 9, 9, 0, 0, tzinfo=timezone.utc)
    now = [base]
    manager = QueueManager(clock=lambda: now[0])

    print("1. Setting up service categories and counters...")
    manager.register_service("PASS", "Passport & ID", prefix="PAS")
    manager.register_service("LIC", "Driver Licensing", prefix="LIC")
    manager.register_service("BEN", "Benefits Desk", prefix="BEN")

    manager.add_counter("C1", "Counter 1", ["PASS"])
    manager.add_counter("C2", "Counter 2", ["LIC"])
    # Note: BEN intentionally has no counter yet.

    print("\n2. Edge Case - Service category has no counter (BEN):")
    try:
        manager.issue_token("BEN", visitor_name="Samira")
    except NoCounterAvailableError as exc:
        print(f"   Handled gracefully: {exc}")

    print("\n3. Issuing standard tokens for PASS while queue builds:")
    t1 = manager.issue_token("PASS", Priority.STANDARD, "Alice", arrival_time=base)
    t2 = manager.issue_token("PASS", Priority.STANDARD, "Bob", arrival_time=base + timedelta(minutes=2))
    print(f"   Issued: {t1.token_id} (Alice), {t2.token_id} (Bob)")

    print("\n4. Edge Case - Duplicate token ID rejected:")
    try:
        manager.issue_token("PASS", Priority.STANDARD, "Eve", custom_token_id=t1.token_id)
    except DuplicateTokenError as exc:
        print(f"   Handled gracefully: {exc}")

    print("\n5. Calling first token (PAS-001) to Counter C1 at 09:05...")
    now[0] = base + timedelta(minutes=5)
    called_1 = manager.call_next("C1")
    print(f"   Called: {called_1.token_id} ({called_1.visitor_name}), waited {format_duration(called_1.wait_seconds)}")

    print("\n6. Edge Case - Priority visitor arrives while queue exists:")
    t3 = manager.issue_token(
        "PASS", Priority.PRIORITY, "Dr. Rao", arrival_time=base + timedelta(minutes=6)
    )
    print(f"   Issued priority token: {t3.token_id} ({t3.visitor_name})")
    print_board(manager, now=base + timedelta(minutes=6))

    print("\n7. Completing PAS-001 at 09:09 and calling next eligible token:")
    now[0] = base + timedelta(minutes=9)
    manager.complete_service(counter_id="C1")
    called_2 = manager.call_next("C1")
    print(
        f"   Next called at C1: {called_2.token_id} ({called_2.visitor_name}) "
        f"[jumped ahead of {t2.token_id}], waited {format_duration(called_2.wait_seconds)}"
    )

    now[0] = base + timedelta(minutes=12)
    manager.complete_service(counter_id="C1")
    called_3 = manager.call_next("C1")
    print(f"   Next called at C1: {called_3.token_id} ({called_3.visitor_name}), waited {format_duration(called_3.wait_seconds)}")
    now[0] = base + timedelta(minutes=15)
    manager.complete_service(counter_id="C1")

    print("\n8. Edge Case - No waiting visitors at C1 or C2:")
    empty_call = manager.call_next("C2")
    print(f"   Calling C2 when LIC queue is empty -> {empty_call} (No waiting visitors)")

    print_report(manager, now=now[0])


def _prompt_priority() -> Priority:
    print("Priority: [1] STANDARD  [2] SENIOR_OR_DISABLED  [3] PRIORITY  [4] EMERGENCY")
    raw = input("Select priority (default 1): ").strip() or "1"
    mapping = {
        "1": Priority.STANDARD,
        "2": Priority.SENIOR_OR_DISABLED,
        "3": Priority.PRIORITY,
        "4": Priority.EMERGENCY,
    }
    if raw not in mapping:
        raise ValueError("Invalid priority selection.")
    return mapping[raw]


def run_interactive() -> None:
    """Run an interactive menu-driven CLI session."""
    manager = QueueManager()
    manager.register_service("PASS", "Passport & ID", prefix="PAS")
    manager.register_service("LIC", "Driver Licensing", prefix="LIC")
    manager.register_service("TAX", "Tax & Permits", prefix="TAX")
    manager.add_counter("C1", "Counter 1", ["PASS"])
    manager.add_counter("C2", "Counter 2", ["LIC", "TAX"])

    menu = (
        "\n--- Service Centre Queue Manager ---\n"
        "1. Issue new token\n"
        "2. Call next eligible token to counter\n"
        "3. Complete service at counter\n"
        "4. Show display board (counters & queues)\n"
        "5. Show service metrics report\n"
        "6. Register service / add counter / toggle counter\n"
        "0. Exit\n"
    )

    while True:
        print(menu)
        choice = input("Choose an option: ").strip()
        try:
            if choice == "1":
                svcs = ", ".join(s.code for s in manager.list_services())
                svc = input(f"Service code ({svcs}): ").strip()
                priority = _prompt_priority()
                name = input("Visitor name (optional): ").strip() or None
                token = manager.issue_token(svc, priority=priority, visitor_name=name)
                print(
                    f"Issued token {token.token_id} for {token.service_code} "
                    f"[{token.priority.name}] at {token.arrival_time.isoformat()}"
                )
            elif choice == "2":
                cid = input("Counter ID (e.g., C1): ").strip()
                token = manager.call_next(cid)
                if token is None:
                    print("No waiting visitors for this counter's services.")
                else:
                    print(
                        f"Counter {cid.upper()} calling token {token.token_id} "
                        f"({token.priority.name}, wait {format_duration(token.wait_seconds)})."
                    )
            elif choice == "3":
                cid = input("Counter ID to complete: ").strip()
                token = manager.complete_service(counter_id=cid)
                print(
                    f"Completed {token.token_id} at {cid.upper()} "
                    f"(service time: {format_duration(token.service_seconds)})."
                )
            elif choice == "4":
                print_board(manager)
            elif choice == "5":
                print_report(manager)
            elif choice == "6":
                sub = input("[S]ervice, [A]dd counter, or [T]oggle counter open/closed? ").strip().upper()
                if sub == "S":
                    code = input("Service code: ").strip()
                    name = input("Service name: ").strip()
                    prefix = input("Token prefix (optional): ").strip() or None
                    svc = manager.register_service(code, name, prefix=prefix)
                    print(f"Registered service {svc.code} ({svc.name}).")
                elif sub == "A":
                    cid = input("Counter ID: ").strip()
                    cname = input("Counter name: ").strip()
                    svcs_raw = input("Supported service codes (comma-separated): ").strip()
                    svcs = [s.strip() for s in svcs_raw.split(",") if s.strip()]
                    c = manager.add_counter(cid, cname, svcs)
                    print(f"Added counter {c.counter_id} serving {', '.join(sorted(c.supported_services))}.")
                elif sub == "T":
                    cid = input("Counter ID: ").strip()
                    state = input("Open? (y/n): ").strip().lower() == "y"
                    c = manager.set_counter_open(cid, state)
                    print(f"Counter {c.counter_id} is now {'OPEN' if c.is_open else 'CLOSED'}.")
                else:
                    print("Unknown sub-option.")
            elif choice == "0":
                print("Goodbye.")
                break
            else:
                print("Invalid option.")
        except (QueueManagerError, ValueError, KeyError) as exc:
            print(f"Error: {exc}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Service Centre Queue and Token Manager")
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Run a non-interactive demo covering core flows and edge cases.",
    )
    args = parser.parse_args()
    if args.demo:
        run_demo()
    else:
        run_interactive()


if __name__ == "__main__":
    main()

"""Unit tests for the Service Centre Queue and Token Manager."""

from datetime import datetime, timedelta, timezone
import unittest

from queue_manager import (
    CounterBusyError,
    DuplicateTokenError,
    InvalidTokenStateError,
    NoCounterAvailableError,
    Priority,
    QueueManager,
    TokenStatus,
    UnknownServiceError,
)


class FakeClock:
    """Controllable clock for deterministic queue timing tests."""

    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: int) -> datetime:
        self.now = self.now + timedelta(seconds=seconds)
        return self.now


class TestQueueManager(unittest.TestCase):
    def setUp(self) -> None:
        self.start = datetime(2026, 12, 9, 9, 0, 0, tzinfo=timezone.utc)
        self.clock = FakeClock(self.start)
        self.qm = QueueManager(clock=self.clock)
        self.qm.register_service("PASS", "Passport & ID", prefix="PAS")
        self.qm.register_service("LIC", "Driver Licensing", prefix="LIC")
        self.qm.add_counter("C1", "Counter 1", ["PASS"])
        self.qm.add_counter("C2", "Counter 2", ["LIC"])

    def test_unique_token_generation_and_arrival_time(self) -> None:
        t1 = self.qm.issue_token("PASS", visitor_name="Alice")
        self.clock.advance(45)
        t2 = self.qm.issue_token("PASS", visitor_name="Bob")
        t3 = self.qm.issue_token("LIC", visitor_name="Cara")

        self.assertEqual(t1.token_id, "PAS-001")
        self.assertEqual(t2.token_id, "PAS-002")
        self.assertEqual(t3.token_id, "LIC-001")
        self.assertEqual(t1.arrival_time, self.start)
        self.assertEqual(t2.arrival_time, self.start + timedelta(seconds=45))
        self.assertEqual(t1.status, TokenStatus.WAITING)

    def test_separate_queues_and_multi_service_counter(self) -> None:
        self.qm.register_service("TAX", "Tax Permits", prefix="TAX")
        self.qm.add_counter("C3", "Express Desk", ["PASS", "TAX"])

        t_pass = self.qm.issue_token("PASS", Priority.STANDARD)
        self.clock.advance(10)
        t_tax = self.qm.issue_token("TAX", Priority.PRIORITY)

        self.assertEqual([t.token_id for t in self.qm.get_queue("PASS")], [t_pass.token_id])
        self.assertEqual([t.token_id for t in self.qm.get_queue("TAX")], [t_tax.token_id])

        # Multi-service counter C3 should pull highest-priority token across PASS & TAX
        self.clock.advance(20)
        called = self.qm.call_next("C3")
        self.assertIsNotNone(called)
        self.assertEqual(called.token_id, t_tax.token_id)

    def test_priority_visitor_arrives_while_queue_exists(self) -> None:
        t1 = self.qm.issue_token("PASS", Priority.STANDARD, "Standard 1")
        self.clock.advance(30)
        t2 = self.qm.issue_token("PASS", Priority.STANDARD, "Standard 2")
        self.clock.advance(30)

        # Call t1 so someone is currently in service
        serving = self.qm.call_next("C1")
        self.assertEqual(serving.token_id, t1.token_id)

        # Priority visitor arrives while t2 is still waiting; should not interrupt t1
        self.clock.advance(15)
        t_prio = self.qm.issue_token("PASS", Priority.PRIORITY, "Priority Visitor")
        self.clock.advance(5)
        t_emerg = self.qm.issue_token("PASS", Priority.EMERGENCY, "Emergency Visitor")

        queue_order = [t.token_id for t in self.qm.get_queue("PASS")]
        self.assertEqual(queue_order, [t_emerg.token_id, t_prio.token_id, t2.token_id])
        self.assertEqual(self.qm.get_token(t1.token_id).status, TokenStatus.CALLED)

        # Complete t1 and verify emergency is called before priority, then standard
        self.clock.advance(60)
        self.qm.complete_service(counter_id="C1")
        self.assertEqual(self.qm.call_next("C1").token_id, t_emerg.token_id)
        self.qm.complete_service(counter_id="C1")
        self.assertEqual(self.qm.call_next("C1").token_id, t_prio.token_id)
        self.qm.complete_service(counter_id="C1")
        self.assertEqual(self.qm.call_next("C1").token_id, t2.token_id)

    def test_custom_priority_rules_and_aging_prevent_starvation(self) -> None:
        self.qm.register_service(
            "AGED",
            "Aged Queue",
            prefix="AGD",
            priority_weights={Priority.STANDARD: 10, Priority.PRIORITY: 25},
            aging_seconds=60.0,
        )
        self.qm.add_counter("C4", "Counter 4", ["AGED"])

        t_std = self.qm.issue_token("AGED", Priority.STANDARD, "Long Waiter")
        # After 1000 seconds, standard gains +16 boost (10 + 16 = 26 > 25)
        self.clock.advance(1000)
        t_prio = self.qm.issue_token("AGED", Priority.PRIORITY, "Fresh Priority")

        next_up = self.qm.peek_next("AGED")
        self.assertIsNotNone(next_up)
        self.assertEqual(next_up.token_id, t_std.token_id)
        self.assertNotEqual(t_std.token_id, t_prio.token_id)

    def test_duplicate_token_rejected_and_auto_generator_skips_used(self) -> None:
        self.qm.issue_token("PASS", custom_token_id="PAS-001")
        with self.assertRaises(DuplicateTokenError):
            self.qm.issue_token("PASS", custom_token_id="pas-001")

        # Auto-generated token must skip PAS-001 and emit PAS-002
        next_auto = self.qm.issue_token("PASS")
        self.assertEqual(next_auto.token_id, "PAS-002")

    def test_no_waiting_visitors_returns_none(self) -> None:
        self.assertIsNone(self.qm.call_next("C1"))
        self.assertIsNone(self.qm.call_next_for_service("LIC"))
        self.assertIsNone(self.qm.peek_next("PASS"))

    def test_service_category_has_no_counter(self) -> None:
        self.qm.register_service("BEN", "Benefits Desk", prefix="BEN")
        self.assertEqual([s.code for s in self.qm.unserved_services()], ["BEN"])

        with self.assertRaises(NoCounterAvailableError):
            self.qm.issue_token("BEN")

        with self.assertRaises(NoCounterAvailableError):
            self.qm.call_next_for_service("BEN")

        # Unknown service also raises cleanly
        with self.assertRaises(UnknownServiceError):
            self.qm.issue_token("UNKNOWN")

        # Closing all counters for PASS blocks new calls/issuance
        self.qm.set_counter_open("C1", False)
        with self.assertRaises(NoCounterAvailableError):
            self.qm.call_next("C1")
        with self.assertRaises(NoCounterAvailableError):
            self.qm.issue_token("PASS")

    def test_counter_busy_and_invalid_completion_guards(self) -> None:
        t1 = self.qm.issue_token("PASS")
        self.qm.issue_token("PASS")
        self.qm.call_next("C1")

        with self.assertRaises(CounterBusyError):
            self.qm.call_next("C1")

        # Cannot close a busy counter
        with self.assertRaises(CounterBusyError):
            self.qm.set_counter_open("C1", False)

        # Complete by counter_id
        self.clock.advance(120)
        done = self.qm.complete_service(counter_id="C1")
        self.assertEqual(done.token_id, t1.token_id)
        self.assertEqual(done.status, TokenStatus.COMPLETED)

        # Cannot complete again
        with self.assertRaises(InvalidTokenStateError):
            self.qm.complete_service(token_id=t1.token_id)

    def test_report_average_waiting_time_and_queue_length_by_service(self) -> None:
        # PASS: 2 served (waits: 60s and 180s -> avg 120s), 1 still waiting
        self.qm.issue_token("PASS", Priority.STANDARD)  # t=0
        self.qm.issue_token("PASS", Priority.STANDARD)  # t=0
        self.qm.issue_token("PASS", Priority.PRIORITY)  # t=0

        # Call priority token first at t=60s (wait=60s), complete at t=150s (svc=90s)
        self.clock.advance(60)
        self.qm.call_next("C1")
        self.clock.advance(90)
        self.qm.complete_service(counter_id="C1")

        # Call second token at t=180s (wait=180s), keep in service
        self.clock.advance(30)
        self.qm.call_next("C1")

        # LIC: 1 waiting, 0 served
        self.qm.issue_token("LIC", Priority.STANDARD)

        reports = self.qm.report_by_service()
        pass_report = reports["PASS"]
        lic_report = reports["LIC"]

        self.assertEqual(pass_report.queue_length, 1)
        self.assertEqual(pass_report.in_service_count, 1)
        self.assertEqual(pass_report.completed_count, 1)
        self.assertEqual(pass_report.called_count, 2)
        self.assertAlmostEqual(pass_report.average_wait_seconds, 120.0)
        self.assertAlmostEqual(pass_report.average_service_seconds, 90.0)
        self.assertAlmostEqual(pass_report.current_max_wait_seconds, 180.0)

        self.assertEqual(lic_report.queue_length, 1)
        self.assertEqual(lic_report.called_count, 0)
        self.assertIsNone(lic_report.average_wait_seconds)

        summary = self.qm.overall_summary()
        self.assertEqual(summary["total_tokens_issued"], 4)
        self.assertEqual(summary["total_waiting"], 2)
        self.assertEqual(summary["total_in_service"], 1)
        self.assertEqual(summary["total_completed"], 1)


if __name__ == "__main__":
    unittest.main()

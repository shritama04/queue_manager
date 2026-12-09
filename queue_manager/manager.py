"""Core Queue and Token Manager engine for a public service centre."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from .models import (
    Counter,
    CounterBusyError,
    CounterNotFoundError,
    DuplicateTokenError,
    InvalidTokenStateError,
    NoCounterAvailableError,
    Priority,
    ServiceCategory,
    ServiceReport,
    Token,
    TokenStatus,
    UnknownServiceError,
)


def _default_clock() -> datetime:
    return datetime.now(timezone.utc)


class QueueManager:
    """Manages token generation, priority queues, counters, and wait-time reporting."""

    def __init__(
        self,
        clock: Callable[[], datetime] = _default_clock,
        require_active_counter_on_issue: bool = True,
    ) -> None:
        self._clock = clock
        self._require_active_counter_on_issue = require_active_counter_on_issue
        self._services: Dict[str, ServiceCategory] = {}
        self._counters: Dict[str, Counter] = {}
        self._tokens: Dict[str, Token] = {}
        self._queues: Dict[str, List[Token]] = {}
        self._prefix_counters: Dict[str, int] = {}
        self._sequence: int = 0

    def register_service(
        self,
        code: str,
        name: str,
        prefix: Optional[str] = None,
        priority_weights: Optional[Dict[Priority, int]] = None,
        aging_seconds: Optional[float] = None,
    ) -> ServiceCategory:
        """Register or update a service category and its priority rules."""
        normalized_code = code.strip().upper()
        if not normalized_code:
            raise ValueError("Service code must not be empty.")
        token_prefix = (prefix or normalized_code[:3]).strip().upper()
        category = ServiceCategory(
            code=normalized_code,
            name=name.strip(),
            prefix=token_prefix,
            priority_weights=dict(priority_weights or {}),
            aging_seconds=aging_seconds,
        )
        self._services[normalized_code] = category
        self._queues.setdefault(normalized_code, [])
        self._prefix_counters.setdefault(token_prefix, 0)
        return category

    def add_counter(
        self,
        counter_id: str,
        name: str,
        supported_services: Iterable[str],
        is_open: bool = True,
    ) -> Counter:
        """Register a service counter and assign the service categories it handles."""
        normalized_id = counter_id.strip().upper()
        if not normalized_id:
            raise ValueError("Counter ID must not be empty.")
        services = {s.strip().upper() for s in supported_services}
        for svc in services:
            if svc not in self._services:
                raise UnknownServiceError(f"Unknown service category '{svc}'.")
        counter = Counter(
            counter_id=normalized_id,
            name=name.strip(),
            supported_services=services,
            is_open=is_open,
        )
        self._counters[normalized_id] = counter
        return counter

    def set_counter_open(self, counter_id: str, is_open: bool) -> Counter:
        """Open or close an existing counter."""
        counter = self._get_counter(counter_id)
        if not is_open and counter.current_token_id is not None:
            raise CounterBusyError(
                f"Counter '{counter.counter_id}' is currently serving token '{counter.current_token_id}'."
            )
        counter.is_open = is_open
        return counter

    def open_counters_for_service(self, service_code: str) -> List[Counter]:
        """Return all open counters configured to serve the given service category."""
        code = self._normalize_service_code(service_code)
        return [
            c
            for c in self._counters.values()
            if c.is_open and code in c.supported_services
        ]

    def issue_token(
        self,
        service_code: str,
        priority: Priority = Priority.STANDARD,
        visitor_name: Optional[str] = None,
        arrival_time: Optional[datetime] = None,
        custom_token_id: Optional[str] = None,
    ) -> Token:
        """Generate a unique token and place the visitor in the service queue."""
        code = self._normalize_service_code(service_code)
        service = self._services[code]

        if self._require_active_counter_on_issue and not self.open_counters_for_service(code):
            raise NoCounterAvailableError(
                f"Service '{code}' ({service.name}) currently has no active counter."
            )

        if custom_token_id is not None:
            token_id = custom_token_id.strip().upper()
            if not token_id:
                raise ValueError("Token ID must not be empty.")
            if token_id in self._tokens:
                raise DuplicateTokenError(f"Token '{token_id}' already exists.")
        else:
            token_id = self._next_unique_token_id(service.prefix)

        self._sequence += 1
        timestamp = arrival_time or self._clock()
        token = Token(
            token_id=token_id,
            service_code=code,
            priority=priority,
            arrival_time=timestamp,
            sequence_number=self._sequence,
            visitor_name=visitor_name.strip() if visitor_name else None,
        )
        self._tokens[token_id] = token
        self._queues[code].append(token)
        return token

    def get_queue(
        self, service_code: str, now: Optional[datetime] = None
    ) -> List[Token]:
        """Return waiting tokens for a service in eligibility order."""
        code = self._normalize_service_code(service_code)
        current_time = now or self._clock()
        return sorted(
            self._queues[code],
            key=lambda tok: self._sort_key(tok, current_time),
        )

    def peek_next(
        self, service_code: str, now: Optional[datetime] = None
    ) -> Optional[Token]:
        """Inspect the next eligible token for a service without calling it."""
        ordered = self.get_queue(service_code, now=now)
        return ordered[0] if ordered else None

    def call_next(
        self, counter_id: str, now: Optional[datetime] = None
    ) -> Optional[Token]:
        """Call the next eligible waiting token to the specified counter."""
        counter = self._get_counter(counter_id)
        if not counter.is_open:
            raise NoCounterAvailableError(
                f"Counter '{counter.counter_id}' is closed."
            )
        if counter.current_token_id is not None:
            raise CounterBusyError(
                f"Counter '{counter.counter_id}' is already serving '{counter.current_token_id}'."
            )
        if not counter.supported_services:
            raise NoCounterAvailableError(
                f"Counter '{counter.counter_id}' has no assigned service categories."
            )

        current_time = now or self._clock()
        candidates: List[Token] = []
        for svc_code in counter.supported_services:
            candidates.extend(self._queues.get(svc_code, []))

        if not candidates:
            return None

        next_token = min(candidates, key=lambda tok: self._sort_key(tok, current_time))
        self._queues[next_token.service_code].remove(next_token)
        next_token.status = TokenStatus.CALLED
        next_token.assigned_counter_id = counter.counter_id
        next_token.called_time = current_time
        counter.current_token_id = next_token.token_id
        return next_token

    def call_next_for_service(
        self, service_code: str, now: Optional[datetime] = None
    ) -> Optional[Token]:
        """Call the next token for a service onto an available open counter."""
        code = self._normalize_service_code(service_code)
        open_counters = self.open_counters_for_service(code)
        if not open_counters:
            raise NoCounterAvailableError(
                f"Service '{code}' has no active counter."
            )
        free_counters = [c for c in open_counters if c.current_token_id is None]
        if not free_counters:
            raise CounterBusyError(
                f"All open counters for service '{code}' are currently busy."
            )

        current_time = now or self._clock()
        waiting = self.get_queue(code, now=current_time)
        if not waiting:
            return None

        target_counter = free_counters[0]
        next_token = waiting[0]
        self._queues[code].remove(next_token)
        next_token.status = TokenStatus.CALLED
        next_token.assigned_counter_id = target_counter.counter_id
        next_token.called_time = current_time
        target_counter.current_token_id = next_token.token_id
        return next_token

    def complete_service(
        self,
        counter_id: Optional[str] = None,
        token_id: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> Token:
        """Record completion of an in-service token and free its counter."""
        if counter_id is None and token_id is None:
            raise ValueError("Provide either counter_id or token_id.")

        if counter_id is not None:
            counter = self._get_counter(counter_id)
            if counter.current_token_id is None:
                raise InvalidTokenStateError(
                    f"Counter '{counter.counter_id}' is not currently serving any token."
                )
            resolved_token_id = counter.current_token_id
            if token_id is not None and token_id.strip().upper() != resolved_token_id:
                raise InvalidTokenStateError(
                    f"Counter '{counter.counter_id}' is serving '{resolved_token_id}', not '{token_id}'."
                )
        else:
            resolved_token_id = token_id.strip().upper()  # type: ignore[union-attr]

        token = self.get_token(resolved_token_id)
        if token.status != TokenStatus.CALLED:
            raise InvalidTokenStateError(
                f"Token '{token.token_id}' cannot be completed from status '{token.status.value}'."
            )

        token.status = TokenStatus.COMPLETED
        token.completed_time = now or self._clock()
        if token.assigned_counter_id:
            assigned_counter = self._counters.get(token.assigned_counter_id)
            if assigned_counter and assigned_counter.current_token_id == token.token_id:
                assigned_counter.current_token_id = None
        return token

    def cancel_token(self, token_id: str) -> Token:
        """Cancel a waiting token and remove it from its queue."""
        token = self.get_token(token_id)
        if token.status != TokenStatus.WAITING:
            raise InvalidTokenStateError(
                f"Only waiting tokens can be cancelled (status is '{token.status.value}')."
            )
        self._queues[token.service_code].remove(token)
        token.status = TokenStatus.CANCELLED
        return token

    def get_token(self, token_id: str) -> Token:
        """Retrieve a token by ID."""
        normalized = token_id.strip().upper()
        token = self._tokens.get(normalized)
        if token is None:
            raise KeyError(f"Token '{normalized}' not found.")
        return token

    def list_services(self) -> List[ServiceCategory]:
        """Return all registered service categories."""
        return list(self._services.values())

    def list_counters(self) -> List[Counter]:
        """Return all registered counters."""
        return list(self._counters.values())

    def unserved_services(self) -> List[ServiceCategory]:
        """Return services that currently have zero open counters."""
        return [
            svc
            for code, svc in self._services.items()
            if not self.open_counters_for_service(code)
        ]

    def report_by_service(
        self, now: Optional[datetime] = None
    ) -> Dict[str, ServiceReport]:
        """Compute queue length and waiting-time metrics for every service category."""
        current_time = now or self._clock()
        reports: Dict[str, ServiceReport] = {}

        for code, service in self._services.items():
            svc_tokens = [t for t in self._tokens.values() if t.service_code == code]
            waiting = self._queues[code]
            waiting_by_priority = {p: 0 for p in Priority}
            for tok in waiting:
                waiting_by_priority[tok.priority] += 1

            in_service = [t for t in svc_tokens if t.status == TokenStatus.CALLED]
            completed = [t for t in svc_tokens if t.status == TokenStatus.COMPLETED]
            called_or_completed = [
                t for t in svc_tokens if t.wait_seconds is not None
            ]

            avg_wait = (
                sum(t.wait_seconds for t in called_or_completed if t.wait_seconds is not None)
                / len(called_or_completed)
                if called_or_completed
                else None
            )
            service_durations = [
                t.service_seconds for t in completed if t.service_seconds is not None
            ]
            avg_service = (
                sum(service_durations) / len(service_durations)
                if service_durations
                else None
            )
            max_current_wait = (
                max(
                    max(0.0, (current_time - t.arrival_time).total_seconds())
                    for t in waiting
                )
                if waiting
                else None
            )

            reports[code] = ServiceReport(
                service_code=code,
                service_name=service.name,
                queue_length=len(waiting),
                waiting_by_priority=waiting_by_priority,
                in_service_count=len(in_service),
                completed_count=len(completed),
                called_count=len(called_or_completed),
                active_counters=len(self.open_counters_for_service(code)),
                average_wait_seconds=avg_wait,
                average_service_seconds=avg_service,
                current_max_wait_seconds=max_current_wait,
            )

        return reports

    def overall_summary(self, now: Optional[datetime] = None) -> Dict[str, object]:
        """Compute service-centre-wide summary metrics."""
        reports = self.report_by_service(now=now)
        all_called = [
            t.wait_seconds for t in self._tokens.values() if t.wait_seconds is not None
        ]
        return {
            "total_tokens_issued": len(self._tokens),
            "total_waiting": sum(r.queue_length for r in reports.values()),
            "total_in_service": sum(r.in_service_count for r in reports.values()),
            "total_completed": sum(r.completed_count for r in reports.values()),
            "average_wait_seconds": (
                sum(all_called) / len(all_called) if all_called else None
            ),
            "unserved_services": [s.code for s in self.unserved_services()],
        }

    def _normalize_service_code(self, service_code: str) -> str:
        code = service_code.strip().upper()
        if code not in self._services:
            raise UnknownServiceError(f"Unknown service category '{code}'.")
        return code

    def _get_counter(self, counter_id: str) -> Counter:
        normalized = counter_id.strip().upper()
        counter = self._counters.get(normalized)
        if counter is None:
            raise CounterNotFoundError(f"Counter '{normalized}' not found.")
        return counter

    def _next_unique_token_id(self, prefix: str) -> str:
        num = self._prefix_counters.get(prefix, 0) + 1
        while True:
            candidate = f"{prefix}-{num:03d}"
            if candidate not in self._tokens:
                self._prefix_counters[prefix] = num
                return candidate
            num += 1

    def _sort_key(
        self, token: Token, current_time: datetime
    ) -> Tuple[int, datetime, int]:
        service = self._services[token.service_code]
        waited = max(0.0, (current_time - token.arrival_time).total_seconds())
        eff_priority = service.effective_priority(token.priority, waited)
        return (-eff_priority, token.arrival_time, token.sequence_number)

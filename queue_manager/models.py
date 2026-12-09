"""Domain models, configuration types, and exceptions for the Service Centre Queue Manager."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum, IntEnum
from typing import Dict, Optional, Set


class Priority(IntEnum):
    """Visitor priority levels (higher numeric value = higher priority)."""

    STANDARD = 1
    SENIOR_OR_DISABLED = 2
    PRIORITY = 3
    EMERGENCY = 4


class TokenStatus(str, Enum):
    """Lifecycle states for a service token."""

    WAITING = "WAITING"
    CALLED = "CALLED"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"


class QueueManagerError(Exception):
    """Base exception for queue manager domain errors."""


class DuplicateTokenError(QueueManagerError):
    """Raised when attempting to register a token ID that already exists."""


class UnknownServiceError(QueueManagerError):
    """Raised when referencing a service category that is not registered."""


class NoCounterAvailableError(QueueManagerError):
    """Raised when a service category has no assigned or active counters."""


class CounterNotFoundError(QueueManagerError):
    """Raised when referencing an unknown counter ID."""


class CounterBusyError(QueueManagerError):
    """Raised when trying to call a new token to a counter already serving one."""


class InvalidTokenStateError(QueueManagerError):
    """Raised when an operation is invalid for the token's current status."""


@dataclass(frozen=True)
class ServiceCategory:
    """Configuration for a service category offered at the centre."""

    code: str
    name: str
    prefix: str
    priority_weights: Dict[Priority, int] = field(default_factory=dict)
    aging_seconds: Optional[float] = None

    def effective_priority(self, priority: Priority, waited_seconds: float = 0.0) -> int:
        """Compute effective priority rank using supplied rules and optional aging."""
        base_weight = self.priority_weights.get(priority, int(priority) * 10)
        aging_boost = 0
        if self.aging_seconds and self.aging_seconds > 0 and waited_seconds > 0:
            aging_boost = int(waited_seconds // self.aging_seconds)
        return base_weight + aging_boost


@dataclass
class Counter:
    """Represents a service counter handling one or more service categories."""

    counter_id: str
    name: str
    supported_services: Set[str] = field(default_factory=set)
    is_open: bool = True
    current_token_id: Optional[str] = None


@dataclass
class Token:
    """Represents a visitor's queue token and timing lifecycle."""

    token_id: str
    service_code: str
    priority: Priority
    arrival_time: datetime
    sequence_number: int
    visitor_name: Optional[str] = None
    status: TokenStatus = TokenStatus.WAITING
    assigned_counter_id: Optional[str] = None
    called_time: Optional[datetime] = None
    completed_time: Optional[datetime] = None

    @property
    def wait_seconds(self) -> Optional[float]:
        """Waiting duration in seconds from arrival until called."""
        if self.called_time is None:
            return None
        return max(0.0, (self.called_time - self.arrival_time).total_seconds())

    @property
    def service_seconds(self) -> Optional[float]:
        """Service duration in seconds from called until completed."""
        if self.called_time is None or self.completed_time is None:
            return None
        return max(0.0, (self.completed_time - self.called_time).total_seconds())


@dataclass(frozen=True)
class ServiceReport:
    """Queue and waiting-time metrics for a single service category."""

    service_code: str
    service_name: str
    queue_length: int
    waiting_by_priority: Dict[Priority, int]
    in_service_count: int
    completed_count: int
    called_count: int
    active_counters: int
    average_wait_seconds: Optional[float]
    average_service_seconds: Optional[float]
    current_max_wait_seconds: Optional[float]

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Protocol, Sequence, Set, Tuple

from .enums import Level

Clock = Callable[[], float]


class DeviceState(Protocol):
    """Minimal read-only device protocol used by pure interlock logic."""

    @property
    def name(self) -> str: ...

    @property
    def level(self) -> Level: ...

    @property
    def changed_at(self) -> float: ...

    def is_on(self) -> bool: ...

    def is_off(self) -> bool: ...

    def is_high(self) -> bool: ...

    def is_low(self) -> bool: ...


DeviceLookup = Callable[[str], DeviceState]


class ConditionKind(str, Enum):
    LEVEL = "level"
    STATE = "state"


@dataclass(frozen=True)
class Condition:
    """Single permissive or run-trip requirement on a named device."""

    device_name: str
    kind: ConditionKind
    expected_level: Optional[Level] = None
    expected_on: Optional[bool] = None
    hold: Optional[float] = None
    trip: Optional[bool] = None

    def __post_init__(self) -> None:
        if not self.device_name:
            raise ValueError("Condition device_name must not be empty.")
        if self.kind is ConditionKind.LEVEL:
            if self.expected_level is None or self.expected_on is not None:
                raise ValueError("LEVEL condition requires only expected_level.")
        elif self.kind is ConditionKind.STATE:
            if self.expected_on is None or self.expected_level is not None:
                raise ValueError("STATE condition requires only expected_on.")
        if self.hold is not None and self.hold < 0:
            raise ValueError(f"Condition hold must be >= 0, got {self.hold!r}.")

    @property
    def expected_label(self) -> str:
        if self.kind is ConditionKind.LEVEL:
            assert self.expected_level is not None
            return self.expected_level.name
        assert self.expected_on is not None
        return "ON" if self.expected_on else "OFF"

    def is_met(self, device: DeviceState) -> bool:
        if self.kind is ConditionKind.LEVEL:
            return device.level is self.expected_level
        return device.is_on() is self.expected_on

    def describe(self) -> str:
        return f"{self.device_name} == {self.expected_label}"


def high(
        device_name: str,
        *,
        hold: Optional[float] = None,
        trip: Optional[bool] = None,
) -> Condition:
    """Require physical pin level HIGH."""
    return Condition(
        device_name=device_name,
        kind=ConditionKind.LEVEL,
        expected_level=Level.HIGH,
        hold=hold,
        trip=trip,
    )


def low(
        device_name: str,
        *,
        hold: Optional[float] = None,
        trip: Optional[bool] = None,
) -> Condition:
    """Require physical pin level LOW."""
    return Condition(
        device_name=device_name,
        kind=ConditionKind.LEVEL,
        expected_level=Level.LOW,
        hold=hold,
        trip=trip,
    )


def on(
        device_name: str,
        *,
        hold: Optional[float] = None,
        trip: Optional[bool] = None,
) -> Condition:
    """Require logical state ON (polarity-aware)."""
    return Condition(
        device_name=device_name,
        kind=ConditionKind.STATE,
        expected_on=True,
        hold=hold,
        trip=trip,
    )


def off(
        device_name: str,
        *,
        hold: Optional[float] = None,
        trip: Optional[bool] = None,
) -> Condition:
    """Require logical state OFF (polarity-aware)."""
    return Condition(
        device_name=device_name,
        kind=ConditionKind.STATE,
        expected_on=False,
        hold=hold,
        trip=trip,
    )


@dataclass(frozen=True)
class ConditionStatus:
    """Evaluation snapshot for a single condition at a point in time."""

    condition: Condition
    met: bool
    effective_hold: float
    effective_trip: bool
    changed_at: float
    ready_at: Optional[float]
    remaining: Optional[float]

    @property
    def ready(self) -> bool:
        return self.met and (self.remaining is not None and self.remaining <= 0.0)

    def reason(self) -> Optional[str]:
        if not self.met:
            return f"waiting for {self.condition.describe()}"
        if self.remaining is not None and self.remaining > 0.0:
            return f"holding {self.condition.describe()} ({self.remaining:.2f}s left)"
        return None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "device": self.condition.device_name,
            "expected": self.condition.expected_label,
            "kind": self.condition.kind.value,
            "met": self.met,
            "hold": self.effective_hold,
            "trip": self.effective_trip,
            "ready_at": self.ready_at,
            "remaining": self.remaining,
            "reason": self.reason(),
        }


@dataclass(frozen=True)
class InterlockEvaluation:
    """Evaluation snapshot for an entire InterlockRule at a point in time."""

    target: str
    now: float
    conditions: Tuple[ConditionStatus, ...]
    ready_at: Optional[float]

    @property
    def satisfied(self) -> bool:
        return all(c.met for c in self.conditions)

    @property
    def ready(self) -> bool:
        return self.satisfied and self.ready_at is not None and self.ready_at <= self.now

    @property
    def remaining(self) -> Optional[float]:
        if not self.satisfied or self.ready_at is None:
            return None
        return max(0.0, self.ready_at - self.now)

    @property
    def unmet(self) -> Tuple[ConditionStatus, ...]:
        return tuple(c for c in self.conditions if not c.met)

    @property
    def holding(self) -> Tuple[ConditionStatus, ...]:
        return tuple(c for c in self.conditions if c.met and not c.ready)

    @property
    def reasons(self) -> Tuple[str, ...]:
        items: List[str] = []
        for c in self.conditions:
            r = c.reason()
            if r is not None:
                items.append(r)
        return tuple(items)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "target": self.target,
            "satisfied": self.satisfied,
            "ready": self.ready,
            "ready_at": self.ready_at,
            "remaining": self.remaining,
            "reasons": list(self.reasons),
            "conditions": [c.to_dict() for c in self.conditions],
        }


@dataclass(frozen=True)
class InterlockRule:
    """Permissive (and optional run-trip) interlock definition for one output."""

    target: str
    requires: Tuple[Condition, ...]
    hold: float = 0.0
    timeout: Optional[float] = None
    trip: bool = False

    def __init__(
            self,
            target: str,
            requires: Sequence[Condition],
            *,
            hold: float = 0.0,
            timeout: Optional[float] = None,
            trip: bool = False,
    ) -> None:
        if not target:
            raise ValueError("Interlock target must not be empty.")
        conds = tuple(requires)
        if not conds:
            raise ValueError(f"Interlock for {target!r} requires at least one condition.")
        if hold < 0:
            raise ValueError(f"Interlock hold must be >= 0, got {hold!r}.")
        if timeout is not None and timeout <= 0:
            raise ValueError(f"Interlock timeout must be > 0, got {timeout!r}.")

        seen: Set[str] = set()
        for cond in conds:
            if not isinstance(cond, Condition):
                raise TypeError(f"Expected Condition, got {type(cond).__name__}.")
            if cond.device_name == target:
                raise ValueError(
                    f"Interlock for {target!r} cannot reference itself in requires."
                )
            if cond.device_name in seen:
                raise ValueError(
                    f"Duplicate or conflicting condition for device "
                    f"{cond.device_name!r} in interlock {target!r}."
                )
            seen.add(cond.device_name)

        object.__setattr__(self, "target", target)
        object.__setattr__(self, "requires", conds)
        object.__setattr__(self, "hold", float(hold))
        object.__setattr__(
            self, "timeout", float(timeout) if timeout is not None else None
        )
        object.__setattr__(self, "trip", bool(trip))

    def effective_hold(self, cond: Condition) -> float:
        return cond.hold if cond.hold is not None else self.hold

    def effective_trip(self, cond: Condition) -> bool:
        return cond.trip if cond.trip is not None else self.trip

    def evaluate(self, lookup: DeviceLookup, now: float) -> InterlockEvaluation:
        statuses: List[ConditionStatus] = []
        all_met = True
        max_ready: Optional[float] = None

        for cond in self.requires:
            dev = lookup(cond.device_name)
            met = cond.is_met(dev)
            eff_hold = self.effective_hold(cond)
            eff_trip = self.effective_trip(cond)
            changed_at = dev.changed_at

            if met:
                cond_ready_at = changed_at + eff_hold
                cond_remaining = max(0.0, cond_ready_at - now)
                if max_ready is None or cond_ready_at > max_ready:
                    max_ready = cond_ready_at
            else:
                all_met = False
                cond_ready_at = None
                cond_remaining = None

            statuses.append(
                ConditionStatus(
                    condition=cond,
                    met=met,
                    effective_hold=eff_hold,
                    effective_trip=eff_trip,
                    changed_at=changed_at,
                    ready_at=cond_ready_at,
                    remaining=cond_remaining,
                )
            )

        return InterlockEvaluation(
            target=self.target,
            now=now,
            conditions=tuple(statuses),
            ready_at=max_ready if all_met else None,
        )

    def ready_time(
            self, lookup: DeviceLookup, now: Optional[float] = None
    ) -> Optional[float]:
        """Monotonic timestamp when all conditions will be continuously met, or None."""
        eval_now = 0.0 if now is None else now
        return self.evaluate(lookup, eval_now).ready_at

    def tripped_conditions(self, lookup: DeviceLookup) -> List[Condition]:
        """Return conditions with effective trip=True that are currently violated."""
        violated: List[Condition] = []
        for cond in self.requires:
            if not self.effective_trip(cond):
                continue
            if not cond.is_met(lookup(cond.device_name)):
                violated.append(cond)
        return violated


@dataclass
class PendingRequest:
    """Active waiting ON request for an interlocked output."""

    target: str
    requested_at: float
    expires_at: Optional[float] = None


@dataclass(frozen=True)
class PollResult:
    """Actions decided by a single pure evaluation tick of Interlock."""

    to_activate: Tuple[str, ...] = ()
    timed_out: Tuple[str, ...] = ()
    to_trip: Dict[str, Tuple[Condition, ...]] = field(default_factory=dict)

    @property
    def has_actions(self) -> bool:
        return bool(self.to_activate or self.timed_out or self.to_trip)


class Interlock:
    """Pure-logic coordinator for mutual exclusion, permissive wait, and run-trip."""

    def __init__(
            self,
            lookup: DeviceLookup,
            *,
            clock: Clock = time.monotonic,
            device_exists: Optional[Callable[[str], bool]] = None,
    ) -> None:
        self._lookup = lookup
        self._clock = clock
        self._device_exists = device_exists
        self._rules: Dict[str, InterlockRule] = {}
        self._exclusive_peers: Dict[str, Set[str]] = {}
        self._pending: Dict[str, PendingRequest] = {}
        self._tripped_by: Dict[str, Tuple[str, ...]] = {}

    def _validate_device_name(self, name: str) -> None:
        if self._device_exists is not None:
            if not self._device_exists(name):
                raise ValueError(f"Unknown device {name!r}.")
            return
        try:
            self._lookup(name)
        except KeyError as exc:
            raise ValueError(f"Unknown device {name!r}.") from exc

    def add_exclusive(self, *names: str) -> None:
        """Bind two or more outputs as mutually exclusive."""
        if len(names) < 2:
            raise ValueError("exclusive() requires at least 2 device names.")
        if len(set(names)) != len(names):
            raise ValueError("exclusive() received duplicate device names.")
        for name in names:
            self._validate_device_name(name)
        for name in names:
            peers = self._exclusive_peers.setdefault(name, set())
            for other in names:
                if other != name:
                    peers.add(other)

    def exclusive_peers(self, name: str) -> Tuple[str, ...]:
        return tuple(sorted(self._exclusive_peers.get(name, ())))

    def add_rule(
            self,
            target: str,
            requires: Sequence[Condition],
            *,
            hold: float = 0.0,
            timeout: Optional[float] = None,
            trip: bool = False,
    ) -> InterlockRule:
        """Register an interlock rule and validate all referenced device names."""
        rule = InterlockRule(
            target,
            requires,
            hold=hold,
            timeout=timeout,
            trip=trip,
        )
        self._validate_device_name(rule.target)
        for cond in rule.requires:
            self._validate_device_name(cond.device_name)
        self._rules[rule.target] = rule
        return rule

    def get_rule(self, target: str) -> Optional[InterlockRule]:
        return self._rules.get(target)

    def has_rule_or_exclusive(self, target: str) -> bool:
        return target in self._rules or target in self._exclusive_peers

    def is_pending(self, target: str) -> bool:
        return target in self._pending

    def pending_targets(self) -> Tuple[str, ...]:
        return tuple(self._pending.keys())

    def tripped_by(self, target: str) -> Tuple[str, ...]:
        return self._tripped_by.get(target, ())

    def clear_trip(self, target: str) -> None:
        self._tripped_by.pop(target, None)

    def cancel(self, target: str) -> bool:
        """Cancel a pending ON request if one exists. Returns True if cancelled."""
        return self._pending.pop(target, None) is not None

    def cancel_exclusive_peers(self, target: str) -> Tuple[str, ...]:
        """Cancel pending requests for all mutually exclusive peers of target."""
        cancelled: List[str] = []
        for peer in self.exclusive_peers(target):
            if self.cancel(peer):
                cancelled.append(peer)
        return tuple(cancelled)

    def request_on(self, target: str, *, now: Optional[float] = None) -> bool:
        """Evaluate an ON command AFTER exclusive peers have been turned OFF.

        Returns True if target may activate immediately, or False if queued as pending.
        Repeated calls while already pending are no-ops (timers are not reset).
        """
        self._tripped_by.pop(target, None)

        if target in self._pending:
            return False

        rule = self._rules.get(target)
        if rule is None:
            return True

        ts = self._clock() if now is None else now
        evaluation = rule.evaluate(self._lookup, ts)
        if evaluation.ready:
            return True

        expires_at = (ts + rule.timeout) if rule.timeout is not None else None
        self._pending[target] = PendingRequest(
            target=target,
            requested_at=ts,
            expires_at=expires_at,
        )
        return False

    def can_activate_now(self, target: str, *, now: Optional[float] = None) -> bool:
        """Re-verify rule right before driving the physical pin."""
        rule = self._rules.get(target)
        if rule is None:
            return True
        ts = self._clock() if now is None else now
        return rule.evaluate(self._lookup, ts).ready

    def ready_time(
            self, target: str, *, now: Optional[float] = None
    ) -> Optional[float]:
        """Monotonic timestamp when target's rule will be ready, or None if unmet."""
        rule = self._rules.get(target)
        ts = self._clock() if now is None else now
        if rule is None:
            return ts
        return rule.ready_time(self._lookup, ts)

    def ready_in(
            self, target: str, *, now: Optional[float] = None
    ) -> Optional[float]:
        """Seconds remaining until target is ready; 0.0 if ready; None if unmet."""
        rule = self._rules.get(target)
        if rule is None:
            return 0.0
        ts = self._clock() if now is None else now
        return rule.evaluate(self._lookup, ts).remaining

    def next_deadline(self, *, now: Optional[float] = None) -> Optional[float]:
        """Earliest monotonic deadline across all pending requests (ready or timeout)."""
        if not self._pending:
            return None
        ts = self._clock() if now is None else now
        earliest: Optional[float] = None

        for target, req in self._pending.items():
            rule = self._rules.get(target)
            if rule is not None:
                rt = rule.ready_time(self._lookup, ts)
                if rt is not None:
                    earliest = rt if earliest is None else min(earliest, rt)
            if req.expires_at is not None:
                earliest = (
                    req.expires_at
                    if earliest is None
                    else min(earliest, req.expires_at)
                )
        return earliest

    def poll(self, *, now: Optional[float] = None) -> PollResult:
        """Evaluate all pending requests and active trip rules at timestamp now."""
        ts = self._clock() if now is None else now
        to_activate: List[str] = []
        timed_out: List[str] = []
        to_trip: Dict[str, Tuple[Condition, ...]] = {}

        for target in list(self._pending.keys()):
            req = self._pending[target]
            rule = self._rules.get(target)

            if rule is None:
                self._pending.pop(target, None)
                to_activate.append(target)
                continue

            evaluation = rule.evaluate(self._lookup, ts)
            if evaluation.ready and (req.expires_at is None or ts <= req.expires_at):
                self._pending.pop(target, None)
                to_activate.append(target)
            elif req.expires_at is not None and ts >= req.expires_at:
                self._pending.pop(target, None)
                timed_out.append(target)

        for target, rule in self._rules.items():
            dev = self._lookup(target)
            if not dev.is_on():
                continue
            violated = rule.tripped_conditions(self._lookup)
            if violated:
                self._tripped_by[target] = tuple(c.describe() for c in violated)
                to_trip[target] = tuple(violated)

        return PollResult(
            to_activate=tuple(to_activate),
            timed_out=tuple(timed_out),
            to_trip=to_trip,
        )

    def status(self, target: str, *, now: Optional[float] = None) -> Dict[str, Any]:
        """Build status dict for a target output (used in IOController.snapshot())."""
        ts = self._clock() if now is None else now
        req = self._pending.get(target)
        rule = self._rules.get(target)
        evaluation = rule.evaluate(self._lookup, ts) if rule is not None else None

        expires_in: Optional[float] = None
        if req is not None and req.expires_at is not None:
            expires_in = max(0.0, req.expires_at - ts)

        return {
            "pending": req is not None,
            "ready_in": evaluation.remaining if evaluation is not None else 0.0,
            "expires_in": expires_in,
            "reasons": (
                list(evaluation.reasons)
                if (req is not None and evaluation is not None)
                else []
            ),
            "tripped_by": list(self._tripped_by.get(target, ())),
            "exclusive_with": list(self.exclusive_peers(target)),
        }

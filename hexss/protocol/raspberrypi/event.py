from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Deque, Dict, Iterable, Iterator, List, Optional, Tuple, Union

from .enums import Edge, EventType, Level


@dataclass(frozen=True)
class Event:
    """Base logical event with polarity-independent semantic value (1 = on, 0 = off)."""

    name: str
    value: Optional[int] = None
    event_type: Optional[EventType] = None
    address: Optional[int] = None
    timestamp: float = field(default_factory=time.monotonic)

    def __post_init__(self) -> None:
        val = self.value
        etype = self.event_type

        if isinstance(val, bool):
            val = int(val)

        if val is None and etype is None:
            raise ValueError("Either 'value' or 'event_type' must be provided.")

        if val is None:
            assert etype is not None
            val = etype.as_int
        elif etype is None:
            etype = EventType.from_bool(bool(val))
        else:
            if bool(val) != (etype is EventType.ON):
                raise ValueError(
                    f"Inconsistent value={val!r} and event_type={etype!r}."
                )

        object.__setattr__(self, "value", val)
        object.__setattr__(self, "event_type", etype)

    @property
    def is_on(self) -> bool:
        return bool(self.value)

    @property
    def is_off(self) -> bool:
        return not bool(self.value)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "address": self.address,
            "value": self.value,
            "event_type": self.event_type.value if self.event_type is not None else None,
            "timestamp": self.timestamp,
        }


@dataclass(frozen=True)
class GPIOEvent(Event):
    """GPIO event carrying physical electrical metadata alongside logical state."""

    device: Any = None
    level: Optional[Level] = None
    edge: Optional[Edge] = None

    def to_dict(self) -> Dict[str, Any]:
        data = super().to_dict()
        data.update(
            {
                "level": self.level.name if self.level is not None else None,
                "edge": self.edge.value if self.edge is not None else None,
            }
        )
        return data


@dataclass(frozen=True)
class Match:
    """Immutable fluent matcher for Event and GPIOEvent objects."""

    name: Optional[str] = None
    address: Optional[int] = None
    expected_value: Optional[int] = None
    expected_event_type: Optional[EventType] = None
    expected_level: Optional[Level] = None
    expected_edge: Optional[Edge] = None
    predicates: Tuple[Callable[[Event], bool], ...] = ()

    def __init__(
            self,
            target: Optional[Union[str, int]] = None,
            *,
            name: Optional[str] = None,
            address: Optional[int] = None,
            expected_value: Optional[int] = None,
            expected_event_type: Optional[EventType] = None,
            expected_level: Optional[Level] = None,
            expected_edge: Optional[Edge] = None,
            predicates: Tuple[Callable[[Event], bool], ...] = (),
    ) -> None:
        if target is not None:
            if isinstance(target, str):
                if name is not None and name != target:
                    raise ValueError("Conflicting 'target' and 'name' arguments.")
                name = target
            elif isinstance(target, int) and not isinstance(target, bool):
                if address is not None and address != target:
                    raise ValueError("Conflicting 'target' and 'address' arguments.")
                address = target
            else:
                raise TypeError("target must be a str (name) or int (address).")

        object.__setattr__(self, "name", name)
        object.__setattr__(self, "address", address)
        object.__setattr__(self, "expected_value", expected_value)
        object.__setattr__(self, "expected_event_type", expected_event_type)
        object.__setattr__(self, "expected_level", expected_level)
        object.__setattr__(self, "expected_edge", expected_edge)
        object.__setattr__(self, "predicates", tuple(predicates))

    def by_name(self, name: str) -> Match:
        return replace(self, name=name)

    def by_address(self, address: int) -> Match:
        return replace(self, address=address)

    def value(self, value: Union[int, bool]) -> Match:
        normalized = int(value) if isinstance(value, bool) else value
        return replace(self, expected_value=normalized)

    def event_type(self, event_type: EventType) -> Match:
        return replace(self, expected_event_type=event_type)

    def on(self) -> Match:
        return self.event_type(EventType.ON)

    def off(self) -> Match:
        return self.event_type(EventType.OFF)

    def pressed(self) -> Match:
        return self.event_type(EventType.PRESSED)

    def released(self) -> Match:
        return self.event_type(EventType.RELEASED)

    def level(self, level: Level) -> Match:
        return replace(self, expected_level=level)

    def edge(self, edge: Edge) -> Match:
        return replace(self, expected_edge=edge)

    def where(self, predicate: Callable[[Event], bool]) -> Match:
        return replace(self, predicates=(*self.predicates, predicate))

    def matches(self, event: Event) -> bool:
        if self.name is not None and event.name != self.name:
            return False
        if self.address is not None and event.address != self.address:
            return False
        if self.expected_value is not None and event.value != self.expected_value:
            return False
        if (
                self.expected_event_type is not None
                and event.event_type is not self.expected_event_type
        ):
            return False
        if self.expected_level is not None:
            if not isinstance(event, GPIOEvent) or event.level is not self.expected_level:
                return False
        if self.expected_edge is not None:
            if not isinstance(event, GPIOEvent) or event.edge is not self.expected_edge:
                return False
        for pred in self.predicates:
            if not pred(event):
                return False
        return True

    def __call__(self, event: Event) -> bool:
        return self.matches(event)


MatcherLike = Union[Match, str, int]


def _coerce_matcher(item: MatcherLike) -> Match:
    if isinstance(item, Match):
        return item
    return Match(item)


class Events:
    """Ordered event log + latest state index for trigger-aware matching."""

    def __init__(
            self,
            events: Iterable[Event] = (),
            *,
            maxlen: Optional[int] = None,
    ) -> None:
        self._history: Deque[Event] = deque(maxlen=maxlen)
        self._latest_by_source: Dict[Tuple[str, Optional[int]], Event] = {}
        self._latest_by_name: Dict[str, Event] = {}
        self._latest_by_address: Dict[int, Event] = {}
        self._latest: Optional[Event] = None
        for event in events:
            self.append(event)

    def append(self, event: Event) -> None:
        self._history.append(event)
        self._latest = event
        self._latest_by_source[(event.name, event.address)] = event
        self._latest_by_name[event.name] = event
        if event.address is not None:
            self._latest_by_address[event.address] = event

    def extend(self, events: Iterable[Event]) -> None:
        for event in events:
            self.append(event)

    def clear(self) -> None:
        self._history.clear()
        self._latest_by_source.clear()
        self._latest_by_name.clear()
        self._latest_by_address.clear()
        self._latest = None

    @property
    def latest(self) -> Optional[Event]:
        return self._latest

    def latest_for(
            self,
            *,
            name: Optional[str] = None,
            address: Optional[int] = None,
    ) -> Optional[Event]:
        if name is not None and address is not None:
            return self._latest_by_source.get((name, address))
        if name is not None:
            return self._latest_by_name.get(name)
        if address is not None:
            return self._latest_by_address.get(address)
        return self._latest

    def matches(
            self,
            *matchers: MatcherLike,
            within: Optional[float] = None,
            require_latest: bool = True,
    ) -> bool:
        """Check whether all matchers are satisfied by current latest states.

        When require_latest is True (default), self.latest must be part of the
        matched set so unrelated events do not re-trigger multi-input patterns.
        """
        if not matchers or self._latest is None:
            return False
        if within is not None and within < 0:
            raise ValueError("'within' must be >= 0.")

        compiled: List[Match] = [_coerce_matcher(m) for m in matchers]

        if len(compiled) == 1:
            m = compiled[0]
            if require_latest:
                return m.matches(self._latest)
            return any(m.matches(ev) for ev in self._latest_by_source.values())

        candidates: List[Tuple[Tuple[str, Optional[int]], Event]] = list(
            self._latest_by_source.items()
        )
        latest_key = (self._latest.name, self._latest.address)

        options: List[List[int]] = [
            [idx for idx, (_, ev) in enumerate(candidates) if m.matches(ev)]
            for m in compiled
        ]
        if any(not opts for opts in options):
            return False

        chosen: List[int] = []
        used: set[int] = set()

        def backtrack(pos: int) -> bool:
            if pos == len(options):
                if require_latest and not any(
                        candidates[i][0] == latest_key for i in chosen
                ):
                    return False
                if within is not None:
                    times = [candidates[i][1].timestamp for i in chosen]
                    if max(times) - min(times) > within:
                        return False
                return True

            for idx in options[pos]:
                if idx in used:
                    continue
                used.add(idx)
                chosen.append(idx)
                if backtrack(pos + 1):
                    return True
                chosen.pop()
                used.remove(idx)
            return False

        return backtrack(0)

    def __len__(self) -> int:
        return len(self._history)

    def __bool__(self) -> bool:
        return bool(self._history)

    def __iter__(self) -> Iterator[Event]:
        return iter(self._history)

    def __getitem__(self, index: int) -> Event:
        return self._history[index]

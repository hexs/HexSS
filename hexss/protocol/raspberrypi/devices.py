from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, List, Optional, Union

from gpiozero import DigitalInputDevice, DigitalOutputDevice
from gpiozero.exc import GPIODeviceClosed

from .enums import Edge, EventType, Level
from .event import GPIOEvent

PinSpec = Union[int, str]
EventCallback = Callable[[GPIOEvent], None]
WriteGuard = Callable[["DigitalOutput", bool], bool]
Clock = Callable[[], float]


class PolarityMixin:
    """Shared polarity-aware state and event tracking for GPIO devices.

    All instance attributes start with '_' to stay compatible with gpiozero's
    Device.__setattr__ restriction.
    """

    _name: str
    _pin_number: int
    _active_level: Level
    _changed_at: float
    _clock: Clock
    _last_is_on: bool
    _ready: bool
    _state_lock: threading.RLock
    _listeners: List[EventCallback]

    def _init_mixin_pre(
            self,
            *,
            name: Optional[str],
            pin: PinSpec,
            clock: Clock,
    ) -> None:
        self._ready = False
        self._state_lock = threading.RLock()
        self._listeners = []
        self._clock = clock
        self._name = name if name is not None else f"GPIO{pin}"
        self._pin_number = -1
        self._active_level = Level.HIGH
        self._last_is_on = False
        self._changed_at = clock()

    def _init_mixin_post(
            self,
            *,
            on_event: Optional[EventCallback],
    ) -> None:
        self._pin_number = int(self.pin.number)  # type: ignore[attr-defined]
        self._active_level = Level.from_bool(bool(self._active_state))  # type: ignore[attr-defined]
        self._last_is_on = bool(self.is_active)  # type: ignore[attr-defined]
        self._changed_at = self._clock()
        if on_event is not None:
            self.add_event_listener(on_event)
        self._ready = True

    @property
    def name(self) -> str:
        return self._name

    @property
    def pin_number(self) -> int:
        return self._pin_number

    @property
    def active_level(self) -> Level:
        return self._active_level

    @property
    def changed_at(self) -> float:
        with self._state_lock:
            return self._changed_at

    @property
    def level(self) -> Level:
        pin = getattr(self, "pin", None)
        if pin is None:
            raise GPIODeviceClosed(f"{self._name!r} is closed")
        return Level.from_bool(bool(pin.state))

    def is_high(self) -> bool:
        return self.level is Level.HIGH

    def is_low(self) -> bool:
        return self.level is Level.LOW

    def is_on(self) -> bool:
        return self.level is self._active_level

    def is_off(self) -> bool:
        return not self.is_on()

    def add_event_listener(self, callback: EventCallback) -> None:
        with self._state_lock:
            if callback not in self._listeners:
                self._listeners.append(callback)

    def remove_event_listener(self, callback: EventCallback) -> None:
        with self._state_lock:
            try:
                self._listeners.remove(callback)
            except ValueError:
                pass

    def _build_event(self, is_on: bool, timestamp: float) -> GPIOEvent:
        level = self._active_level if is_on else self._active_level.inverted
        edge = Edge.from_levels(level.inverted, level)
        return GPIOEvent(
            name=self._name,
            value=1 if is_on else 0,
            event_type=EventType.from_bool(is_on),
            address=self._pin_number,
            timestamp=timestamp,
            device=self,
            level=level,
            edge=edge,
        )

    def _emit_event(self, event: GPIOEvent) -> None:
        with self._state_lock:
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener(event)
            except Exception:
                print(f"Event listener failed for device {self._name} ({event.event_type})")


class DigitalInput(PolarityMixin, DigitalInputDevice):
    """Polarity-aware wrapper over gpiozero.DigitalInputDevice."""

    def __init__(
            self,
            pin: PinSpec,
            *,
            name: Optional[str] = None,
            pull_up: Optional[bool] = False,
            active_state: Optional[bool] = None,
            bounce_time: Optional[float] = None,
            pin_factory: Any = None,
            on_event: Optional[EventCallback] = None,
            clock: Clock = time.monotonic,
    ) -> None:
        self._init_mixin_pre(name=name, pin=pin, clock=clock)
        super().__init__(
            pin,
            pull_up=pull_up,
            active_state=active_state,
            bounce_time=bounce_time,
            pin_factory=pin_factory,
        )
        self._init_mixin_post(on_event=on_event)

    def _handle_edge(self, is_on: bool) -> None:
        if not self._ready:
            return
        with self._state_lock:
            if is_on == self._last_is_on:
                return
            now = self._clock()
            self._last_is_on = is_on
            self._changed_at = now
            event = self._build_event(is_on=is_on, timestamp=now)
        self._emit_event(event)

    def _fire_activated(self) -> None:
        self._handle_edge(is_on=True)
        super()._fire_activated()

    def _fire_deactivated(self) -> None:
        self._handle_edge(is_on=False)
        super()._fire_deactivated()

    def snapshot(self) -> Dict[str, Any]:
        level = self.level
        return {
            "name": self._name,
            "pin": self._pin_number,
            "kind": "input",
            "active_level": self._active_level.name,
            "level": level.name,
            "is_on": level is self._active_level,
            "changed_at": self.changed_at,
        }

    def close(self) -> None:
        self._ready = False
        super().close()


class DigitalOutput(PolarityMixin, DigitalOutputDevice):
    """Polarity-aware wrapper over gpiozero.DigitalOutputDevice with _write() hook."""

    def __init__(
            self,
            pin: PinSpec,
            *,
            name: Optional[str] = None,
            active_high: bool = True,
            initial_value: Optional[bool] = False,
            pin_factory: Any = None,
            on_event: Optional[EventCallback] = None,
            clock: Clock = time.monotonic,
    ) -> None:
        self._write_guard: Optional[WriteGuard] = None
        self._pending_provider: Optional[Callable[[], bool]] = None
        self._init_mixin_pre(name=name, pin=pin, clock=clock)
        super().__init__(
            pin,
            active_high=active_high,
            initial_value=initial_value,
            pin_factory=pin_factory,
        )
        self._init_mixin_post(on_event=on_event)

    def set_write_guard(self, guard: Optional[WriteGuard]) -> None:
        with self._state_lock:
            self._write_guard = guard

    def set_pending_provider(self, provider: Optional[Callable[[], bool]]) -> None:
        with self._state_lock:
            self._pending_provider = provider

    def is_pending(self) -> bool:
        provider = self._pending_provider
        return bool(provider()) if provider is not None else False

    def high(self) -> None:
        """Drive physical pin HIGH (meaning depends on active_high)."""
        if self._active_level is Level.HIGH:
            self.on()
        else:
            self.off()

    def low(self) -> None:
        """Drive physical pin LOW (meaning depends on active_high)."""
        if self._active_level is Level.LOW:
            self.on()
        else:
            self.off()

    def toggle(self) -> None:
        """Toggle logical state; cancels pending ON request if waiting on interlock."""
        if self.is_pending():
            self.off()
            return
        if self.is_on():
            self.off()
        else:
            self.on()

    def blink(
            self,
            on_time: float = 1,
            off_time: float = 1,
            n: Optional[int] = None,
            background: bool = True,
    ) -> None:
        if self._write_guard is not None:
            raise RuntimeError(
                f"blink() is not supported on guarded output {self._name!r}"
            )
        super().blink(
            on_time=on_time,
            off_time=off_time,
            n=n,
            background=background,
        )

    def _apply_write(self, target_on: bool) -> None:
        event: Optional[GPIOEvent] = None
        with self._state_lock:
            prev_on = self._last_is_on
            super()._write(target_on)
            if target_on != prev_on:
                now = self._clock()
                self._last_is_on = target_on
                self._changed_at = now
                event = self._build_event(is_on=target_on, timestamp=now)
        if event is not None:
            self._emit_event(event)

    def _write_direct(self, value: bool) -> None:
        """Bypass write guard (used by IOController to commit interlocks/trips)."""
        self._stop_blink()
        self._apply_write(bool(value))

    def _write(self, value: Any) -> None:
        target_on = bool(value)
        if not self._ready:
            super()._write(target_on)
            return
        guard = self._write_guard
        if guard is not None:
            allowed = guard(self, target_on)
            if not allowed:
                return
        self._apply_write(target_on)

    def snapshot(self) -> Dict[str, Any]:
        level = self.level
        return {
            "name": self._name,
            "pin": self._pin_number,
            "kind": "output",
            "active_level": self._active_level.name,
            "level": level.name,
            "is_on": level is self._active_level,
            "pending": self.is_pending(),
            "changed_at": self.changed_at,
        }

    def close(self) -> None:
        self._ready = False
        super().close()

from __future__ import annotations

import inspect
import queue
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

from .devices import Clock, DigitalInput, DigitalOutput, PinSpec
from .enums import EventType
from .event import Events, GPIOEvent
from .interlock import Condition, Interlock, InterlockRule

IODevice = Union[DigitalInput, DigitalOutput]
ChangeCallback = Callable[[GPIOEvent], None]
WhenCallback = Callable[..., None]

_WAKE = object()
_STOP = object()


def _parse_pin_hint(pin: PinSpec) -> Optional[int]:
    """Best-effort BCM pin number extraction for early duplicate checks."""
    if isinstance(pin, int) and not isinstance(pin, bool):
        return pin
    if isinstance(pin, str):
        text = pin.strip().upper()
        if text.startswith("GPIO") and text[4:].isdigit():
            return int(text[4:])
        if text.isdigit():
            return int(text)
    return None


def _wrap_when_callback(callback: WhenCallback) -> Callable[[GPIOEvent], None]:
    """Allow when() callbacks to accept either (event) or ()."""
    try:
        sig = inspect.signature(callback)
        positional = [
            p
            for p in sig.parameters.values()
            if p.kind
               in (
                   inspect.Parameter.POSITIONAL_ONLY,
                   inspect.Parameter.POSITIONAL_OR_KEYWORD,
               )
        ]
        has_varargs = any(
            p.kind is inspect.Parameter.VAR_POSITIONAL
            for p in sig.parameters.values()
        )
        if not positional and not has_varargs:
            return lambda _event: callback()
    except (TypeError, ValueError):
        pass
    return lambda event: callback(event)


@dataclass
class _WhenRule:
    names: Tuple[str, ...]
    event_type: EventType
    callback: Callable[[GPIOEvent], None]
    within: Optional[float] = None
    armed: bool = True
    last_triggered_at: Optional[float] = None


class IOController:
    """Central digital I/O registry with single-worker event dispatch and interlocks."""

    def __init__(
            self,
            *,
            pin_factory: Any = None,
            clock: Clock = time.monotonic,
            history_size: int = 100,
    ) -> None:
        self._pin_factory = pin_factory
        self._clock = clock
        self._lock = threading.RLock()
        self._devices: Dict[str, IODevice] = {}
        self._pins: Dict[int, str] = {}
        self._events = Events(maxlen=history_size)
        self._interlock = Interlock(
            self._lookup_device,
            clock=clock,
            device_exists=self._has_device,
        )

        self._change_callbacks: List[Tuple[Optional[str], ChangeCallback]] = []
        self._when_rules: List[_WhenRule] = []

        self._queue: queue.Queue[Any] = queue.Queue()
        self._version = 0
        self._version_cond = threading.Condition()
        self._closed = False

        self._worker = threading.Thread(
            target=self._worker_loop,
            name="IOController-Worker",
            daemon=True,
        )
        self._worker.start()

    # ------------------------------------------------------------------
    # Registry
    # ------------------------------------------------------------------
    def _has_device(self, name: str) -> bool:
        with self._lock:
            return name in self._devices

    def _lookup_device(self, name: str) -> IODevice:
        with self._lock:
            return self._devices[name]

    def _check_name_and_pin_available_locked(
            self, name: str, pin_hint: Optional[int]
    ) -> None:
        if name in self._devices:
            raise ValueError(f"Duplicate device name {name!r}.")
        if pin_hint is not None and pin_hint in self._pins:
            existing = self._pins[pin_hint]
            raise ValueError(
                f"Duplicate pin GPIO{pin_hint} (already used by {existing!r})."
            )

    def add(self, device: IODevice) -> IODevice:
        """Register an existing DigitalInput or DigitalOutput device."""
        if not isinstance(device, (DigitalInput, DigitalOutput)):
            raise TypeError(
                f"Expected DigitalInput or DigitalOutput, got {type(device).__name__}."
            )
        with self._lock:
            self._check_open()
            self._check_name_and_pin_available_locked(device.name, device.pin_number)
            self._devices[device.name] = device
            self._pins[device.pin_number] = device.name
            device.add_event_listener(self._enqueue_event)
            if isinstance(device, DigitalOutput):
                dev_name = device.name
                device.set_write_guard(self._output_write_guard)
                device.set_pending_provider(lambda n=dev_name: self.is_pending(n))
        self._bump_version()
        return device

    def add_input(
            self,
            name: str,
            pin: PinSpec,
            *,
            pull_up: Optional[bool] = False,
            active_state: Optional[bool] = None,
            bounce_time: Optional[float] = None,
    ) -> DigitalInput:
        """Create and register a DigitalInput."""
        with self._lock:
            self._check_open()
            self._check_name_and_pin_available_locked(name, _parse_pin_hint(pin))
            device = DigitalInput(
                pin,
                name=name,
                pull_up=pull_up,
                active_state=active_state,
                bounce_time=bounce_time,
                pin_factory=self._pin_factory,
                clock=self._clock,
            )
            try:
                self.add(device)
            except Exception:
                if device.pin_number not in self._pins:
                    device.close()
                raise
            return device

    def add_output(
            self,
            name: str,
            pin: PinSpec,
            *,
            active_high: bool = True,
            initial_value: Optional[bool] = False,
    ) -> DigitalOutput:
        """Create and register a DigitalOutput."""
        with self._lock:
            self._check_open()
            self._check_name_and_pin_available_locked(name, _parse_pin_hint(pin))
            device = DigitalOutput(
                pin,
                name=name,
                active_high=active_high,
                initial_value=initial_value,
                pin_factory=self._pin_factory,
                clock=self._clock,
            )
            try:
                self.add(device)
            except Exception:
                if device.pin_number not in self._pins:
                    device.close()
                raise
            return device

    def get(self, name: str) -> IODevice:
        with self._lock:
            if name not in self._devices:
                raise KeyError(f"Unknown device {name!r}.")
            return self._devices[name]

    def __getitem__(self, name: str) -> IODevice:
        return self.get(name)

    def __contains__(self, name: object) -> bool:
        with self._lock:
            return name in self._devices

    @property
    def devices(self) -> Dict[str, IODevice]:
        with self._lock:
            return dict(self._devices)

    @property
    def events(self) -> Events:
        return self._events

    # ------------------------------------------------------------------
    # Exclusive & Interlock API
    # ------------------------------------------------------------------
    def exclusive(self, *names: str) -> None:
        """Bind two or more DigitalOutputs as mutually exclusive."""
        with self._lock:
            for name in names:
                dev = self._devices.get(name)
                if dev is None:
                    raise ValueError(f"Unknown device {name!r}.")
                if not isinstance(dev, DigitalOutput):
                    raise TypeError(
                        f"exclusive() requires DigitalOutput devices, "
                        f"got {type(dev).__name__} for {name!r}."
                    )
            self._interlock.add_exclusive(*names)
        self._bump_version()

    def interlock(
            self,
            target: str,
            requires: Sequence[Condition],
            *,
            hold: float = 0.0,
            timeout: Optional[float] = None,
            trip: bool = False,
    ) -> InterlockRule:
        """Register a permissive (and optional run-trip) interlock for a DigitalOutput."""
        with self._lock:
            dev = self._devices.get(target)
            if dev is None:
                raise ValueError(f"Unknown device {target!r}.")
            if not isinstance(dev, DigitalOutput):
                raise TypeError(
                    f"interlock() target must be a DigitalOutput, "
                    f"got {type(dev).__name__} for {target!r}."
                )
            rule = self._interlock.add_rule(
                target,
                requires,
                hold=hold,
                timeout=timeout,
                trip=trip,
            )
        self._wake_worker()
        self._bump_version()
        return rule

    def is_pending(self, name: str) -> bool:
        with self._lock:
            return self._interlock.is_pending(name)

    def ready_in(self, name: str) -> Optional[float]:
        with self._lock:
            if name not in self._devices:
                raise KeyError(f"Unknown device {name!r}.")
            return self._interlock.ready_in(name)

    def cancel(self, name: str) -> bool:
        """Cancel a pending ON request for an output."""
        with self._lock:
            cancelled = self._interlock.cancel(name)
        if cancelled:
            self._wake_worker()
            self._bump_version()
        return cancelled

    def _output_write_guard(self, device: DigitalOutput, target_on: bool) -> bool:
        name = device.name
        if not target_on:
            with self._lock:
                cancelled = self._interlock.cancel(name)
            if cancelled:
                self._wake_worker()
                self._bump_version()
            return True

        with self._lock:
            # Already physically ON: treat repeated on() as a no-op
            if device.is_on():
                self._interlock.cancel(name)
                return True

            # Mutual exclusion: immediately cancel pending & turn OFF all peers
            cancelled_peers = self._interlock.cancel_exclusive_peers(name)
            for peer_name in self._interlock.exclusive_peers(name):
                peer = self._devices[peer_name]
                if isinstance(peer, DigitalOutput) and peer.is_on():
                    peer._write_direct(False)

            immediate = self._interlock.request_on(name)

        if cancelled_peers or not immediate:
            self._wake_worker()
            self._bump_version()
        return immediate

    # ------------------------------------------------------------------
    # Callbacks: on_change & when
    # ------------------------------------------------------------------
    def on_change(
            self,
            callback: ChangeCallback,
            *,
            name: Optional[str] = None,
    ) -> Callable[[], None]:
        """Register a callback invoked sequentially on the worker thread."""
        with self._lock:
            if name is not None and name not in self._devices:
                raise ValueError(f"Unknown device {name!r}.")
            entry = (name, callback)
            self._change_callbacks.append(entry)

        def unsubscribe() -> None:
            with self._lock:
                try:
                    self._change_callbacks.remove(entry)
                except ValueError:
                    pass

        return unsubscribe

    def when(
            self,
            devices: Union[str, Sequence[str]],
            event_type: EventType = EventType.ON,
            callback: Optional[WhenCallback] = None,
            *,
            within: Optional[float] = None,
    ) -> Callable[..., Any]:
        """Trigger callback when device(s) reach event_type (optionally within a window)."""
        names = (devices,) if isinstance(devices, str) else tuple(devices)
        if not names:
            raise ValueError("when() requires at least one device name.")
        if len(set(names)) != len(names):
            raise ValueError("when() received duplicate device names.")
        if within is not None and within < 0:
            raise ValueError(f"when() 'within' must be >= 0, got {within!r}.")

        with self._lock:
            for name in names:
                if name not in self._devices:
                    raise ValueError(f"Unknown device {name!r}.")

        def register(cb: WhenCallback) -> Callable[[], None]:
            rule = _WhenRule(
                names=names,
                event_type=event_type,
                callback=_wrap_when_callback(cb),
                within=within,
            )
            with self._lock:
                self._when_rules.append(rule)

            def unsubscribe() -> None:
                with self._lock:
                    try:
                        self._when_rules.remove(rule)
                    except ValueError:
                        pass

            return unsubscribe

        if callback is not None:
            return register(callback)
        return register

    # ------------------------------------------------------------------
    # Worker Thread & Event Processing
    # ------------------------------------------------------------------
    def _enqueue_event(self, event: GPIOEvent) -> None:
        if not self._closed:
            self._queue.put(event)

    def _wake_worker(self) -> None:
        if not self._closed:
            self._queue.put(_WAKE)

    def _worker_loop(self) -> None:
        while True:
            with self._lock:
                deadline = self._interlock.next_deadline()
            timeout: Optional[float] = None
            if deadline is not None:
                timeout = max(0.0, deadline - self._clock())

            try:
                item = self._queue.get(timeout=timeout)
            except queue.Empty:
                item = None

            if item is _STOP:
                break

            if isinstance(item, GPIOEvent):
                self._handle_event(item)
                self._bump_version()

            self._process_interlocks()

    def _handle_event(self, event: GPIOEvent) -> None:
        with self._lock:
            self._events.append(event)
            change_cbs = [
                cb
                for target_name, cb in self._change_callbacks
                if target_name is None or target_name == event.name
            ]
            triggered_when = self._evaluate_when_rules_locked(event)

        for cb in change_cbs:
            try:
                cb(event)
            except Exception:
                logger.exception(
                    "on_change callback failed for event %r (%s)",
                    event.name,
                    event.event_type,
                )

        for cb in triggered_when:
            try:
                cb(event)
            except Exception:
                logger.exception(
                    "when() callback failed for event %r (%s)",
                    event.name,
                    event.event_type,
                )

    def _evaluate_when_rules_locked(
            self, event: GPIOEvent
    ) -> List[Callable[[GPIOEvent], None]]:
        to_fire: List[Callable[[GPIOEvent], None]] = []
        for rule in self._when_rules:
            if event.name not in rule.names:
                continue

            if event.event_type is not rule.event_type:
                rule.armed = True
                continue

            if len(rule.names) == 1:
                rule.last_triggered_at = event.timestamp
                to_fire.append(rule.callback)
                continue

            want_on = rule.event_type is EventType.ON
            all_match = True
            timestamps: List[float] = []
            for n in rule.names:
                dev = self._devices[n]
                if dev.is_on() is not want_on:
                    all_match = False
                    break
                if n == event.name:
                    timestamps.append(event.timestamp)
                else:
                    last_ev = self._events.latest_for(name=n)
                    if last_ev is not None and last_ev.event_type is rule.event_type:
                        timestamps.append(last_ev.timestamp)
                    else:
                        timestamps.append(dev.changed_at)

            if not all_match:
                continue

            if rule.within is not None:
                if (max(timestamps) - min(timestamps)) > rule.within:
                    continue
                if (
                        rule.last_triggered_at is not None
                        and min(timestamps) <= rule.last_triggered_at
                ):
                    continue
            else:
                if not rule.armed:
                    continue

            rule.armed = False
            rule.last_triggered_at = max(timestamps)
            to_fire.append(rule.callback)

        return to_fire

    def _process_interlocks(self) -> None:
        changed = False
        with self._lock:
            result = self._interlock.poll()

            # 1. Run-time safety trips take priority
            for target, violated in result.to_trip.items():
                dev = self._devices.get(target)
                if isinstance(dev, DigitalOutput) and dev.is_on():
                    logger.warning(
                        "Tripping output %r due to violated condition(s): %s",
                        target,
                        ", ".join(c.describe() for c in violated),
                    )
                    dev._write_direct(False)
                    changed = True

            # 2. Log timed-out pending requests
            for target in result.timed_out:
                logger.warning("Pending ON request for %r timed out.", target)
                changed = True

            # 3. Re-verify right before driving physical output pin
            for target in result.to_activate:
                dev = self._devices.get(target)
                if not isinstance(dev, DigitalOutput):
                    continue
                if self._interlock.can_activate_now(target):
                    dev._write_direct(True)
                    changed = True
                else:
                    self._interlock.request_on(target)
                    changed = True

        if changed:
            self._bump_version()

    # ------------------------------------------------------------------
    # Snapshot & SSE Notification
    # ------------------------------------------------------------------
    @property
    def version(self) -> int:
        with self._version_cond:
            return self._version

    def _bump_version(self) -> None:
        with self._version_cond:
            self._version += 1
            self._version_cond.notify_all()

    def wait_for_change(
            self, last_version: int, timeout: Optional[float] = None
    ) -> int:
        """Block until controller version changes from last_version or timeout."""
        with self._version_cond:
            if self._version == last_version and not self._closed:
                self._version_cond.wait(timeout=timeout)
            return self._version

    def snapshot(self) -> Dict[str, Any]:
        """Thread-safe JSON-serializable state snapshot for dashboards/SSE."""
        now = self._clock()
        with self._lock:
            device_rows: List[Dict[str, Any]] = []
            has_pending = False
            for name, dev in self._devices.items():
                row = dev.snapshot()
                if isinstance(dev, DigitalOutput):
                    il_status = self._interlock.status(name, now=now)
                    row.update(il_status)
                    if il_status["pending"]:
                        has_pending = True
                device_rows.append(row)
            recent_events = [ev.to_dict() for ev in list(self._events)[-20:]]
            version = self.version

        return {
            "version": version,
            "timestamp": now,
            "has_pending": has_pending,
            "devices": device_rows,
            "recent_events": recent_events,
        }

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def _check_open(self) -> None:
        if self._closed:
            raise RuntimeError("IOController is closed.")

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._queue.put(_STOP)
        if self._worker.is_alive() and threading.current_thread() is not self._worker:
            self._worker.join(timeout=2.0)
        with self._lock:
            for dev in self._devices.values():
                try:
                    dev.close()
                except Exception:
                    logger.exception("Failed to close device %r", dev.name)
            self._devices.clear()
            self._pins.clear()
        self._bump_version()

    def __enter__(self) -> IOController:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

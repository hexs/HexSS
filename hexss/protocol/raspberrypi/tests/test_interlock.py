import pytest

from hexss.protocol.raspberrypi.enums import Level
from hexss.protocol.raspberrypi.interlock import Interlock, high, low, off, on


class FakeClock:
    def __init__(self, start: float = 0.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeDevice:
    def __init__(
            self,
            name: str,
            *,
            active_level: Level = Level.HIGH,
            is_on: bool = False,
            clock: FakeClock,
    ) -> None:
        self._name = name
        self._active_level = active_level
        self._clock = clock
        self._level = active_level if is_on else active_level.inverted
        self._changed_at = clock()

    @property
    def name(self) -> str:
        return self._name

    @property
    def level(self) -> Level:
        return self._level

    @property
    def changed_at(self) -> float:
        return self._changed_at

    def is_on(self) -> bool:
        return self._level is self._active_level

    def is_off(self) -> bool:
        return not self.is_on()

    def is_high(self) -> bool:
        return self._level is Level.HIGH

    def is_low(self) -> bool:
        return self._level is Level.LOW

    def set_level(self, level: Level) -> None:
        if level is not self._level:
            self._level = level
            self._changed_at = self._clock()

    def set_on(self, value: bool) -> None:
        self.set_level(self._active_level if value else self._active_level.inverted)


@pytest.fixture
def env():
    clock = FakeClock(0.0)
    devices = {
        "Cylinder 1+": FakeDevice("Cylinder 1+", active_level=Level.LOW, is_on=False, clock=clock),
        "Cylinder 1-": FakeDevice("Cylinder 1-", active_level=Level.HIGH, is_on=False, clock=clock),
        "Cylinder 2+": FakeDevice("Cylinder 2+", active_level=Level.LOW, is_on=False, clock=clock),
        "Cylinder 2-": FakeDevice("Cylinder 2-", active_level=Level.LOW, is_on=False, clock=clock),
        "Reed 1": FakeDevice("Reed 1", active_level=Level.LOW, is_on=False, clock=clock),
        "Safety Door": FakeDevice("Safety Door", active_level=Level.LOW, is_on=True, clock=clock),
    }
    interlock = Interlock(devices.__getitem__, clock=clock)
    return clock, devices, interlock


def test_startup_waits_for_hold_then_ready_immediately(env):
    clock, devices, il = env
    il.add_rule("Cylinder 1+", requires=[low("Cylinder 1-")], hold=1.0)

    # At t=0.0, Cylinder 1- is LOW since device creation (t=0.0) -> must wait 1.0s
    assert il.request_on("Cylinder 1+") is False
    assert il.is_pending("Cylinder 1+")
    assert il.ready_in("Cylinder 1+") == pytest.approx(1.0)
    assert il.next_deadline() == pytest.approx(1.0)

    clock.advance(0.6)
    assert il.ready_in("Cylinder 1+") == pytest.approx(0.4)
    assert not il.poll().has_actions

    clock.advance(0.4)
    result = il.poll()
    assert result.to_activate == ("Cylinder 1+",)
    assert not il.is_pending("Cylinder 1+")

    # Once hold has already elapsed, a fresh request activates immediately
    clock.advance(5.0)
    assert il.request_on("Cylinder 1+") is True
    assert not il.is_pending("Cylinder 1+")


def test_dropout_restarts_hold_timer_and_per_condition_hold(env):
    clock, devices, il = env
    clock.advance(5.0)  # t=5.0
    devices["Reed 1"].set_on(True)
    devices["Cylinder 1-"].set_on(True)  # HIGH
    clock.advance(1.0)  # t=6.0

    il.add_rule(
        "Cylinder 1+",
        requires=[
            low("Cylinder 1-"),
            high("Cylinder 2+"),
            high("Cylinder 2-"),
            on("Reed 1", hold=0.2),
        ],
        hold=1.0,
    )

    # Simulate exclusive turning Cylinder 1- OFF at t=6.0
    devices["Cylinder 1-"].set_on(False)
    assert il.request_on("Cylinder 1+") is False
    assert il.ready_in("Cylinder 1+") == pytest.approx(1.0)

    # t=6.5: Cylinder 2+ drops LOW -> unmet, ready_in is None
    clock.advance(0.5)
    devices["Cylinder 2+"].set_level(Level.LOW)
    assert il.ready_in("Cylinder 1+") is None
    status = il.status("Cylinder 1+")
    assert status["pending"] is True
    assert "waiting for Cylinder 2+ == HIGH" in status["reasons"]

    # t=6.7: Cylinder 2+ returns HIGH -> hold restarts, ready at t=7.7
    clock.advance(0.2)
    devices["Cylinder 2+"].set_level(Level.HIGH)
    assert il.ready_time("Cylinder 1+") == pytest.approx(7.7)
    assert il.ready_in("Cylinder 1+") == pytest.approx(1.0)
    assert any("holding Cylinder 2+ == HIGH" in r for r in il.status("Cylinder 1+")["reasons"])

    clock.advance(0.9)  # t=7.6
    assert il.poll().to_activate == ()

    clock.advance(0.1)  # t=7.7
    assert il.poll().to_activate == ("Cylinder 1+",)

    # Per-condition shorter hold (0.2s) on Reed 1
    clock.advance(2.0)  # t=9.7
    devices["Reed 1"].set_on(False)
    clock.advance(0.1)  # t=9.8
    devices["Reed 1"].set_on(True)  # ready at t=10.0
    assert il.request_on("Cylinder 1+") is False
    assert il.ready_in("Cylinder 1+") == pytest.approx(0.2)

    clock.advance(0.2)  # t=10.0
    assert il.poll().to_activate == ("Cylinder 1+",)


def test_repeat_request_on_does_not_reset_timeout(env):
    clock, devices, il = env
    il.add_rule("Cylinder 1+", requires=[on("Reed 1")], hold=0.5, timeout=2.0)

    assert il.request_on("Cylinder 1+") is False  # expires at t=2.0
    clock.advance(1.5)
    assert il.request_on("Cylinder 1+") is False  # must not reset timeout
    assert il.status("Cylinder 1+")["expires_in"] == pytest.approx(0.5)
    assert il.next_deadline() == pytest.approx(2.0)

    clock.advance(0.5)  # t=2.0
    result = il.poll()
    assert result.timed_out == ("Cylinder 1+",)
    assert not il.is_pending("Cylinder 1+")


def test_cancel_and_exclusive_peer_cancellation(env):
    clock, devices, il = env
    il.add_exclusive("Cylinder 1+", "Cylinder 1-")
    il.add_rule("Cylinder 1+", requires=[on("Reed 1")], hold=1.0)

    il.request_on("Cylinder 1+")
    assert il.is_pending("Cylinder 1+")

    assert il.cancel_exclusive_peers("Cylinder 1-") == ("Cylinder 1+",)
    assert not il.is_pending("Cylinder 1+")

    # Direct cancel returns False when nothing is pending
    assert il.cancel("Cylinder 1+") is False


def test_trip_per_condition_and_rule_override_with_latching(env):
    clock, devices, il = env
    clock.advance(5.0)
    devices["Reed 1"].set_on(True)
    clock.advance(2.0)

    # Rule-level trip=True with Reed 1 explicitly overriding to trip=False
    il.add_rule(
        "Cylinder 1+",
        requires=[
            on("Reed 1", hold=0.2, trip=False),
            on("Safety Door"),
        ],
        hold=1.0,
        trip=True,
    )

    assert il.request_on("Cylinder 1+") is True
    devices["Cylinder 1+"].set_on(True)

    # Reed 1 turning OFF during cylinder stroke must NOT trip
    devices["Reed 1"].set_on(False)
    assert il.poll().to_trip == {}

    # Safety Door opening MUST trip
    devices["Safety Door"].set_on(False)
    result = il.poll()
    assert "Cylinder 1+" in result.to_trip
    assert il.tripped_by("Cylinder 1+") == ("Safety Door == ON",)

    # Latching: turning Safety Door back ON does NOT auto-restart output
    devices["Cylinder 1+"].set_on(False)
    devices["Safety Door"].set_on(True)
    clock.advance(5.0)
    result = il.poll()
    assert result.to_activate == ()
    assert il.tripped_by("Cylinder 1+") == ("Safety Door == ON",)

    # Fresh ON request clears trip state
    il.request_on("Cylinder 1+")
    assert il.tripped_by("Cylinder 1+") == ()


def test_registration_validation_errors(env):
    _, _, il = env

    with pytest.raises(ValueError, match="Unknown device"):
        il.add_rule("Cylinder 1+", requires=[on("Ghost")])

    with pytest.raises(ValueError, match="Unknown device"):
        il.add_rule("Ghost", requires=[on("Reed 1")])

    with pytest.raises(ValueError, match="Duplicate or conflicting"):
        il.add_rule("Cylinder 1+", requires=[high("Cylinder 2+"), high("Cylinder 2+")])

    with pytest.raises(ValueError, match="Duplicate or conflicting"):
        il.add_rule("Cylinder 1+", requires=[high("Cylinder 2+"), low("Cylinder 2+")])

    with pytest.raises(ValueError, match="cannot reference itself"):
        il.add_rule("Cylinder 1+", requires=[off("Cylinder 1+")])

    with pytest.raises(ValueError, match="at least one condition"):
        il.add_rule("Cylinder 1+", requires=[])

    with pytest.raises(ValueError):
        il.add_exclusive("Cylinder 1+")

    with pytest.raises(ValueError):
        il.add_exclusive("Cylinder 1+", "Cylinder 1+")

    with pytest.raises(ValueError, match="Unknown device"):
        il.add_exclusive("Cylinder 1+", "Ghost")

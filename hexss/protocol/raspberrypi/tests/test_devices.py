import pytest
from gpiozero.pins.mock import MockFactory

from hexss.protocol.raspberrypi.devices import DigitalInput, DigitalOutput
from hexss.protocol.raspberrypi.enums import Edge, EventType, Level


class FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def factory():
    f = MockFactory()
    yield f
    f.close()


@pytest.fixture
def clock():
    return FakeClock(100.0)


def test_input_pull_up_active_low(factory, clock):
    events = []
    btn = DigitalInput(
        17,
        name="Start",
        pull_up=True,
        pin_factory=factory,
        on_event=events.append,
        clock=clock,
    )

    assert btn.name == "Start"
    assert btn.pin_number == 17
    assert btn.active_level is Level.LOW
    assert btn.is_high() and not btn.is_low()
    assert btn.is_off() and not btn.is_on()
    assert btn.changed_at == 100.0
    assert events == []

    clock.advance(2.5)
    btn.pin.drive_low()
    assert btn.is_low() and not btn.is_high()
    assert btn.is_on() and not btn.is_off()
    assert btn.changed_at == 102.5
    assert len(events) == 1
    assert events[0].event_type is EventType.PRESSED
    assert events[0].value == 1
    assert events[0].level is Level.LOW
    assert events[0].edge is Edge.FALLING
    assert events[0].device is btn
    assert events[0].address == 17

    # Driving same level again must not update changed_at or emit duplicate event
    clock.advance(4.0)
    btn.pin.drive_low()
    assert btn.changed_at == 102.5
    assert len(events) == 1

    clock.advance(1.5)
    btn.pin.drive_high()
    assert btn.is_high() and btn.is_off()
    assert btn.changed_at == 108.0
    assert len(events) == 2
    assert events[1].event_type is EventType.RELEASED
    assert events[1].value == 0
    assert events[1].level is Level.HIGH
    assert events[1].edge is Edge.RISING

    btn.close()


def test_input_pull_down_active_high(factory, clock):
    events = []
    sensor = DigitalInput(
        18,
        name="Reed",
        pull_up=False,
        pin_factory=factory,
        on_event=events.append,
        clock=clock,
    )

    assert sensor.active_level is Level.HIGH
    assert sensor.is_low() and sensor.is_off()

    clock.advance(1.0)
    sensor.pin.drive_high()
    assert sensor.is_high() and sensor.is_on()
    assert sensor.changed_at == 101.0
    assert len(events) == 1
    assert events[0].event_type is EventType.PRESSED
    assert events[0].value == 1
    assert events[0].level is Level.HIGH
    assert events[0].edge is Edge.RISING

    clock.advance(1.0)
    sensor.pin.drive_low()
    assert sensor.is_low() and sensor.is_off()
    assert sensor.changed_at == 102.0
    assert len(events) == 2
    assert events[1].event_type is EventType.RELEASED
    assert events[1].level is Level.LOW
    assert events[1].edge is Edge.FALLING

    sensor.close()


def test_input_floating_with_explicit_active_state(factory, clock):
    events = []
    sensor = DigitalInput(
        19,
        name="ExternalPull",
        pull_up=None,
        active_state=True,
        pin_factory=factory,
        on_event=events.append,
        clock=clock,
    )

    assert sensor.active_level is Level.HIGH
    sensor.pin.drive_high()
    assert sensor.is_on() and sensor.is_high()
    assert len(events) == 1
    assert events[0].edge is Edge.RISING

    sensor.close()


def test_output_active_low_polarity_and_changed_at(factory, clock):
    events = []
    relay = DigitalOutput(
        23,
        name="Cylinder 1+",
        active_high=False,
        initial_value=False,
        pin_factory=factory,
        on_event=events.append,
        clock=clock,
    )

    assert relay.active_level is Level.LOW
    assert relay.is_high() and relay.is_off()
    assert relay.changed_at == 100.0
    assert events == []

    # on() -> physical LOW
    clock.advance(3.0)
    relay.on()
    assert relay.is_low() and relay.is_on()
    assert relay.changed_at == 103.0
    assert len(events) == 1
    assert events[0].event_type is EventType.ON
    assert events[0].value == 1
    assert events[0].level is Level.LOW
    assert events[0].edge is Edge.FALLING

    # Calling on() again when already ON must not update changed_at or emit
    clock.advance(2.0)
    relay.on()
    assert relay.changed_at == 103.0
    assert len(events) == 1

    # high() on active-low output -> logical OFF
    clock.advance(1.0)
    relay.high()
    assert relay.is_high() and relay.is_off()
    assert relay.changed_at == 106.0
    assert len(events) == 2
    assert events[1].event_type is EventType.OFF
    assert events[1].value == 0
    assert events[1].level is Level.HIGH
    assert events[1].edge is Edge.RISING

    # low() on active-low output -> logical ON
    clock.advance(1.0)
    relay.low()
    assert relay.is_low() and relay.is_on()
    assert relay.changed_at == 107.0
    assert len(events) == 3

    # value property & toggle() go through _write()
    clock.advance(1.0)
    relay.value = 0
    assert relay.is_off() and relay.is_high()
    assert len(events) == 4

    clock.advance(1.0)
    relay.toggle()
    assert relay.is_on() and relay.is_low()
    assert len(events) == 5

    relay.close()


def test_output_active_high_and_blink(factory, clock):
    events = []
    lamp = DigitalOutput(
        24,
        name="Lamp",
        active_high=True,
        initial_value=False,
        pin_factory=factory,
        on_event=events.append,
        clock=clock,
    )

    assert lamp.active_level is Level.HIGH
    assert lamp.is_low() and lamp.is_off()

    lamp.high()
    assert lamp.is_high() and lamp.is_on()
    assert events[-1].edge is Edge.RISING

    lamp.low()
    assert lamp.is_low() and lamp.is_off()
    assert events[-1].edge is Edge.FALLING

    events.clear()
    lamp.blink(on_time=0.01, off_time=0.01, n=2, background=False)
    assert [e.event_type for e in events] == [
        EventType.ON,
        EventType.OFF,
        EventType.ON,
        EventType.OFF,
    ]

    lamp.close()


def test_output_write_guard_pending_toggle_and_direct_write(factory, clock):
    pending = False
    guard_calls = []
    events = []

    def guard(dev, target_on):
        nonlocal pending
        guard_calls.append(target_on)
        if target_on:
            pending = True
            return False
        pending = False
        return True

    valve = DigitalOutput(
        25,
        name="Valve",
        active_high=False,
        pin_factory=factory,
        on_event=events.append,
        clock=clock,
    )
    valve.set_write_guard(guard)
    valve.set_pending_provider(lambda: pending)

    clock.advance(1.0)
    valve.on()
    assert valve.is_pending()
    assert valve.is_off()
    assert valve.changed_at == 100.0
    assert events == []
    assert guard_calls == [True]

    # toggle() during pending cancels pending instead of requesting ON
    clock.advance(1.0)
    valve.toggle()
    assert not valve.is_pending()
    assert valve.is_off()
    assert guard_calls == [True, False]
    assert events == []

    # high() on active-low output passes through as OFF and cancels pending
    valve.on()
    assert valve.is_pending()
    valve.high()
    assert not valve.is_pending()
    assert valve.is_off()

    # blink() is blocked on guarded output
    with pytest.raises(RuntimeError):
        valve.blink(on_time=0.01, off_time=0.01, n=1, background=False)

    # _write_direct() bypasses guard and emits event
    clock.advance(2.0)
    valve._write_direct(True)
    assert valve.is_on() and valve.is_low()
    assert valve.changed_at == 104.0
    assert len(events) == 1
    assert events[0].event_type is EventType.ON

    valve.close()


def test_listener_exception_does_not_block_other_listeners(factory, clock):
    received = []

    def broken(_event):
        raise RuntimeError("boom")

    btn = DigitalInput(26, name="Btn", pull_up=True, pin_factory=factory, clock=clock)
    btn.add_event_listener(broken)
    btn.add_event_listener(received.append)

    btn.pin.drive_low()
    assert len(received) == 1
    assert received[0].event_type is EventType.PRESSED

    btn.close()

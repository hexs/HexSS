import threading
import time

import pytest
from gpiozero.pins.mock import MockFactory

from hexss.protocol.raspberrypi import (
    EventType,
    IOController,
    high,
    low,
    off,
    on,
)


def wait_until(predicate, *, timeout: float = 1.5, step: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return predicate()


@pytest.fixture
def io():
    factory = MockFactory()
    controller = IOController(pin_factory=factory)
    yield controller
    controller.close()
    factory.close()


def test_duplicate_name_and_pin_rejected(io):
    btn = io.add_input("Btn1", 17, pull_up=True)

    with pytest.raises(ValueError, match="Duplicate device name"):
        io.add_input("Btn1", 18, pull_up=True)

    with pytest.raises(ValueError, match="Duplicate pin"):
        io.add_output("Relay1", 17, active_high=False)

    assert "Relay1" not in io
    assert not btn.closed


def test_event_ordering_and_callback_error_isolation(io):
    btn = io.add_input("Btn", 17, pull_up=True)
    received = []

    def broken(_event):
        raise RuntimeError("callback crash")

    io.on_change(broken)
    io.on_change(lambda ev: received.append((ev.name, ev.event_type)))

    btn.pin.drive_low()
    btn.pin.drive_high()
    btn.pin.drive_low()

    assert wait_until(lambda: len(received) == 3)
    assert received == [
        ("Btn", EventType.ON),
        ("Btn", EventType.OFF),
        ("Btn", EventType.ON),
    ]


def test_exclusive_and_interlock_wait_dropout_and_activate(io):
    c1p = io.add_output("Cylinder 1+", 23, active_high=False)
    c1m = io.add_output("Cylinder 1-", 24, active_high=False)
    c2p = io.add_output("Cylinder 2+", 25, active_high=False)
    reed = io.add_input("Reed 1", 17, pull_up=True)

    io.exclusive("Cylinder 1+", "Cylinder 1-")
    io.interlock(
        "Cylinder 1+",
        requires=[
            off("Cylinder 1-"),
            off("Cylinder 2+"),
            on("Reed 1", hold=0.05),
        ],
        hold=0.15,
    )

    c1m.on()
    reed.pin.drive_low()
    time.sleep(0.18)

    # Ordering Cylinder 1+ ON immediately turns Cylinder 1- OFF and waits hold
    c1p.on()
    assert c1m.is_off()
    assert c1p.is_off()
    assert c1p.is_pending()
    assert io.ready_in("Cylinder 1+") is not None

    # Condition drops mid-wait -> ready_in becomes None
    time.sleep(0.06)
    c2p.on()
    assert io.ready_in("Cylinder 1+") is None
    assert c1p.is_off() and c1p.is_pending()

    # Restore condition -> hold restarts for full 0.15s
    time.sleep(0.05)
    c2p.off()
    time.sleep(0.07)
    assert c1p.is_off()

    assert wait_until(lambda: c1p.is_on(), timeout=0.5)
    assert not c1p.is_pending()


def test_cancel_pending_via_off_toggle_high_and_opposite_exclusive(io):
    c1p = io.add_output("Cylinder 1+", 23, active_high=False)
    c1m = io.add_output("Cylinder 1-", 24, active_high=False)
    io.add_input("Reed 1", 17, pull_up=True)

    io.exclusive("Cylinder 1+", "Cylinder 1-")
    io.interlock("Cylinder 1+", requires=[on("Reed 1")], hold=0.2)

    # Cancel with off()
    c1p.on()
    assert c1p.is_pending()
    c1p.off()
    assert not c1p.is_pending()

    # Cancel with toggle()
    c1p.on()
    assert c1p.is_pending()
    c1p.toggle()
    assert not c1p.is_pending() and c1p.is_off()

    # Cancel active-low output with high()
    c1p.on()
    assert c1p.is_pending()
    c1p.high()
    assert not c1p.is_pending() and c1p.is_off()

    # Cancel by commanding mutually exclusive peer
    c1p.on()
    assert c1p.is_pending()
    c1m.on()
    assert not c1p.is_pending()
    assert c1m.is_on()


def test_timeout_cancels_pending_request(io):
    c1p = io.add_output("Cylinder 1+", 23, active_high=False)
    io.add_input("Reed 1", 17, pull_up=True)
    io.interlock("Cylinder 1+", requires=[on("Reed 1")], hold=0.05, timeout=0.12)

    c1p.on()
    assert c1p.is_pending()
    assert wait_until(lambda: not c1p.is_pending(), timeout=0.5)
    assert c1p.is_off()


def test_run_trip_and_latching_behavior(io):
    c1p = io.add_output("Cylinder 1+", 23, active_high=False)
    door = io.add_input("Safety Door", 17, pull_up=True)
    reed = io.add_input("Reed 1", 18, pull_up=True)

    door.pin.drive_low()
    reed.pin.drive_low()
    io.interlock(
        "Cylinder 1+",
        requires=[
            on("Reed 1", trip=False),
            on("Safety Door", trip=True),
        ],
        hold=0.02,
    )
    time.sleep(0.05)

    c1p.on()
    assert c1p.is_on()

    # Permissive-only sensor drops during stroke -> stays ON
    reed.pin.drive_high()
    time.sleep(0.05)
    assert c1p.is_on()

    # Repeated on() while already ON must not put it into pending
    c1p.on()
    assert c1p.is_on() and not c1p.is_pending()

    # Safety Door opens -> trips OFF immediately
    door.pin.drive_high()
    assert wait_until(lambda: c1p.is_off(), timeout=0.5)

    snap = io.snapshot()
    row = next(d for d in snap["devices"] if d["name"] == "Cylinder 1+")
    assert row["tripped_by"] == ["Safety Door == ON"]

    # Closing door again must NOT auto-restart output (latching)
    door.pin.drive_low()
    reed.pin.drive_low()
    time.sleep(0.08)
    assert c1p.is_off()


def test_when_single_and_simultaneous_within(io):
    btn_l = io.add_input("Btn L", 5, pull_up=True)
    btn_r = io.add_input("Btn R", 6, pull_up=True)
    single_hits = []
    both_hits = []

    io.when("Btn L", EventType.PRESSED, lambda e: single_hits.append(e.name))
    io.when(
        ["Btn L", "Btn R"],
        EventType.PRESSED,
        lambda: both_hits.append("both"),
        within=0.15,
    )

    # Press both within window -> triggers
    btn_l.pin.drive_low()
    time.sleep(0.04)
    btn_r.pin.drive_low()
    assert wait_until(lambda: len(both_hits) == 1)
    assert single_hits == ["Btn L"]

    # Release and re-press only Btn R while Btn L stays held -> no re-trigger
    btn_r.pin.drive_high()
    time.sleep(0.02)
    btn_r.pin.drive_low()
    time.sleep(0.05)
    assert len(both_hits) == 1

    # Release both, press outside window -> no trigger
    btn_l.pin.drive_high()
    btn_r.pin.drive_high()
    time.sleep(0.03)
    btn_l.pin.drive_low()
    time.sleep(0.20)
    btn_r.pin.drive_low()
    time.sleep(0.05)
    assert len(both_hits) == 1

    # Release both, press inside window -> triggers 2nd time
    btn_l.pin.drive_high()
    btn_r.pin.drive_high()
    time.sleep(0.02)
    btn_l.pin.drive_low()
    time.sleep(0.03)
    btn_r.pin.drive_low()
    assert wait_until(lambda: len(both_hits) == 2)


def test_when_without_within_rearms_when_any_button_released(io):
    door = io.add_input("Door", 5, pull_up=True)
    start = io.add_input("Start", 6, pull_up=True)
    hits = []

    io.when(["Door", "Start"], EventType.ON, lambda: hits.append(1))

    door.pin.drive_low()
    time.sleep(0.03)
    start.pin.drive_low()
    assert wait_until(lambda: len(hits) == 1)

    # Keep Door ON, release & press Start again -> triggers 2nd time
    start.pin.drive_high()
    time.sleep(0.02)
    start.pin.drive_low()
    assert wait_until(lambda: len(hits) == 2)


def test_wait_for_change_and_snapshot_for_sse(io):
    btn = io.add_input("Btn", 17, pull_up=True)
    v0 = io.version
    versions = []

    t = threading.Thread(target=lambda: versions.append(io.wait_for_change(v0, timeout=1.0)))
    t.start()
    time.sleep(0.03)
    btn.pin.drive_low()
    t.join(timeout=1.0)

    assert len(versions) == 1
    assert versions[0] > v0

    snap = io.snapshot()
    assert snap["devices"][0]["name"] == "Btn"
    assert snap["devices"][0]["level"] == "LOW"
    assert snap["devices"][0]["is_on"] is True

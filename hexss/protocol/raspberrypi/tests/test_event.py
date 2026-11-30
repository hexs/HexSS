import pytest

from hexss.protocol.raspberrypi.enums import Edge, EventType, Level
from hexss.protocol.raspberrypi.event import Event, Events, GPIOEvent, Match


def test_enums_semantics_and_aliases():
    assert Level.LOW == 0
    assert Level.HIGH == 1
    assert Level.HIGH.inverted is Level.LOW
    assert Level.LOW.inverted is Level.HIGH
    assert Level.from_bool(True) is Level.HIGH
    assert Level.from_bool(False) is Level.LOW

    assert Edge.from_levels(Level.LOW, Level.HIGH) is Edge.RISING
    assert Edge.from_levels(Level.HIGH, Level.LOW) is Edge.FALLING
    assert Edge.from_levels(Level.HIGH, Level.HIGH) is None

    assert EventType.PRESSED is EventType.ON
    assert EventType.RELEASED is EventType.OFF
    assert EventType.ON.as_int == 1
    assert EventType.OFF.as_int == 0
    assert EventType.from_bool(True) is EventType.ON
    assert EventType.from_bool(False) is EventType.OFF


def test_event_value_and_type_sync():
    ev_on = Event("Start", 1, address=17, timestamp=10.0)
    assert ev_on.value == 1
    assert ev_on.event_type is EventType.ON
    assert ev_on.is_on and not ev_on.is_off

    ev_off = Event("Start", event_type=EventType.RELEASED, address=17)
    assert ev_off.value == 0
    assert ev_off.event_type is EventType.OFF
    assert ev_off.is_off and not ev_off.is_on

    with pytest.raises(ValueError):
        Event("Start")

    with pytest.raises(ValueError):
        Event("Start", value=1, event_type=EventType.OFF)


def test_gpio_event_carries_physical_fields():
    ev = GPIOEvent(
        name="Start",
        value=1,
        address=17,
        device="fake-device",
        level=Level.LOW,
        edge=Edge.FALLING,
        timestamp=5.0,
    )
    assert isinstance(ev, Event)
    assert ev.value == 1
    assert ev.event_type is EventType.PRESSED
    assert ev.level is Level.LOW
    assert ev.edge is Edge.FALLING
    assert ev.to_dict()["level"] == "LOW"
    assert ev.to_dict()["edge"] == "falling"


def test_match_by_name_address_and_fluent_value():
    ev = GPIOEvent("Start", 1, address=17, level=Level.LOW, edge=Edge.FALLING)

    assert Match("Start").matches(ev)
    assert Match(17).matches(ev)
    assert Match(name="Start", address=17).value(1).matches(ev)
    assert Match("Start").pressed().level(Level.LOW).edge(Edge.FALLING).matches(ev)

    assert not Match("Stop").matches(ev)
    assert not Match(18).matches(ev)
    assert not Match("Start").value(0).matches(ev)
    assert not Match("Start").level(Level.HIGH).matches(ev)
    assert not Match("Start").edge(Edge.RISING).matches(ev)

    # Fluent chaining must not mutate the base matcher
    base = Match("Start")
    m_on = base.value(1)
    m_off = base.value(0)
    assert m_on(ev) is True
    assert m_off(ev) is False
    assert base.expected_value is None


def test_events_matches_uses_latest_trigger():
    events = Events()
    events.append(Event("Btn1", 1, address=5, timestamp=1.0))

    assert events.matches(Match("Btn1").value(1))
    assert events.matches(Match(5).on())

    events.append(Event("Btn2", 1, address=6, timestamp=1.1))

    # Multi-matcher succeeds because Btn1 & Btn2 are ON and Btn2 is the latest trigger
    assert events.matches(Match("Btn1").value(1), Match("Btn2").value(1))
    assert events.matches(Match("Btn1").on(), Match(6).on(), within=0.2)
    assert not events.matches(Match("Btn1").on(), Match(6).on(), within=0.05)

    # Single matcher checks latest trigger (Btn2), so Btn1 alone does not match
    assert not events.matches(Match("Btn1").value(1))
    assert events.matches(Match("Btn1").value(1), require_latest=False)

    # Unrelated event must not re-trigger (Btn1, Btn2)
    events.append(Event("Other", 1, address=7, timestamp=1.15))
    assert not events.matches(Match("Btn1").on(), Match("Btn2").on())
    assert events.matches(Match("Btn1").on(), Match("Btn2").on(), require_latest=False)


def test_events_matches_invalidated_when_source_turns_off():
    events = Events()
    events.append(Event("Btn1", 1, address=5, timestamp=1.0))
    events.append(Event("Btn1", 0, address=5, timestamp=1.05))
    events.append(Event("Btn2", 1, address=6, timestamp=1.1))

    assert not events.matches(Match("Btn1").on(), Match("Btn2").on())
    assert events.matches(Match("Btn1").off(), Match("Btn2").on())


def test_events_distinct_sources_for_multiple_matchers():
    events = Events([Event("Btn1", 1, address=5, timestamp=1.0)])
    assert not events.matches(Match().value(1), Match().value(1))

    events.append(Event("Btn2", 1, address=6, timestamp=1.05))
    assert events.matches(Match().value(1), Match().value(1))

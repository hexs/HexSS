from __future__ import annotations

from enum import Enum, IntEnum
from typing import Optional


class Level(IntEnum):
    """Physical electrical signal level on a GPIO pin."""

    LOW = 0
    HIGH = 1

    @property
    def inverted(self) -> Level:
        return Level.LOW if self is Level.HIGH else Level.HIGH

    @classmethod
    def from_bool(cls, value: bool) -> Level:
        return cls.HIGH if value else cls.LOW


class Edge(str, Enum):
    """Physical electrical transition direction."""

    RISING = "rising"  # LOW -> HIGH
    FALLING = "falling"  # HIGH -> LOW

    def __str__(self) -> str:
        return self.value

    @classmethod
    def from_levels(cls, previous: Level, current: Level) -> Optional[Edge]:
        if previous is Level.LOW and current is Level.HIGH:
            return cls.RISING
        if previous is Level.HIGH and current is Level.LOW:
            return cls.FALLING
        return None


class EventType(str, Enum):
    """Logical (polarity-aware) state event."""

    ON = "on"
    OFF = "off"
    PRESSED = "on"
    RELEASED = "off"

    def __str__(self) -> str:
        return self.value

    @property
    def as_int(self) -> int:
        return 1 if self is EventType.ON else 0

    @classmethod
    def from_bool(cls, is_on: bool) -> EventType:
        return cls.ON if is_on else cls.OFF

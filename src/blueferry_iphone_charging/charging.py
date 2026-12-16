"""What the iPhone's battery domain means, and what the card says about it.

Two pure rules, without side effects:

:func:`parse` turns the battery domain (``com.apple.mobile.battery``) into
a :class:`Reading` with one of four states. Seen on an iPhone 15 with
iOS 27.3: the domain carries ``BatteryIsCharging``, ``ExternalConnected``,
``FullyCharged`` and ``BatteryCurrentCapacity``; at 86 % the phone reported
``ExternalConnected`` true with ``BatteryIsCharging`` false for a while (it
held its charge). Hence:

1. ``BatteryIsCharging`` true: ``charging``.
2. ``ExternalConnected`` false: ``unplugged``.
3. ``FullyCharged`` true: ``full``.
4. ``ExternalConnected`` true: ``plugged`` (plugged in, not charging).
5. Anything else (no charging flag, or "not charging" without knowing
   whether power is connected) is no reading at all: never a guessed state.

The level (``BatteryCurrentCapacity``) is kept with the reading when it is a
whole number from 0 to 100, else it is unknown; it never decides the state.
BlueFerry shows the level exactly while its Bluetooth LE link to the iPhone
works, otherwise only the hands-free indicator in 20 % steps, so the card
offers this one as a fallback.

:func:`shown` decides how a reading ages. A reading is a moment, and the
plug can change any time, so:

- up to one interval (plus :data:`GRACE_SECONDS` for the attempt itself)
  the state is shown as it is;
- after that, with how old it is ("seen 12 min ago");
- once the iPhone has not answered for :func:`reachable_limit` (three
  intervals, at least :data:`STALE_FLOOR_SECONDS`), it is "not reachable"
  instead of an old state. The same holds when it never answered since the
  link was picked up.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

CHARGING = "charging"
FULL = "full"
PLUGGED = "plugged"
UNPLUGGED = "unplugged"
STATES = (CHARGING, FULL, PLUGGED, UNPLUGGED)

#: Shown states beyond the four readings.
WAITING = "waiting"
UNREACHABLE = "unreachable"

GRACE_SECONDS = 90
STALE_FLOOR_SECONDS = 15 * 60
STALE_INTERVALS = 3


@dataclass(frozen=True, slots=True)
class Reading:
    """The iPhone's charging flags as it answered them, and its level."""

    charging: bool
    external: bool | None
    full: bool | None
    #: ``BatteryCurrentCapacity`` in percent, None when missing or odd.
    level: int | None = None

    @property
    def state(self) -> str:
        return state_of(self.charging, self.external, self.full) or ""


def _flag(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def level_of(value: Any) -> int | None:
    """A battery level in percent: a whole number from 0 to 100, else None."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 <= value <= 100 else None


def state_of(charging: bool | None, external: bool | None, full: bool | None) -> str | None:
    if charging is True:
        return CHARGING
    if charging is None:
        return None
    if external is False:
        return UNPLUGGED
    if full is True:
        return FULL
    if external is True:
        return PLUGGED
    return None


def parse(values: Any) -> Reading | None:
    """A :class:`Reading` from the battery domain, None when it says too little."""
    if not isinstance(values, dict):
        return None
    charging = _flag(values.get("BatteryIsCharging"))
    external = _flag(values.get("ExternalConnected"))
    full = _flag(values.get("FullyCharged"))
    if charging is None or state_of(charging, external, full) is None:
        return None
    return Reading(charging, external, full, level_of(values.get("BatteryCurrentCapacity")))


@dataclass(frozen=True, slots=True)
class Sample:
    """One reading and when it arrived (monotonic seconds)."""

    reading: Reading
    taken_at: float
    #: ``usb`` or ``wifi``.
    transport: str = ""


@dataclass(frozen=True, slots=True)
class Shown:
    #: One of :data:`STATES`, :data:`WAITING` or :data:`UNREACHABLE`.
    state: str
    #: Seconds since the last answer; None without one.
    age: float | None
    #: Whether the card should say how old the reading is.
    aged: bool = False
    #: The flags of the reading shown, None while none is shown.
    reading: Reading | None = None


def reachable_limit(interval_seconds: float) -> float:
    return max(STALE_FLOOR_SECONDS, STALE_INTERVALS * interval_seconds)


def shown(sample: Sample | None, now: float, interval_seconds: float,
          since: float | None = None) -> Shown:
    """What to show at ``now``. ``since``: when the link was picked up (for
    an iPhone that never answered)."""
    limit = reachable_limit(interval_seconds)
    if sample is None:
        if since is not None and now - since > limit:
            return Shown(UNREACHABLE, None)
        return Shown(WAITING, None)
    age = max(0.0, now - sample.taken_at)
    if age > limit:
        return Shown(UNREACHABLE, age)
    return Shown(sample.reading.state, age, age > interval_seconds + GRACE_SECONDS,
                 sample.reading)

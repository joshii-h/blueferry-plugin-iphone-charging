"""The two pure rules: what the battery domain means, and how a reading ages."""
from __future__ import annotations

import pytest

from blueferry_iphone_charging.charging import (
    CHARGING,
    FULL,
    PLUGGED,
    UNPLUGGED,
    UNREACHABLE,
    WAITING,
    Reading,
    Sample,
    parse,
    reachable_limit,
    shown,
)

MINUTE = 60


def domain(charging=True, external=True, full=False, capacity=86) -> dict:
    values = {"BatteryCurrentCapacity": capacity, "BatteryIsCharging": charging,
              "ExternalConnected": external, "FullyCharged": full}
    return {key: value for key, value in values.items() if value is not None}


@pytest.mark.parametrize(("values", "state"), [
    (domain(), CHARGING),
    # Seen at 86 % on a real iPhone: on power, holding its charge.
    (domain(charging=False), PLUGGED),
    (domain(charging=False, full=True, capacity=100), FULL),
    (domain(charging=False, external=False), UNPLUGGED),
    # Full but unplugged is just unplugged.
    (domain(charging=False, external=False, full=True), UNPLUGGED),
    # The charging flag wins (e.g. a charger the phone does not count as external).
    (domain(charging=True, external=False), CHARGING),
    (domain(charging=True, external=None, full=None), CHARGING),
    (domain(charging=False, external=None, full=True), FULL),
])
def test_states(values, state) -> None:
    reading = parse(values)
    assert reading is not None and reading.state == state


@pytest.mark.parametrize("values", [
    None, [], "charging", {},
    domain(charging=None),                       # no charging flag
    domain(charging="yes"),                      # not a boolean
    domain(charging=1),
    domain(charging=False, external=None, full=None),   # power unknown: no guess
    domain(charging=False, external=None, full=False),
])
def test_too_little_is_no_reading(values) -> None:
    assert parse(values) is None


def test_the_level_is_kept_with_the_reading() -> None:
    assert parse(domain()) == Reading(True, True, False, 86)
    assert parse(domain(capacity=0)).level == 0
    assert parse(domain(charging=False, full=True, capacity=100)).level == 100


@pytest.mark.parametrize("capacity", [None, -1, 101, 86.5, "86", True, False, [86]])
def test_an_odd_level_is_unknown_but_the_state_stays(capacity) -> None:
    reading = parse(domain(capacity=capacity))
    assert reading is not None and reading.state == CHARGING and reading.level is None


# ---- ageing ------------------------------------------------------------------------------------

INTERVAL = 5 * MINUTE


def sample(state_values=None, at: float = 0.0) -> Sample:
    return Sample(parse(state_values or domain()), at, "usb")


def test_fresh_reading_is_shown_plainly() -> None:
    result = shown(sample(), 4 * MINUTE, INTERVAL)
    assert (result.state, result.aged) == (CHARGING, False)
    assert result.age == 4 * MINUTE and result.reading == Reading(True, True, False, 86)


def test_a_reading_older_than_the_interval_says_its_age() -> None:
    assert shown(sample(), INTERVAL + 60, INTERVAL).aged is False      # within the grace
    result = shown(sample(), 12 * MINUTE, INTERVAL)
    assert (result.state, result.aged, result.age) == (CHARGING, True, 12 * MINUTE)


def test_long_silence_is_not_reachable_rather_than_a_stale_state() -> None:
    assert reachable_limit(INTERVAL) == 15 * MINUTE
    assert shown(sample(), 15 * MINUTE, INTERVAL).state == CHARGING
    result = shown(sample(), 15 * MINUTE + 1, INTERVAL)
    assert result.state == UNREACHABLE and result.reading is None
    assert result.age == 15 * MINUTE + 1


def test_the_limit_grows_with_long_intervals() -> None:
    assert reachable_limit(2 * MINUTE) == 15 * MINUTE
    assert reachable_limit(30 * MINUTE) == 90 * MINUTE
    assert shown(sample(), 60 * MINUTE, 30 * MINUTE).state == CHARGING


def test_no_answer_yet() -> None:
    assert shown(None, 0, INTERVAL).state == WAITING
    assert shown(None, 10 * MINUTE, INTERVAL, since=0).state == WAITING
    result = shown(None, 16 * MINUTE, INTERVAL, since=0)
    assert result.state == UNREACHABLE and result.age is None

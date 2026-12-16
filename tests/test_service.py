"""The plugin process with fakes: card, ageing, polling, the setting, the
settings buttons, GetCharging and privacy."""
from __future__ import annotations

import json
import logging
import os

import pytest
from blueferry.plugin_api.manifest import parse_manifest
from blueferry.plugin_api.testing import inline_service
from blueferry_plugin_kit.testing import FakeHost
from fakes import (
    HOST_ID,
    OTHER_PHONE_UDID,
    PHONE_ADDRESS,
    PHONE_BT_ADDRESS,
    PHONE_NAME,
    PHONE_SERIAL,
    PHONE_UDID,
    PHONE_WIFI_MAC,
    SYSTEM_BUID,
    Clock,
    FakeSystemBus,
    fake_link,
)
from phone import FakePhone, FakeUsbmuxd
from test_avahi import tags_for

from blueferry_iphone_charging import manifest_text
from blueferry_iphone_charging.charging import Reading
from blueferry_iphone_charging.iphone import ChargeResult
from blueferry_iphone_charging.service import (
    CHARGING_INTERFACE,
    EARLY_SECONDS,
    ChargingService,
)
from blueferry_iphone_charging.store import LinkStore, Settings, SettingsStore

MINUTE = 60
PHONE_ADVERT = f"{PHONE_WIFI_MAC}@fe80::1"


class Env:
    def __init__(self, tmp_path, *, bus: FakeSystemBus | None = None, linked: bool = True,
                 mux: FakeUsbmuxd | None = None, wifi_dial=None, minutes: int | None = None,
                 results: list | None = None, disabled: bool = False) -> None:
        self.bus = bus or FakeSystemBus()
        self.clock = Clock()
        self.links = LinkStore(tmp_path / "data")
        self.settings = SettingsStore(tmp_path / "config")
        if linked:
            self.links.save(fake_link())
        if minutes is not None:
            self.settings.save(Settings(minutes))
        self.results: list[ChargeResult] = list(results or [])
        self.calls: list[tuple] = []
        self.browsers = 0
        self.disabled = disabled
        self.signals = 0

        def browser_factory(matcher, on_change):
            from blueferry_iphone_charging.avahi import PhoneBrowser

            self.browsers += 1
            return PhoneBrowser(self.bus, matcher, on_change)

        def scripted(link, endpoints):
            self.calls.append((link.udid, endpoints))
            if self.results:
                return self.results.pop(0)
            return ChargeResult("usb", "timeout")

        extra = {} if mux is not None else {"charge_read": scripted}
        self.service = inline_service(
            ChargingService, parse_manifest(manifest_text()),
            every=None, disabled=lambda: self.disabled, clock=self.clock,
            links=self.links, settings=self.settings, browser_factory=browser_factory,
            usbmux_connect=mux.connect if mux is not None else _no_usbmuxd,
            wifi_dial=wifi_dial, **extra,
        )
        self.host = FakeHost(self.service)
        self.service.Changed = self._signal
        self.service.start()

    def _signal(self) -> None:
        self.signals += 1

    def later(self, seconds: float) -> None:
        self.clock.now += seconds
        self.service.tick()

    def item(self) -> dict:
        (item,) = self.host.card_items()
        return item

    def charging(self) -> dict:
        return json.loads(self.host.call("GetCharging"))


def _no_usbmuxd():
    raise FileNotFoundError("no usbmuxd in tests")


def ok(charging=True, external=True, full=False, transport="usb", level=None) -> ChargeResult:
    return ChargeResult(transport, "ok", Reading(charging, external, full, level))


# ---- not linked, disabled ---------------------------------------------------------------------


def test_without_a_link_the_iphone_is_never_asked(tmp_path) -> None:
    env = Env(tmp_path, linked=False)
    env.later(60 * MINUTE)
    assert env.calls == [] and env.browsers == 0 and env.bus.calls == []
    item = env.item()
    assert item["id"] == "setup" and item["title"] == "No iPhone linked"
    assert "Link iPhone" in item["subtitle"]
    assert env.charging() == {"version": 1, "linked": False, "state": "unlinked",
                              "charging": None, "full": None, "external": None,
                              "percent": None, "age_seconds": None, "transport": None}
    assert env.host.status()["state"] == "unconfigured"


def test_disabled_in_blueferry_asks_nothing(tmp_path) -> None:
    env = Env(tmp_path, disabled=True)
    env.later(60 * MINUTE)
    assert env.calls == []
    assert env.item()["title"] == "Disabled in BlueFerry"
    assert env.charging()["state"] == "disabled"
    env.disabled = False
    env.later(30)
    assert len(env.calls) == 1


def test_a_damaged_link_is_reported_and_never_used(tmp_path) -> None:
    env = Env(tmp_path, linked=False)
    env.links.directory.mkdir(mode=0o700)
    env.links.path.write_bytes(b"garbage")
    env.links.path.chmod(0o600)
    env.later(MINUTE)
    assert env.calls == []
    assert env.item()["title"] == "The stored link is unusable"
    assert env.host.status()["state"] == "error"


# ---- the four states ---------------------------------------------------------------------------


@pytest.mark.parametrize(("result", "subtitle", "icon"), [
    (ok(), "charging", "blueferry-iphone-charging-symbolic"),
    (ok(charging=False, full=True), "fully charged", "blueferry-iphone-plugged-symbolic"),
    (ok(charging=False), "plugged in, not charging", "blueferry-iphone-plugged-symbolic"),
    (ok(charging=False, external=False), "not plugged in", "blueferry-iphone-symbolic"),
])
def test_states_on_the_card(tmp_path, result, subtitle, icon) -> None:
    env = Env(tmp_path, results=[result])
    item = env.item()
    assert (item["id"], item["title"], item["subtitle"], item["icon"]) == (
        "iphone", "iPhone", subtitle, icon)
    assert "glance" not in item
    assert "%" not in json.dumps(item)       # no level, no percentage


@pytest.mark.parametrize(("result", "subtitle"), [
    (ok(level=82), "82 % · charging"),
    (ok(charging=False, full=True, level=100), "100 % · fully charged"),
    (ok(charging=False, level=82), "82 % · plugged in, not charging"),
    (ok(charging=False, external=False, level=0), "0 % · not plugged in"),
])
def test_the_level_goes_with_the_state(tmp_path, result, subtitle) -> None:
    env = Env(tmp_path, results=[result])
    item = env.item()
    assert item["subtitle"] == subtitle and "glance" not in item
    assert env.host.status() == {"state": "ok", "detail": f"iPhone: {subtitle}"}


def test_an_old_level_says_its_age_and_goes_with_the_state(tmp_path) -> None:
    env = Env(tmp_path, results=[ok(level=82)])
    env.later(12 * MINUTE)
    assert env.item()["subtitle"] == "82 % · charging · seen 12 min ago"
    assert env.charging()["percent"] == 82
    env.later(4 * MINUTE)
    assert env.item()["subtitle"] == "not reachable"
    assert env.charging()["percent"] is None


def test_get_charging(tmp_path) -> None:
    env = Env(tmp_path, results=[ok(charging=False, level=82)])
    env.clock.now += 2 * MINUTE
    assert env.charging() == {"version": 1, "linked": True, "state": "plugged",
                              "charging": False, "full": False, "external": True,
                              "percent": 82, "age_seconds": 120, "transport": "usb"}


def test_get_charging_without_a_level(tmp_path) -> None:
    env = Env(tmp_path, results=[ok()])
    assert env.charging()["percent"] is None
    assert env.charging()["state"] == "charging"


def test_german(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("LANG", "de_CH.UTF-8")
    env = Env(tmp_path, results=[ok(charging=False, level=82)])
    assert env.item()["subtitle"] == "82 % · angeschlossen, lädt nicht"
    env.later(12 * MINUTE)
    assert env.item()["subtitle"] == "82 % · angeschlossen, lädt nicht · Stand vor 12 min"
    env.later(10 * MINUTE)
    assert env.item()["subtitle"] == "nicht erreichbar"


# ---- ageing ----------------------------------------------------------------------------------


def test_waiting_for_the_first_answer(tmp_path) -> None:
    env = Env(tmp_path)                 # the first read times out
    assert env.item()["subtitle"] == "waiting for the iPhone's first answer"
    assert env.host.status()["state"] == "busy"
    assert env.charging()["state"] == "waiting"


def test_an_old_reading_says_its_age(tmp_path) -> None:
    env = Env(tmp_path, results=[ok()])
    env.later(5 * MINUTE)               # this attempt fails
    assert env.item()["subtitle"] == "charging"
    env.later(7 * MINUTE)
    assert env.item()["subtitle"] == "charging · seen 12 min ago"
    assert env.charging()["age_seconds"] == 12 * MINUTE


def test_long_silence_is_not_reachable_rather_than_a_stale_state(tmp_path) -> None:
    env = Env(tmp_path, results=[ok()])
    env.later(16 * MINUTE)
    item = env.item()
    assert item["subtitle"] == "not reachable" and item["icon"] == "blueferry-iphone-symbolic"
    data = env.charging()
    assert data["state"] == "unreachable" and data["charging"] is None
    assert data["age_seconds"] == 16 * MINUTE
    assert env.host.status()["detail"] == "iPhone: not reachable"


def test_never_answered_becomes_not_reachable(tmp_path) -> None:
    env = Env(tmp_path)
    env.later(16 * MINUTE)
    assert env.item()["subtitle"] == "not reachable"
    assert env.charging()["age_seconds"] is None


def test_a_new_answer_replaces_the_old_state(tmp_path) -> None:
    env = Env(tmp_path, results=[ok(), ok(charging=False, external=False)])
    changes = env.host.card_changed
    env.later(5 * MINUTE)
    assert env.item()["subtitle"] == "not plugged in"
    assert env.host.card_changed == changes + 1 and env.signals >= 1


def test_a_failed_attempt_changes_nothing(tmp_path) -> None:
    env = Env(tmp_path, results=[ok()])
    before = (env.host.card_changed, env.item())
    env.results.append(ChargeResult("wifi", "timeout"))
    env.later(5 * MINUTE)
    assert (env.host.card_changed, env.item()) == before


def test_a_crashing_read_changes_nothing(tmp_path) -> None:
    env = Env(tmp_path, results=[ok()])

    def broken(link, endpoints):
        raise RuntimeError("bug")

    env.service._charge_read = broken
    env.later(5 * MINUTE)
    assert env.item()["subtitle"] == "charging"
    env.service._charge_read = lambda link, endpoints: ok(charging=False)
    env.later(5 * MINUTE)
    assert env.item()["subtitle"] == "plugged in, not charging"


# ---- polling ---------------------------------------------------------------------------------


def test_polls_at_the_interval_one_attempt_at_a_time(tmp_path) -> None:
    env = Env(tmp_path, minutes=10)
    assert len(env.calls) == 1                  # at once after the start
    env.later(5 * MINUTE)
    assert len(env.calls) == 1
    env.later(5 * MINUTE)
    assert len(env.calls) == 2
    env.later(MINUTE / 2)
    assert len(env.calls) == 2


def test_no_overlapping_attempts(tmp_path) -> None:
    env = Env(tmp_path)
    held: list = []
    env.service._start_worker = held.append     # the worker never runs
    env.later(10 * MINUTE)
    env.later(10 * MINUTE)
    assert len(held) == 1


def test_the_iphone_appearing_in_the_wifi_asks_again_soon(tmp_path) -> None:
    bus = FakeSystemBus()
    bus.adverts[PHONE_ADVERT] = (3, PHONE_ADDRESS, tags_for(HOST_ID))
    env = Env(tmp_path, bus=bus, results=[ChargeResult("", "unreachable"), ok()])
    assert len(env.calls) == 1 and env.calls[0][1] == ()
    bus.avahi_item(PHONE_ADVERT)
    assert len(env.calls) == 1                  # not twice within seconds
    env.later(EARLY_SECONDS)
    assert len(env.calls) == 2
    (endpoint,) = env.calls[1][1]
    assert endpoint.host == PHONE_ADDRESS
    assert env.item()["subtitle"] == "charging"
    env.later(EARLY_SECONDS)
    assert len(env.calls) == 2                  # then at the interval again


def test_unlinking_on_disk_forgets_the_state(tmp_path) -> None:
    env = Env(tmp_path, results=[ok()])
    env.links.forget()
    env.later(30)
    assert env.item()["id"] == "setup"
    calls = len(env.calls)
    env.later(60 * MINUTE)
    assert len(env.calls) == calls


def test_a_result_for_an_old_link_is_dropped(tmp_path) -> None:
    env = Env(tmp_path)

    def unlinked_meanwhile(link, endpoints):
        env.links.forget()                      # `unlink` while the read runs
        env.service.tick()
        return ok()

    env.service._charge_read = unlinked_meanwhile
    env.later(10 * MINUTE)
    assert env.item()["id"] == "setup"
    assert env.charging()["charging"] is None


def test_stays_alive_only_while_linked(tmp_path) -> None:
    env = Env(tmp_path)
    env.later(20 * MINUTE)
    assert env.service.last_activity == env.clock.now
    env = Env(tmp_path / "unlinked", linked=False)
    start = env.service.last_activity
    env.later(20 * MINUTE)
    env.host.call("GetCharging")
    assert env.service.last_activity == start


# ---- through the fake phone, end to end ------------------------------------------------------


@pytest.fixture
def phone():
    fake = FakePhone()
    yield fake
    fake.close()


@pytest.fixture
def mux(phone):
    fake = FakeUsbmuxd(phone)
    yield fake
    fake.close()


def test_end_to_end_over_the_cable(tmp_path, mux, phone) -> None:
    phone.battery = {"BatteryCurrentCapacity": 86, "BatteryIsCharging": False,
                     "ExternalConnected": True, "FullyCharged": False}
    env = Env(tmp_path, mux=mux)
    assert env.item()["subtitle"] == "86 % · plugged in, not charging"
    assert env.charging()["transport"] == "usb" and env.charging()["percent"] == 86


def test_end_to_end_over_wifi(tmp_path, phone) -> None:
    bus = FakeSystemBus()
    bus.adverts[PHONE_ADVERT] = (3, PHONE_ADDRESS, tags_for(HOST_ID))
    dialled = []

    def wifi_dial(endpoint, timeout):
        def dial(port):
            dialled.append(endpoint.host)
            return phone.dial(port)
        return dial

    mux = FakeUsbmuxd(phone)
    mux.devices.clear()                 # not on the cable
    try:
        env = Env(tmp_path, bus=bus, mux=mux, wifi_dial=wifi_dial)
        assert dialled == []            # the first read came before Avahi found it
        bus.avahi_item(PHONE_ADVERT)
        env.later(EARLY_SECONDS)
        assert dialled and set(dialled) == {PHONE_ADDRESS}
        assert env.item()["subtitle"] == "86 % · charging"
        assert env.charging()["transport"] == "wifi"
        assert ("lockdown", "StartService", None, None) in phone.log   # the heartbeat
    finally:
        mux.close()


def test_another_phone_is_never_read(tmp_path, mux, phone) -> None:
    phone.udid = OTHER_PHONE_UDID       # answers on the linked phone's way, but is not it
    env = Env(tmp_path, mux=mux)
    assert env.item()["subtitle"] == "waiting for the iPhone's first answer"
    assert ("lockdown", "GetValue", "com.apple.mobile.battery", None) not in phone.log


# ---- setting and settings buttons -------------------------------------------------------------


def test_the_interval_setting(tmp_path) -> None:
    env = Env(tmp_path)
    assert env.host.get_config() == {"values": {"check_minutes": 5, "show_level": True}}
    assert env.host.set_config({"check_minutes": 12}) == {"ok": True}
    assert env.settings.load() == Settings(12, True)
    reply = env.host.set_config({"check_minutes": 1})
    assert reply["ok"] is False and "check_minutes" in reply["errors"]
    env.later(10 * MINUTE)
    assert len(env.calls) == 1                  # 12 minutes now
    env.later(2 * MINUTE)
    assert len(env.calls) == 2


def test_the_level_can_be_switched_off(tmp_path) -> None:
    env = Env(tmp_path, results=[ok(charging=False, level=82)])
    assert env.item()["subtitle"] == "82 % · plugged in, not charging"
    changes = env.host.card_changed
    assert env.host.set_config({"show_level": False}) == {"ok": True}
    assert env.settings.load() == Settings(5, False)
    assert env.host.get_config()["values"]["show_level"] is False
    item = env.item()
    assert item["subtitle"] == "plugged in, not charging" and "%" not in json.dumps(item)
    assert env.host.card_changed == changes + 1
    assert env.host.status()["detail"] == "iPhone: plugged in, not charging"
    assert env.charging()["percent"] == 82      # other tools still get it
    reply = env.host.set_config({"show_level": "no"})
    assert reply["ok"] is False and "show_level" in reply["errors"]
    assert env.host.set_config({"show_level": True}) == {"ok": True}
    assert env.item()["subtitle"] == "82 % · plugged in, not charging"


def test_the_level_setting_is_read_at_the_start(tmp_path) -> None:
    settings = SettingsStore(tmp_path / "config")
    settings.save(Settings(5, False))
    env = Env(tmp_path, results=[ok(level=82)])
    assert env.item()["subtitle"] == "charging"


def test_link_and_unlink_buttons(tmp_path, mux, phone) -> None:
    env = Env(tmp_path, linked=False, mux=mux)
    assert env.item()["id"] == "setup"
    result = json.loads(env.host.call("RunConfigAction", "link_iphone"))
    assert result["ok"] is True and "linked" in result["message"]
    assert env.links.load() is not None
    # The link is picked up and read at once.
    assert env.item()["subtitle"] == "86 % · charging"
    assert env.host.status() == {"state": "ok", "detail": "iPhone: 86 % · charging"}
    result = json.loads(env.host.call("RunConfigAction", "allow_wifi"))
    assert result["ok"] is True and phone.wifi_connections is True
    result = json.loads(env.host.call("RunConfigAction", "unlink_iphone"))
    assert result["ok"] is True and phone.wifi_connections is False
    assert env.links.load() is None
    assert env.item()["id"] == "setup"


def test_link_button_without_a_phone(tmp_path, mux) -> None:
    mux.devices.clear()
    env = Env(tmp_path, linked=False, mux=mux)
    result = json.loads(env.host.call("RunConfigAction", "link_iphone"))
    assert result["ok"] is False and "cable" in result["message"]


def test_manifest() -> None:
    manifest = parse_manifest(manifest_text())
    assert manifest.id == "io.weirdware.blueferry.iphonecharging"
    assert manifest.name == "iPhone charging"
    assert [action.id for action in manifest.config_actions] == [
        "link_iphone", "allow_wifi", "unlink_iphone"]
    fields = {field.key: field for field in manifest.config}
    assert list(fields) == ["check_minutes", "show_level"]
    level = fields["show_level"]
    assert (level.type, level.default, level.group) == ("bool", True, "advanced")
    assert manifest.api_minor == 5
    assert CHARGING_INTERFACE == "io.github.joshii_h.BlueFerryCharging1"


# ---- privacy -----------------------------------------------------------------------------------


def test_logs_and_replies_carry_no_identifiers(tmp_path, mux, phone, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    bus = FakeSystemBus()
    bus.adverts[PHONE_ADVERT] = (3, PHONE_ADDRESS, tags_for(HOST_ID))
    env = Env(tmp_path, bus=bus, linked=False, mux=mux)
    env.host.call("RunConfigAction", "link_iphone")
    replies = [env.host.call("GetCharging"), json.dumps(env.host.status())]
    env.host.call("RunConfigAction", "allow_wifi")
    bus.avahi_item(PHONE_ADVERT)
    env.later(10 * MINUTE)
    env.later(20 * MINUTE)
    env.host.card_items()
    replies += [env.host.call("GetCharging"), json.dumps(env.host.status())]
    env.host.call("RunConfigAction", "unlink_iphone")
    record = fake_link().record
    secrets = [PHONE_UDID, PHONE_BT_ADDRESS, PHONE_WIFI_MAC, PHONE_ADDRESS, PHONE_SERIAL,
               PHONE_NAME, HOST_ID, SYSTEM_BUID, "fe80", os.fspath(env.links.path),
               record.host_private_key[40:80].decode(),
               record.device_certificate[40:80].decode()]
    env.host.assert_never_sent(*secrets)
    text = caplog.text + "\n".join(replies)
    for secret in secrets:
        assert secret.lower() not in text.lower(), secret
    # The level is passed on (a percentage identifies nothing).
    assert json.loads(replies[0])["percent"] == 86 and "86 %" in replies[1]

"""The command line: setup, status, and link/unlink/probe with a fake iPhone."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from fakes import (
    HOST_ID,
    PHONE_ADDRESS,
    PHONE_BT_ADDRESS,
    PHONE_NAME,
    PHONE_SERIAL,
    PHONE_UDID,
    PHONE_WIFI_MAC,
    FakeSystemBus,
    fake_link,
)
from phone import FakePhone, FakeUsbmuxd

from blueferry_iphone_charging import PLUGIN_ID
from blueferry_iphone_charging import __main__ as cli
from blueferry_iphone_charging.__main__ import install_activation, main
from blueferry_iphone_charging.store import LinkStore, Settings, SettingsStore

SECRETS = (PHONE_UDID, HOST_ID, PHONE_ADDRESS, PHONE_WIFI_MAC, PHONE_BT_ADDRESS,
           PHONE_BT_ADDRESS.lower(), PHONE_SERIAL, PHONE_NAME, "fe80")


def assert_private(text: str) -> None:
    for secret in SECRETS:
        assert secret not in text, secret


def test_setup_installs_activation() -> None:
    assert main(["setup"]) == 0
    data = Path(os.environ["XDG_DATA_HOME"])
    manifest = data / "blueferry" / "plugins" / f"{PLUGIN_ID}.plugin"
    service = data / "dbus-1" / "services" / (
        "io.weirdware.BlueFerry.Plugin.io.weirdware.blueferry.iphonecharging.service")
    assert manifest.is_file() and service.is_file()
    assert "serve" in service.read_text()


def test_activation_is_left_to_a_system_manifest(tmp_path: Path, monkeypatch) -> None:
    system = tmp_path / "system"
    (system / "blueferry" / "plugins").mkdir(parents=True)
    (system / "blueferry" / "plugins" / f"{PLUGIN_ID}.plugin").write_text("x")
    monkeypatch.setenv("XDG_DATA_DIRS", str(system))
    assert install_activation(tmp_path / "home") == []


# ---- status ----------------------------------------------------------------------------------


def reply(**values) -> str:
    data = {"version": 1, "linked": True, "state": "charging", "charging": True,
            "full": False, "external": True, "percent": None, "age_seconds": 30,
            "transport": "wifi"}
    data.update(values)
    return json.dumps(data)


def test_status_unlinked_and_not_running(tmp_path, capsys) -> None:
    assert cli.status(links=LinkStore(tmp_path / "d"), settings=SettingsStore(tmp_path / "c"),
                      fetch=lambda: None) == 0
    assert capsys.readouterr().out == (
        "iPhone linked: no\nCheck interval: 5 min\nLevel on the card: on\n"
        "Battery to BlueFerry: on\n"
        "Plugin: not running (`blueferry-iphone-charging probe` reads once)\n")


@pytest.mark.parametrize(("answer", "line"), [
    (reply(), "Card: charging\n"),
    (reply(state="plugged", charging=False, age_seconds=720),
     "Card: plugged in, not charging · seen 12 min ago\n"),
    (reply(percent=82), "Card: 82 % · charging\nLevel: 82 %\n"),
    (reply(state="plugged", charging=False, percent=82, age_seconds=720),
     "Card: 82 % · plugged in, not charging · seen 12 min ago\nLevel: 82 %\n"),
    # A reply without the key (plugin 0.1.0) or with an odd value: no level.
    (reply(percent=None).replace(', "percent": null', ""), "Card: charging\n"),
    (reply(percent=101), "Card: charging\n"),
    (reply(percent=True), "Card: charging\n"),
    (reply(state="unreachable", age_seconds=None), "Card: not reachable\n"),
    (reply(state="waiting", age_seconds=None), "Card: waiting for the iPhone's first answer\n"),
])
def test_status_with_the_running_plugin(tmp_path, capsys, answer, line) -> None:
    links = LinkStore(tmp_path / "d")
    links.save(fake_link(wifi_switched_on=True))
    assert cli.status(links=links, settings=SettingsStore(tmp_path / "c"),
                      fetch=lambda: answer) == 0
    out = capsys.readouterr().out
    assert out == ("iPhone linked: yes\nWi-Fi connections switched on by link: yes\n"
                   "Check interval: 5 min\nLevel on the card: on\n"
                   "Battery to BlueFerry: on\n" + line)
    assert_private(out)


def test_status_with_the_level_off_on_the_card(tmp_path, capsys) -> None:
    settings = SettingsStore(tmp_path / "c")
    settings.save(Settings(5, False))
    assert cli.status(links=LinkStore(tmp_path / "d"), settings=settings,
                      fetch=lambda: reply(percent=82)) == 0
    out = capsys.readouterr().out
    assert "Level on the card: off\nBattery to BlueFerry: on\nCard: charging\n" in out
    assert out.endswith("Level: 82 %\n")


def test_status_with_the_battery_report_off(tmp_path, capsys) -> None:
    settings = SettingsStore(tmp_path / "c")
    settings.save(Settings(5, True, False))
    assert cli.status(links=LinkStore(tmp_path / "d"), settings=settings,
                      fetch=lambda: None) == 0
    assert "Level on the card: on\nBattery to BlueFerry: off\n" in capsys.readouterr().out


def test_status_with_a_damaged_link_and_a_silent_plugin(tmp_path, capsys) -> None:
    links = LinkStore(tmp_path / "d")
    links.save(fake_link())
    links.path.write_bytes(b"damaged")

    def silent():
        raise TimeoutError("no answer")

    assert cli.status(links=links, settings=SettingsStore(tmp_path / "c"), fetch=silent) == 0
    out = capsys.readouterr().out
    assert "unusable" in out and "Plugin: no answer (TimeoutError)" in out


# ---- link, unlink, probe (the iPhone is faked) -------------------------------------------------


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


def no_usbmuxd():
    raise FileNotFoundError("no usbmuxd")


def test_link_asks_before_switching_wifi_on(tmp_path, mux, phone, capsys) -> None:
    links = LinkStore(tmp_path / "plugin")
    questions: list[str] = []

    def answer(question: str) -> str:
        questions.append(question)
        return "n"

    assert cli.link(links=links, connect=mux.connect, ask=answer) == 0
    out = capsys.readouterr().out
    assert links.load() is not None and phone.wifi_connections is False
    assert len(questions) == 1 and "Wi-Fi" in questions[0]
    assert "key to the iPhone" in out and str(links.path) in out
    assert "owner-only" in out and "unlink" in out
    assert_private(out)


def test_link_with_wifi_yes(tmp_path, mux, phone, capsys) -> None:
    links = LinkStore(tmp_path / "plugin")
    assert cli.link(links=links, connect=mux.connect, ask=lambda q: "y") == 0
    assert phone.wifi_connections is True and links.load().wifi_switched_on
    assert "Wi-Fi connections are on" in capsys.readouterr().out


def test_link_flags_skip_the_question(tmp_path, mux, phone) -> None:
    links = LinkStore(tmp_path / "plugin")

    def never(question: str) -> str:
        raise AssertionError("no question with --no-wifi")

    assert cli.link(wifi=False, links=links, connect=mux.connect, ask=never) == 0
    assert phone.wifi_connections is False
    assert cli.link(wifi=True, links=links, connect=mux.connect, ask=never) == 0
    assert phone.wifi_connections is True


def test_link_when_wifi_is_on_already(tmp_path, mux, phone, capsys) -> None:
    phone.wifi_connections = True
    links = LinkStore(tmp_path / "plugin")

    def never(question: str) -> str:
        raise AssertionError("nothing to ask")

    assert cli.link(links=links, connect=mux.connect, ask=never) == 0
    assert "already on" in capsys.readouterr().out


def test_link_without_a_phone(tmp_path, mux, capsys) -> None:
    mux.devices.clear()
    links = LinkStore(tmp_path / "plugin")
    assert cli.link(links=links, connect=mux.connect, ask=lambda q: "y") == 1
    assert "cable" in capsys.readouterr().err
    assert links.load() is None


def test_link_untrusted(tmp_path, mux, capsys) -> None:
    mux.records.clear()
    assert cli.link(links=LinkStore(tmp_path / "w"), connect=mux.connect,
                    ask=lambda q: "n") == 1
    assert "Trust" in capsys.readouterr().err


def test_unlink(tmp_path, mux, phone, capsys) -> None:
    links = LinkStore(tmp_path / "plugin")
    cli.link(wifi=True, links=links, connect=mux.connect, ask=lambda q: "n")
    capsys.readouterr()
    assert cli.unlink(links=links, connect=mux.connect) == 0
    out = capsys.readouterr().out
    assert "Deleted" in out and "switched off" in out
    assert links.load() is None and phone.wifi_connections is False
    assert cli.unlink(links=links, connect=mux.connect) == 0
    assert "No iPhone was linked" in capsys.readouterr().out


def test_unlink_off_the_cable_explains_what_stays(tmp_path, mux, phone, capsys) -> None:
    links = LinkStore(tmp_path / "plugin")
    cli.link(wifi=True, links=links, connect=mux.connect, ask=lambda q: "n")
    capsys.readouterr()
    assert cli.unlink(links=links, connect=no_usbmuxd) == 0
    out = capsys.readouterr().out
    assert "stay on" in out and "Reset Location & Privacy" in out


def probe_bus(*, advert: bool = True, avahi: bool = True) -> FakeSystemBus:
    from test_avahi import tags_for

    bus = FakeSystemBus(avahi=avahi)
    if advert:
        name = f"{PHONE_WIFI_MAC}@fe80::1"
        bus.adverts[name] = (3, PHONE_ADDRESS, tags_for(HOST_ID))
        bus.early_items.append(name)
    return bus


def linked(tmp_path) -> LinkStore:
    links = LinkStore(tmp_path / "plugin")
    links.save(fake_link())
    return links


def test_probe_over_usb(tmp_path, mux, phone, capsys) -> None:
    phone.battery = {"BatteryCurrentCapacity": 86, "BatteryIsCharging": False,
                     "ExternalConnected": True, "FullyCharged": False}
    bus = probe_bus()
    assert cli.probe("usb", links=linked(tmp_path), bus=bus, connect=mux.connect,
                     seconds=1) == 0
    out = capsys.readouterr().out
    assert out == ("Transport: usb\n"
                   "iPhone answered: yes\n"
                   "Charging: no\n"
                   "External power: yes\n"
                   "Fully charged: no\n"
                   "Level: 86 %\n"
                   "State: plugged in, not charging\n")
    assert bus.calls == []              # --via usb never browses the Wi-Fi


def test_probe_over_wifi(tmp_path, mux, phone, capsys) -> None:
    def wifi_dial(endpoint, timeout):
        assert endpoint.host == PHONE_ADDRESS
        return phone.dial

    assert cli.probe("wifi", links=linked(tmp_path), bus=probe_bus(), connect=mux.connect,
                     wifi_dial=wifi_dial, seconds=1) == 0
    out = capsys.readouterr().out
    assert out.startswith("Transport: wifi\n") and "State: charging" in out
    assert "Level: 86 %" in out
    assert mux.requests == []           # --via wifi never asks usbmuxd
    assert_private(out)


def test_probe_over_wifi_not_found(tmp_path, mux, capsys) -> None:
    assert cli.probe("wifi", links=linked(tmp_path), bus=probe_bus(avahi=False),
                     connect=mux.connect, seconds=1) == 1
    out = capsys.readouterr().out
    assert "not found (Avahi is not running)" in out
    assert "iPhone answered: no (unreachable)" in out


def test_probe_of_another_phone(tmp_path, mux, phone, capsys) -> None:
    phone.udid = "00008101-000000000000AAAA"
    assert cli.probe("usb", links=linked(tmp_path), bus=probe_bus(), connect=mux.connect,
                     seconds=1) == 1
    out = capsys.readouterr().out
    assert "iPhone answered: no (wrong-phone)" in out and "Charging" not in out


def test_probe_unreachable(tmp_path, capsys) -> None:
    assert cli.probe("any", links=linked(tmp_path), bus=probe_bus(advert=False),
                     connect=no_usbmuxd, seconds=0) == 1
    out = capsys.readouterr().out
    assert "Transport: none" in out and "iPhone answered: no (unreachable)" in out


def test_probe_without_a_link(tmp_path, capsys) -> None:
    assert cli.probe("any", links=LinkStore(tmp_path / "w"), bus=probe_bus(),
                     connect=no_usbmuxd, seconds=0) == 1
    assert "blueferry-iphone-charging link" in capsys.readouterr().out


def test_subcommands_are_registered() -> None:
    with pytest.raises(SystemExit):
        main(["probe", "--via", "bluetooth"])


def test_probe_with_an_odd_level(tmp_path, mux, phone, capsys) -> None:
    phone.battery = {"BatteryCurrentCapacity": "lots", "BatteryIsCharging": True,
                     "ExternalConnected": True, "FullyCharged": False}
    assert cli.probe("usb", links=linked(tmp_path), bus=probe_bus(), connect=mux.connect,
                     seconds=1) == 0
    out = capsys.readouterr().out
    assert "Level: unknown\n" in out and "State: charging" in out

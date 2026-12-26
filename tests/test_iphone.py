"""Reading the charging state, and link/unlink, against a fake phone behind
a fake usbmuxd (cable) or reached directly (Wi-Fi)."""
from __future__ import annotations

import logging

import pytest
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
    fake_link,
)
from phone import BATTERY, FakePhone, FakeUsbmuxd

from blueferry_iphone_charging import iphone
from blueferry_iphone_charging.charging import CHARGING, PLUGGED, UNPLUGGED, Reading
from blueferry_iphone_charging.iphone import Endpoint
from blueferry_iphone_charging.store import LinkStore

ENDPOINTS = (Endpoint(PHONE_ADDRESS, 0),)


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


class Wifi:
    """Wi-Fi as the reader sees it: endpoints, and a dial that reaches the fake phone."""

    def __init__(self, phone: FakePhone, reachable: bool = True) -> None:
        self.phone = phone
        self.reachable = reachable
        self.dialled: list[Endpoint] = []
        self.timeouts: list[float] = []

    def dial_for(self, endpoint: Endpoint, timeout: float):
        self.timeouts.append(timeout)

        def dial(port: int):
            self.dialled.append(endpoint)
            if not self.reachable:
                raise TimeoutError("asleep")
            return self.phone.dial(port)
        return dial


def read(mux: FakeUsbmuxd | None, wifi: Wifi | None = None, *, link=None,
         endpoints=ENDPOINTS):
    return iphone.read_charging(
        link or fake_link(),
        connect=mux.connect if mux is not None else _no_usbmuxd,
        endpoints=endpoints if wifi is not None else (),
        wifi_dial=wifi.dial_for if wifi is not None else None,
        timeout=2,
    )


def _no_usbmuxd():
    raise FileNotFoundError("no usbmuxd")


# ---- reading --------------------------------------------------------------------------------


def test_read_over_usb(mux: FakeUsbmuxd, phone: FakePhone) -> None:
    result = read(mux)
    assert result.outcome == "ok" and result.transport == "usb"
    assert result.reading == Reading(True, True, False, 86)
    assert result.reading.state == CHARGING
    gets = [entry for entry in phone.log if entry[:2] == ("lockdown", "GetValue")]
    # The identity check and one read of the battery domain, nothing else.
    assert gets == [("lockdown", "GetValue", None, "UniqueDeviceID"),
                    ("lockdown", "GetValue", BATTERY, None)]


def test_plugged_in_not_charging(mux: FakeUsbmuxd, phone: FakePhone) -> None:
    phone.battery = {"BatteryCurrentCapacity": 86, "BatteryIsCharging": False,
                     "ExternalConnected": True, "FullyCharged": False}
    assert read(mux).reading.state == PLUGGED


def test_read_over_wifi_answers_the_heartbeat(phone: FakePhone) -> None:
    phone.battery = {"BatteryIsCharging": False, "ExternalConnected": False,
                     "FullyCharged": False, "BatteryCurrentCapacity": 40}
    wifi = Wifi(phone)
    result = read(None, wifi)
    assert result.outcome == "ok" and result.transport == "wifi"
    assert result.reading.state == UNPLUGGED
    assert ("lockdown", "StartService", None, None) in phone.log
    assert wifi.dialled


def test_no_heartbeat_over_the_cable(mux: FakeUsbmuxd, phone: FakePhone) -> None:
    read(mux)
    assert not any(entry[:2] == ("lockdown", "StartService") for entry in phone.log)


def test_wifi_gets_more_patience_than_the_cable(phone: FakePhone) -> None:
    # Seen on a real iPhone: single steps over Wi-Fi took up to several seconds.
    wifi = Wifi(phone)
    assert read(None, wifi).outcome == "ok"
    assert wifi.timeouts and all(t == iphone.WIFI_TIMEOUT > 2 for t in wifi.timeouts)


def test_usb_is_preferred_over_wifi(mux: FakeUsbmuxd, phone: FakePhone) -> None:
    wifi = Wifi(phone)
    assert read(mux, wifi).transport == "usb"
    assert wifi.dialled == []


def test_at_most_two_wifi_addresses(phone: FakePhone) -> None:
    wifi = Wifi(phone, reachable=False)
    many = tuple(Endpoint(f"192.168.1.{n}") for n in range(10, 15))
    assert read(None, wifi, endpoints=many).outcome == "timeout"
    assert len(set(wifi.dialled)) == iphone.MAX_ENDPOINTS


@pytest.mark.parametrize("battery", [
    {"BatteryCurrentCapacity": 50},
    {"BatteryIsCharging": "yes", "ExternalConnected": True},
    {"BatteryIsCharging": False},
    {},
])
def test_too_little_is_incomplete(mux: FakeUsbmuxd, phone: FakePhone, battery) -> None:
    phone.battery = battery
    result = read(mux)
    assert result.outcome == "incomplete" and result.reading is None


def test_a_refused_battery_domain(mux: FakeUsbmuxd, phone: FakePhone) -> None:
    phone.battery = None
    assert read(mux).outcome == "refused:MissingValue"


def test_wifi_when_the_cable_does_not_reach_the_phone(phone: FakePhone) -> None:
    mux = FakeUsbmuxd(None)             # lists the phone, but Connect fails
    try:
        wifi = Wifi(phone)
        result = read(mux, wifi)
        assert result.outcome == "ok" and result.transport == "wifi" and wifi.dialled
    finally:
        mux.close()


def test_another_phone_on_the_cable_is_never_contacted(mux: FakeUsbmuxd,
                                                       phone: FakePhone) -> None:
    mux.devices[0]["Properties"]["SerialNumber"] = OTHER_PHONE_UDID
    result = read(mux)
    assert result.outcome == "unreachable" and result.transport == ""
    assert phone.log == []
    assert not any(r.get("MessageType") == "Connect" for r in mux.requests)


def test_the_phone_must_be_the_linked_one(mux: FakeUsbmuxd, phone: FakePhone) -> None:
    phone.udid = OTHER_PHONE_UDID
    result = read(mux)
    assert result.outcome == "wrong-phone" and result.reading is None
    # Its battery was never asked for.
    assert ("lockdown", "GetValue", BATTERY, None) not in phone.log


def test_a_sleeping_phone_over_wifi(phone: FakePhone) -> None:
    result = read(None, Wifi(phone, reachable=False))
    assert result.outcome == "timeout" and result.reading is None


def test_nothing_reachable() -> None:
    result = read(None)
    assert result.outcome == "unreachable" and result.transport == ""


def test_refused_session(mux: FakeUsbmuxd, phone: FakePhone) -> None:
    phone.host_id = "SOMEONE-ELSE"
    assert read(mux).outcome == "refused:InvalidHostID"


def test_a_pin_failure_does_not_fall_back_to_wifi(mux: FakeUsbmuxd, phone: FakePhone) -> None:
    phone.device_cert = "other"
    wifi = Wifi(phone)
    result = read(mux, wifi)
    assert (result.transport, result.outcome) == ("usb", "pin")
    assert wifi.dialled == []


# ---- link, Wi-Fi, unlink ---------------------------------------------------------------------


def test_link_stores_the_record_when_the_phone_reports_no_wifi_setting(
        mux: FakeUsbmuxd, phone: FakePhone, tmp_path) -> None:
    """An iPhone that never had EnableWifiConnections set answers MissingValue;
    that means off, it must not fail the link."""
    phone.wifi_reports = False
    links = LinkStore(tmp_path / "plugin")
    outcome = iphone.link_phone(links, connect=mux.connect, timeout=2)
    assert outcome.code == "linked" and outcome.wifi_on is None
    assert links.load() is not None
    assert phone.wifi_connections is False
    assert iphone.switch_wifi(links, True, connect=mux.connect, timeout=2) == "on"
    assert phone.wifi_connections is True


def test_link_stores_the_record(mux: FakeUsbmuxd, phone: FakePhone, tmp_path) -> None:
    links = LinkStore(tmp_path / "plugin")
    outcome = iphone.link_phone(links, connect=mux.connect, timeout=2)
    assert outcome.code == "linked" and outcome.wifi_on is False
    stored = links.load()
    assert stored is not None and stored.udid == PHONE_UDID and not stored.wifi_switched_on
    assert stored.record.wifi_mac == PHONE_WIFI_MAC
    assert phone.wifi_connections is False      # link alone never switches Wi-Fi on


@pytest.mark.parametrize(("change", "code"), [
    (lambda mux, phone: mux.devices.clear(), "no-phone"),
    (lambda mux, phone: mux.devices.append({
        "MessageType": "Attached", "DeviceID": 8,
        "Properties": {"SerialNumber": OTHER_PHONE_UDID, "ConnectionType": "USB"}}),
     "several-phones"),
    (lambda mux, phone: mux.records.clear(), "not-trusted"),
    (lambda mux, phone: setattr(phone, "device_cert", "other"), "pin"),
    (lambda mux, phone: setattr(mux, "available", False), "no-usbmuxd"),
])
def test_link_failures_store_nothing(mux, phone, tmp_path, change, code) -> None:
    change(mux, phone)
    links = LinkStore(tmp_path / "plugin")
    assert iphone.link_phone(links, connect=mux.connect, timeout=2).code == code
    assert links.load() is None


def test_relink_keeps_the_wifi_flag_of_the_same_phone(mux, phone, tmp_path) -> None:
    links = LinkStore(tmp_path / "plugin")
    iphone.link_phone(links, connect=mux.connect, timeout=2)
    iphone.switch_wifi(links, True, connect=mux.connect, timeout=2)
    assert iphone.link_phone(links, connect=mux.connect, timeout=2).wifi_on is True
    assert links.load().wifi_switched_on


def test_switch_wifi_on_and_unlink_switches_it_off(mux, phone, tmp_path) -> None:
    links = LinkStore(tmp_path / "plugin")
    iphone.link_phone(links, connect=mux.connect, timeout=2)
    assert iphone.switch_wifi(links, True, connect=mux.connect, timeout=2) == "on"
    assert phone.wifi_connections is True and links.load().wifi_switched_on
    outcome = iphone.unlink_phone(links, connect=mux.connect, timeout=2)
    assert outcome == ("unlinked", "off")
    assert phone.wifi_connections is False
    assert links.load() is None


def test_wifi_that_was_on_already_is_left_on(mux, phone, tmp_path) -> None:
    phone.wifi_connections = True
    links = LinkStore(tmp_path / "plugin")
    assert iphone.link_phone(links, connect=mux.connect, timeout=2).wifi_on is True
    assert iphone.switch_wifi(links, True, connect=mux.connect, timeout=2) == "already-on"
    assert not links.load().wifi_switched_on
    assert iphone.unlink_phone(links, connect=mux.connect, timeout=2) == ("unlinked", "")
    assert phone.wifi_connections is True


def test_unlink_without_the_cable_still_deletes(mux, phone, tmp_path) -> None:
    links = LinkStore(tmp_path / "plugin")
    iphone.link_phone(links, connect=mux.connect, timeout=2)
    iphone.switch_wifi(links, True, connect=mux.connect, timeout=2)
    mux.devices.clear()
    assert iphone.unlink_phone(links, connect=mux.connect, timeout=2) == (
        "unlinked", "not-on-cable")
    assert links.load() is None
    assert phone.wifi_connections is True


def test_unlink_without_a_link(tmp_path) -> None:
    assert iphone.unlink_phone(LinkStore(tmp_path / "w"), connect=_no_usbmuxd) == ("none", "")


def test_switch_wifi_needs_a_link_and_the_cable(mux, tmp_path) -> None:
    links = LinkStore(tmp_path / "plugin")
    assert iphone.switch_wifi(links, True, connect=mux.connect, timeout=2) == "not-linked"
    iphone.link_phone(links, connect=mux.connect, timeout=2)
    mux.devices.clear()
    assert iphone.switch_wifi(links, True, connect=mux.connect, timeout=2) == "not-on-cable"


def test_link_refuses_a_phone_that_is_not_the_listed_one(mux, phone, tmp_path) -> None:
    phone.udid = OTHER_PHONE_UDID
    links = LinkStore(tmp_path / "plugin")
    assert iphone.link_phone(links, connect=mux.connect, timeout=2).code == "wrong-phone"
    assert links.load() is None


def test_switch_wifi_refuses_another_phone_and_a_damaged_link(mux, phone, tmp_path) -> None:
    links = LinkStore(tmp_path / "plugin")
    iphone.link_phone(links, connect=mux.connect, timeout=2)
    phone.udid = OTHER_PHONE_UDID
    assert iphone.switch_wifi(links, True, connect=mux.connect, timeout=2) == "wrong-phone"
    assert phone.wifi_connections is False
    links.path.write_bytes(b"damaged")
    assert iphone.switch_wifi(links, True, connect=mux.connect, timeout=2) == "not-linked"
    assert iphone.unlink_phone(links, connect=mux.connect, timeout=2) == ("unlinked", "")


# ---- privacy ---------------------------------------------------------------------------------


def identifiers() -> list[str]:
    record = fake_link().record
    return [PHONE_UDID, OTHER_PHONE_UDID, PHONE_BT_ADDRESS, PHONE_WIFI_MAC, PHONE_ADDRESS,
            PHONE_SERIAL, PHONE_NAME, HOST_ID, SYSTEM_BUID, "00008101", "BEGIN",
            record.host_certificate[30:60].decode()]


def test_nothing_identifying_is_logged_or_returned(mux, phone, tmp_path, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    links = LinkStore(tmp_path / "plugin")
    outcomes = [iphone.link_phone(links, connect=mux.connect, timeout=2),
                iphone.switch_wifi(links, True, connect=mux.connect, timeout=2),
                read(mux), read(None, Wifi(phone))]
    phone.udid = OTHER_PHONE_UDID
    outcomes.append(read(mux))
    outcomes.append(iphone.unlink_phone(links, connect=mux.connect, timeout=2))
    text = caplog.text + "\n".join(repr(outcome) for outcome in outcomes)
    for secret in identifiers():
        assert secret.lower() not in text.lower(), secret
    # Of the battery domain only the flags and the level go on, nothing else.
    assert "BatteryCurrentCapacity" not in text


@pytest.mark.parametrize("host", ["127.0.0.1", "::1"])
def test_tcp_dial_over_loopback(host: str) -> None:
    import socket

    dial_for = iphone.tcp_dial.loopback_only    # conftest keeps the real one here
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    try:
        server = socket.socket(family, socket.SOCK_STREAM)
        server.bind((host, 0))
    except OSError:
        pytest.skip("no loopback for this family")
    server.listen(1)
    port = server.getsockname()[1]
    sock = dial_for(Endpoint(host, 0), 2)(port)
    peer, _ = server.accept()
    sock.sendall(b"x")
    assert peer.recv(1) == b"x"
    for item in (sock, peer, server):
        item.close()
    with pytest.raises(OSError):
        dial_for(Endpoint(host, 0), 2)(port)        # nobody listens any more
    with pytest.raises(OSError):
        dial_for(Endpoint("phone.local", 0), 2)(port)   # names are never resolved

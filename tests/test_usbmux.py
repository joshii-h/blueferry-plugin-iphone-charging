"""usbmuxd's plist protocol: framing, ListDevices, ReadPairRecord, Connect."""
from __future__ import annotations

import plistlib
import socket
import struct

import pytest
from fakes import PHONE_UDID, fake_link
from phone import FakePhone, FakeUsbmuxd, mux_frame

from blueferry_iphone_charging import usbmux
from blueferry_iphone_charging.lockdown import LockdownFailure, Session
from blueferry_iphone_charging.usbmux import Attached, Usbmux, usb_dial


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


def test_request_framing_is_a_little_endian_header_and_a_plist(mux: FakeUsbmuxd) -> None:
    client = Usbmux(mux.connect(), timeout=2)
    client.devices()
    client.devices()
    first, _second = mux.requests
    assert first["_header"] == (1, 8)                 # version 1, plist message
    assert first["MessageType"] == "ListDevices"
    assert first["ProgName"] == "blueferry-iphone-charging"
    assert "ClientVersionString" in first
    client.close()


def test_frame_layout() -> None:
    a, b = socket.socketpair()
    client = Usbmux(a, timeout=2)
    client._send({"MessageType": "ListDevices"})
    header = b.recv(16)
    size, version, kind, tag = struct.unpack("<IIII", header)
    body = b.recv(size - 16)
    assert (version, kind, tag) == (1, 8, 1)
    assert plistlib.loads(body)["MessageType"] == "ListDevices"
    a.close()
    b.close()


def test_list_devices(mux: FakeUsbmuxd) -> None:
    mux.devices.append({"MessageType": "Attached", "DeviceID": 9,
                        "Properties": {"SerialNumber": "00008101-000000000000AAAA",
                                       "ConnectionType": "Network"}})
    mux.devices.append({"MessageType": "Attached", "DeviceID": "x", "Properties": {}})
    with Usbmux(mux.connect(), timeout=2) as client:
        assert client.devices() == [
            Attached(7, PHONE_UDID, "USB"), Attached(9, "00008101-000000000000AAAA", "Network"),
        ]


def test_read_pair_record(mux: FakeUsbmuxd) -> None:
    with Usbmux(mux.connect(), timeout=2) as client:
        record = client.pair_record(PHONE_UDID)
        assert record is not None and record["HostID"] == fake_link().record.host_id
        assert client.pair_record("00008101-000000000000AAAA") is None
    assert mux.requests[0]["PairRecordID"] == PHONE_UDID


def test_a_garbled_pair_record(mux: FakeUsbmuxd) -> None:
    mux.records[PHONE_UDID] = b"not a plist"
    with Usbmux(mux.connect(), timeout=2) as client, pytest.raises(LockdownFailure) as caught:
        client.pair_record(PHONE_UDID)
    assert caught.value.code == "garbled"


def test_connect_sends_the_port_in_network_byte_order(mux: FakeUsbmuxd) -> None:
    sock = Usbmux(mux.connect(), timeout=2).connect(7, 62078)
    request = mux.requests[-1]
    assert request["MessageType"] == "Connect" and request["DeviceID"] == 7
    assert request["PortNumber"] == socket.htons(62078)
    assert struct.pack("=H", request["PortNumber"]) == struct.pack(">H", 62078)
    sock.close()


def test_connect_refused(mux: FakeUsbmuxd) -> None:
    with pytest.raises(LockdownFailure) as caught:
        Usbmux(mux.connect(), timeout=2).connect(7, 1234)
    assert caught.value.code == "unreachable"
    with pytest.raises(LockdownFailure) as caught:
        Usbmux(mux.connect(), timeout=2).connect(99, 62078)
    assert caught.value.code == "unreachable"


def test_a_whole_session_through_usbmux(mux: FakeUsbmuxd) -> None:
    dial = usb_dial(7, connect=mux.connect, timeout=2)
    with Session(dial, fake_link().record, timeout=2) as s:
        assert s.unique_id() == PHONE_UDID


@pytest.mark.parametrize("raw", [
    b"\x10\x00\x00",                                              # truncated header
    struct.pack("<IIII", 8, 1, 8, 1),                             # length below the header
    struct.pack("<IIII", 16 + usbmux.MAX_MESSAGE + 1, 1, 8, 1),   # oversized
    struct.pack("<IIII", 20, 1, 8, 1) + b"junk",                  # not a plist
    struct.pack("<IIII", 16, 1, 1, 1),                            # binary result
    mux_frame(["a"], 1),                                          # not a dictionary
    mux_frame({"DeviceList": []}, 5),                             # wrong tag
])
def test_broken_replies(mux: FakeUsbmuxd, raw: bytes) -> None:
    mux.raw = raw
    with Usbmux(mux.connect(), timeout=0.5) as client, pytest.raises(LockdownFailure) as caught:
        client.devices()
    assert caught.value.code in ("garbled", "closed", "timeout")


def test_device_list_must_be_a_list(mux: FakeUsbmuxd) -> None:
    mux.raw = mux_frame({"DeviceList": "nope"}, 1)
    with Usbmux(mux.connect(), timeout=2) as client, pytest.raises(LockdownFailure) as caught:
        client.devices()
    assert caught.value.code == "garbled"


def test_no_usbmuxd() -> None:
    with pytest.raises(LockdownFailure) as caught:
        usbmux.open_usbmux("/nonexistent/blueferry-iphone-charging-tests/usbmuxd", timeout=0.5)
    assert caught.value.code == "no-usbmuxd"


def test_find_usb(mux: FakeUsbmuxd) -> None:
    mux.devices.append({"MessageType": "Attached", "DeviceID": 11,
                        "Properties": {"SerialNumber": "00008101-000000000000AAAA",
                                       "ConnectionType": "Network"}})
    assert usbmux.find_usb(PHONE_UDID, connect=mux.connect, timeout=2) == 7
    # Only cable connections count: usbmuxd's network devices are not ours to use.
    assert usbmux.find_usb("00008101-000000000000AAAA", connect=mux.connect, timeout=2) is None
    mux.available = False
    assert usbmux.find_usb(PHONE_UDID, connect=mux.connect, timeout=2) is None

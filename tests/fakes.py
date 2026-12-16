"""Test doubles: made-up iPhone identifiers and pair record, a clock.

All identifiers are invented; the certificates in ``tests/data`` were made
for the tests and protect nothing.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

DATA = Path(__file__).resolve().parent / "data"
PHONE_UDID = "00008130-001A2B3C4D5E6F70"
OTHER_PHONE_UDID = "00008101-000000000000AAAA"
HOST_ID = "6C2F1F7E-3B1D-4C55-9A61-0F00DEADBEEF"
SYSTEM_BUID = "1F2E3D4C-5B6A-4978-8695-A4B3C2D1E0F9"
PHONE_WIFI_MAC = "a4:83:e7:00:00:42"
PHONE_ADDRESS = "192.168.1.77"
PHONE_BT_ADDRESS = "F0:99:00:00:00:02"
PHONE_SERIAL = "F17ZZ00QXYZW"
PHONE_NAME = "Kim's iPhone"


def pem(name: str) -> bytes:
    return (DATA / name).read_bytes()


def fake_record_plist() -> dict[str, Any]:
    """A usbmuxd pair record with the fake test certificates (tests/data)."""
    return {
        "HostID": HOST_ID, "SystemBUID": SYSTEM_BUID,
        "HostCertificate": pem("host.pem"), "HostPrivateKey": pem("host.key"),
        "DeviceCertificate": pem("device.pem"), "RootCertificate": pem("root.pem"),
        "WiFiMACAddress": PHONE_WIFI_MAC,
    }


def fake_link(*, wifi_switched_on: bool = False) -> Any:
    from blueferry_iphone_charging.store import Link, PairRecord

    return Link(PHONE_UDID, PairRecord.from_plist(fake_record_plist()),
                wifi_switched_on=wifi_switched_on)


class Clock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

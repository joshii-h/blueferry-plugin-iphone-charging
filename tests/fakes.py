"""Test doubles: made-up iPhone identifiers and pair record, a scripted
system bus with Avahi on it, a clock.

All identifiers are invented; the certificates in ``tests/data`` were made
for the tests and protect nothing.

``FakeSystemBus`` answers the asynchronous Avahi calls the plugin makes
(``ServiceBrowserNew``, ``ResolveService``, ``Free``) from dicts, records
every call, and lets a test emit Avahi's signals. Nothing touches a real
bus; replies are delivered at once, like a main loop that runs them next.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import dbus

AVAHI = "org.freedesktop.Avahi"
AVAHI_SERVER = "org.freedesktop.Avahi.Server"
AVAHI_BROWSER = "org.freedesktop.Avahi.ServiceBrowser"
BROWSER_PATH = "/Client1/ServiceBrowser1"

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


class Match:
    def __init__(self, bus: FakeSystemBus, entry: tuple) -> None:
        self.bus, self.entry = bus, entry

    def remove(self) -> None:
        if self.entry in self.bus.receivers:
            self.bus.receivers.remove(self.entry)


class FakeSystemBus:
    def __init__(self, *, avahi: bool = True) -> None:
        self.receivers: list[tuple] = []
        self.calls: list[tuple[str, str, str, str]] = []
        self.call_args: list[tuple] = []
        #: Avahi: whether it runs, and the mobdev2 adverts it resolves
        #: (instance name -> (interface, address, txt entries)).
        self.avahi = avahi
        self.adverts: dict[str, tuple[int, str, list[str]]] = {}
        #: Adverts announced (ItemNew) before ServiceBrowserNew answers.
        self.early_items: list[str] = []
        #: Replies held back while True; :meth:`deliver` sends them.
        self.hold = False
        self.held: list[Any] = []

    # ---- what the plugin calls -------------------------------------------------

    def add_signal_receiver(self, handler, signal_name, interface, bus_name, path=None,
                            **keywords) -> Match:
        entry = (handler, signal_name, interface, bus_name, keywords)
        self.receivers.append(entry)
        return Match(self, entry)

    def call_async(self, bus_name, path, interface, method, signature, args, reply, error,
                   timeout=None) -> None:
        # dbus-python refuses a call whose arguments do not fit the signature
        # (seen on hardware with one type too many); refuse it here as well.
        # Every signature the plugin sends is made of basic types.
        assert signature.isalpha() or signature == "", signature
        assert len(signature) == len(tuple(args)), (method, signature, args)
        self.calls.append((bus_name, path, interface, method))
        self.call_args.append(tuple(args))
        if self.hold:
            self.held.append(lambda: self._answer(bus_name, path, interface, method,
                                                  reply, error, args))
            return
        self._answer(bus_name, path, interface, method, reply, error, args)

    def _answer(self, bus_name, path, interface, method, reply, error, args=()) -> None:
        if bus_name != AVAHI or not self.avahi:
            error(dbus.exceptions.DBusException(
                "not running", name="org.freedesktop.DBus.Error.ServiceUnknown"))
            return
        if (interface, method) == (AVAHI_SERVER, "ServiceBrowserNew"):
            for name in self.early_items:     # the race the plugin must survive
                self.avahi_item(name)
            reply(dbus.ObjectPath(BROWSER_PATH))
        elif (interface, method) == (AVAHI_SERVER, "ResolveService"):
            _index, protocol, name, kind, domain, _aproto, _flags = args
            if name not in self.adverts:
                error(dbus.exceptions.DBusException(
                    "timeout", name="org.freedesktop.Avahi.TimeoutError"))
                return
            index, address, txt = self.adverts[name]
            # dbus-python hands a reply's out arguments over one by one.
            reply(*(dbus.Int32(index), dbus.Int32(protocol), dbus.String(name),
                   dbus.String(kind), dbus.String(domain), dbus.String("phone.local"),
                   dbus.Int32(1 if ":" in address else 0), dbus.String(address),
                   dbus.UInt16(32498),
                   dbus.Array([dbus.Array([dbus.Byte(b) for b in entry.encode()],
                                          signature="y") for entry in txt], signature="ay"),
                   dbus.UInt32(0)))
        elif method == "Free":
            reply()
        else:
            error(dbus.exceptions.DBusException("unknown method"))

    # ---- what the test does ----------------------------------------------------

    def avahi_item(self, name: str, *, removed: bool = False, path: str = "") -> None:
        index = self.adverts.get(name, (2, "", []))[0]
        self.emit(AVAHI, AVAHI_BROWSER, "ItemRemove" if removed else "ItemNew",
                  dbus.Int32(index), dbus.Int32(-1), dbus.String(name),
                  dbus.String("_apple-mobdev2._tcp"), dbus.String("local"), dbus.UInt32(0),
                  path=path or BROWSER_PATH)

    def deliver(self) -> None:
        held, self.held = self.held, []
        for answer in held:
            answer()

    def methods(self) -> set[tuple[str, str]]:
        return {(interface, method) for _bus, _path, interface, method in self.calls}

    def paths_called(self, interface: str) -> list[str]:
        return [path for _bus, path, iface, _method in self.calls if iface == interface]

    def emit(self, bus_name: str, interface: str, signal_name: str, *args: Any,
             path: str = "") -> None:
        for handler, name, iface, sender, keywords in list(self.receivers):
            if name != signal_name or iface != interface or sender != bus_name:
                continue
            if "path_keyword" in keywords:
                handler(*args, path=path)
            else:
                handler(*args)

    def owner_changed(self, bus_name: str, new: str) -> None:
        for handler, name, _iface, _sender, keywords in list(self.receivers):
            if name == "NameOwnerChanged" and keywords.get("arg0") == bus_name:
                handler(bus_name, "" if new else ":1.old", new)

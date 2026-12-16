"""usbmuxd: the local daemon that reaches iPhones on the USB cable.

Protocol facts (as documented by libimobiledevice's usbmuxd and by
pymobiledevice3; independent implementation, see :mod:`lockdown`): the Unix
socket ``/var/run/usbmuxd`` takes messages with a 16-byte little-endian
header (total length including the header, protocol version 1, message
type 8 = plist, a tag the reply repeats) followed by an XML plist with
``MessageType``:

- ``ListDevices`` → ``DeviceList``: entries with ``DeviceID`` and
  ``Properties`` (``SerialNumber`` is the UDID, ``ConnectionType``).
- ``ReadPairRecord`` with ``PairRecordID`` → ``PairRecordData`` (the
  host's pair record with that phone as plist bytes); usbmuxd gives it to
  an unprivileged client only while the phone is attached.
- ``Connect`` with ``DeviceID`` and ``PortNumber`` (the port in network
  byte order) → ``Result`` ``Number`` 0, after which the same socket is a
  plain stream to that port of the phone.

Only ``ConnectionType`` ``USB`` is used: a usbmuxd that also lists phones
on the network would otherwise be a second, unannounced Wi-Fi path.
"""
from __future__ import annotations

import plistlib
import socket
import struct
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from blueferry_iphone_charging import __version__
from blueferry_iphone_charging.lockdown import Dial, LockdownFailure, _read_exactly
from blueferry_iphone_charging.store import valid_udid

SOCKET_PATH = "/var/run/usbmuxd"
MAX_MESSAGE = 256 * 1024
_HEADER = struct.Struct("<IIII")
_PLIST_VERSION = 1
_PLIST_MESSAGE = 8

Connect = Callable[[], socket.socket]


@dataclass(frozen=True, slots=True)
class Attached:
    device_id: int
    udid: str
    connection: str


def open_usbmux(path: str = SOCKET_PATH, timeout: float = 3.0) -> socket.socket:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(path)
    except OSError:
        sock.close()
        raise LockdownFailure("no-usbmuxd") from None
    return sock


class Usbmux:
    """One connection to usbmuxd. After :meth:`connect` it belongs to the phone."""

    def __init__(self, sock: socket.socket, *, timeout: float = 3.0) -> None:
        self._sock = sock
        self._sock.settimeout(timeout)
        self._tag = 0

    def __enter__(self) -> Usbmux:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass

    def _send(self, message: dict[str, Any]) -> int:
        self._tag += 1
        body = plistlib.dumps({
            "ClientVersionString": f"blueferry-iphone-charging {__version__}",
            "ProgName": "blueferry-iphone-charging", "kLibUSBMuxVersion": 3, **message,
        }, fmt=plistlib.FMT_XML)
        try:
            self._sock.sendall(_HEADER.pack(_HEADER.size + len(body), _PLIST_VERSION,
                                            _PLIST_MESSAGE, self._tag) + body)
        except TimeoutError:
            raise LockdownFailure("timeout") from None
        except OSError:
            raise LockdownFailure("closed") from None
        return self._tag

    def _receive(self, tag: int) -> dict[str, Any]:
        size, _version, kind, answered = _HEADER.unpack(_read_exactly(self._sock, _HEADER.size))
        if not _HEADER.size <= size <= _HEADER.size + MAX_MESSAGE:
            raise LockdownFailure("garbled")
        body = _read_exactly(self._sock, size - _HEADER.size) if size > _HEADER.size else b""
        if kind != _PLIST_MESSAGE or answered != tag:
            raise LockdownFailure("garbled")
        try:
            message = plistlib.loads(body)
        except Exception:
            raise LockdownFailure("garbled") from None
        if not isinstance(message, dict):
            raise LockdownFailure("garbled")
        return message

    def _exchange(self, message: dict[str, Any]) -> dict[str, Any]:
        return self._receive(self._send(message))

    def devices(self) -> list[Attached]:
        listed = self._exchange({"MessageType": "ListDevices"}).get("DeviceList")
        if not isinstance(listed, list):
            raise LockdownFailure("garbled")
        found = []
        for entry in listed:
            properties = entry.get("Properties") if isinstance(entry, dict) else None
            if not isinstance(properties, dict):
                continue
            device_id, udid = entry.get("DeviceID"), properties.get("SerialNumber")
            connection = properties.get("ConnectionType")
            if (isinstance(device_id, int) and not isinstance(device_id, bool)
                    and valid_udid(udid) and isinstance(connection, str)):
                found.append(Attached(device_id, udid, connection[:16]))
        return found

    def pair_record(self, udid: str) -> dict[str, Any] | None:
        """The host's pair record with this phone, None when usbmuxd has none
        for us (not trusted, or the phone is not attached)."""
        reply = self._exchange({"MessageType": "ReadPairRecord", "PairRecordID": udid})
        data = reply.get("PairRecordData")
        if data is None:
            return None
        if not isinstance(data, bytes):
            raise LockdownFailure("garbled")
        try:
            record = plistlib.loads(data)
        except Exception:
            raise LockdownFailure("garbled") from None
        if not isinstance(record, dict):
            raise LockdownFailure("garbled")
        return record

    def connect(self, device_id: int, port: int) -> socket.socket:
        """Turn this connection into a stream to ``port`` of the phone."""
        reply = self._exchange({"MessageType": "Connect", "DeviceID": device_id,
                                "PortNumber": socket.htons(port)})
        if reply.get("MessageType") != "Result" or reply.get("Number") != 0:
            self.close()
            raise LockdownFailure("unreachable")
        return self._sock


def _default_connect(timeout: float) -> Connect:
    return lambda: open_usbmux(SOCKET_PATH, timeout)


def _connected(connect: Connect) -> socket.socket:
    try:
        return connect()
    except OSError:
        raise LockdownFailure("no-usbmuxd") from None


def find_usb(udid: str, *, connect: Connect | None = None, timeout: float = 3.0) -> int | None:
    """usbmuxd's id of the phone while it is on the cable; None otherwise
    (also without usbmuxd)."""
    try:
        with Usbmux(_connected(connect or _default_connect(timeout)), timeout=timeout) as mux:
            devices = mux.devices()
    except LockdownFailure:
        return None
    return next((d.device_id for d in devices if d.udid == udid and d.connection == "USB"), None)


def usb_dial(device_id: int, *, connect: Connect | None = None, timeout: float = 3.0) -> Dial:
    """A ``dial`` for :class:`~blueferry_iphone_charging.lockdown.Session` over the cable:
    every port gets its own usbmuxd connection."""
    opener = connect or _default_connect(timeout)

    def dial(port: int) -> socket.socket:
        mux = Usbmux(_connected(opener), timeout=timeout)
        try:
            return mux.connect(device_id, port)
        except LockdownFailure as failure:
            mux.close()
            raise ConnectionRefusedError(failure.code) from None

    return dial

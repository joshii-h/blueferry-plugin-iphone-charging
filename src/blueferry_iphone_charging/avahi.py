"""The linked iPhone's Wi-Fi addresses, from Avahi (system bus, asynchronous).

An iPhone that allows Wi-Fi connections for trusted computers advertises
the mDNS service ``_apple-mobdev2._tcp``. The instance name starts with a
Wi-Fi MAC address (``aa:bb:…@fe80::…``), and newer iOS versions add TXT
entries ``identifier`` and ``authTag``, ``authTag#1``, …: one tag per
trusted computer, ``HMAC-SHA256(key, identifier)`` cut to 8 bytes, where
the key is HKDF-SHA512 (no salt, no info, 32 bytes) of the computer's
HostID. (These facts as documented by pymobiledevice3; own implementation.)

So the browser can tell the linked iPhone from every other phone in the
network without contacting any: with tags, only an advert carrying our tag
counts; without tags, only one whose MAC equals the record's
``WiFiMACAddress`` (a phone with a private Wi-Fi address is then not found,
and the cable still works). Adverts that do not match are dropped at once;
of a match only its address and interface index are kept, in memory.

Avahi's ``ServiceBrowserNew`` may announce items before its reply names
the browser's path, so the signals are subscribed before the call and
items are buffered until the path is known. Without Avahi the state is
``unavailable`` and the plugin reads over the cable only.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import ipaddress
import logging
import re
from collections import deque
from collections.abc import Callable
from typing import Any

from blueferry_iphone_charging.iphone import Endpoint
from blueferry_iphone_charging.store import PairRecord

log = logging.getLogger(__name__)

AVAHI = "org.freedesktop.Avahi"
SERVER = "org.freedesktop.Avahi.Server"
BROWSER = "org.freedesktop.Avahi.ServiceBrowser"
SERVICE_TYPE = "_apple-mobdev2._tcp"
UNSPECIFIED = -1
MAX_RESOLVING = 8
MAX_WAITING = 64
MAX_EARLY = 64


def hkdf(material: bytes, *, salt: bytes, info: bytes, length: int, digest: str) -> bytes:
    """RFC 5869 extract-and-expand with ``hashlib`` digest ``digest``."""
    size = hashlib.new(digest).digest_size
    key = hmac.new(salt or bytes(size), material, digest).digest()
    output, block, counter = b"", b"", 1
    while len(output) < length:
        block = hmac.new(key, block + info + bytes([counter]), digest).digest()
        output += block
        counter += 1
    return output[:length]


def auth_tag(host_id: str, identifier: str) -> bytes:
    key = hkdf(host_id.encode(), salt=b"", info=b"", length=32, digest="sha512")
    return hmac.new(key, identifier.encode(), hashlib.sha256).digest()[:8]


class AdvertMatcher:
    """Whether an advert is the linked iPhone (see the module docstring)."""

    def __init__(self, host_id: str, wifi_mac: str) -> None:
        self._host_id = host_id
        self._mac = wifi_mac.strip().lower()

    def __repr__(self) -> str:
        return "AdvertMatcher(…)"

    @classmethod
    def for_record(cls, record: PairRecord) -> AdvertMatcher:
        return cls(record.host_id, record.wifi_mac)

    def matches(self, name: str, txt: list[str]) -> bool:
        identifier = ""
        encoded: list[str] = []      # one tag per host the phone trusts
        for entry in txt:
            field, _, value = entry.partition("=")
            if field == "identifier":
                identifier = identifier or value
            elif _TAG_FIELD.fullmatch(field):
                encoded.append(value)
        if identifier and encoded:
            wanted = auth_tag(self._host_id, identifier)
            return any(_decoded(value) == wanted for value in encoded)
        mac, at, _rest = name.partition("@")
        return bool(at) and bool(self._mac) and mac.strip().lower() == self._mac


# The TXT record carries "authTag" and, for further hosts, "authTag#<n>".
_TAG_FIELD = re.compile(r"authTag(#.*)?")


def _decoded(value: str) -> bytes | None:
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        return None


def _txt(value: Any) -> list[str]:
    entries = []
    try:
        for entry in list(value)[:64]:
            entries.append(bytes(int(b) for b in entry[:512]).decode("utf-8", "replace"))
    except (TypeError, ValueError):
        return []
    return entries


class PhoneBrowser:
    """Follows ``_apple-mobdev2._tcp`` adverts and keeps the linked iPhone's
    addresses. ``state``: ``starting``, ``running``, ``unavailable`` or
    ``stopped``. ``on_change()`` runs on the main loop when the addresses
    changed. Every call is asynchronous."""

    def __init__(self, bus: Any, matcher: AdvertMatcher, on_change: Callable[[], None]) -> None:
        self.bus = bus
        self.matcher = matcher
        self._on_change = on_change
        self.state = "stopped"
        self._path: str | None = None
        self._early: list[tuple[str, tuple]] = []
        self._found: dict[tuple, Endpoint] = {}
        self._waiting: deque[tuple] = deque()
        self._resolving = 0
        self._matches: list[Any] = []
        self._generation = 0

    def endpoints(self) -> tuple[Endpoint, ...]:
        """IPv4 first, then the rest, without duplicates."""
        ordered = sorted(set(self._found.values()), key=lambda e: (":" in e.host, e.host))
        return tuple(ordered)

    def start(self) -> None:
        if self._matches:
            return
        self._matches = [
            self.bus.add_signal_receiver(self._item_new, "ItemNew", BROWSER, AVAHI,
                                         path_keyword="path"),
            self.bus.add_signal_receiver(self._item_remove, "ItemRemove", BROWSER, AVAHI,
                                         path_keyword="path"),
            self.bus.add_signal_receiver(
                self._owner_changed, "NameOwnerChanged", "org.freedesktop.DBus",
                "org.freedesktop.DBus", "/org/freedesktop/DBus", arg0=AVAHI,
            ),
        ]
        self._browse()

    def stop(self) -> None:
        self._generation += 1
        for match in self._matches:
            try:
                match.remove()
            except Exception:  # already gone with the connection
                pass
        self._matches = []
        self._free()
        self._forget()
        self.state = "stopped"

    def _forget(self) -> None:
        changed = bool(self._found)
        self._found.clear()
        self._early.clear()
        self._waiting.clear()
        self._resolving = 0
        if changed:
            self._on_change()

    def _free(self) -> None:
        path, self._path = self._path, None
        if path is not None:
            self.bus.call_async(AVAHI, path, BROWSER, "Free", "", (),
                                lambda *a: None, lambda error: None, timeout=5)

    def _browse(self) -> None:
        self._generation += 1
        generation = self._generation
        self.state = "starting"

        def reply(path: Any) -> None:
            if generation != self._generation:
                return
            self._path = str(path)
            self.state = "running"
            log.info("Wi-Fi discovery through Avahi running")
            early, self._early = self._early, []
            for item_path, item in early:
                if item_path == self._path:
                    self._queue(item)

        def failed(error: Exception) -> None:
            if generation != self._generation:
                return
            log.info("Avahi is not reachable (%s): iPhone over the cable only",
                     type(error).__name__)
            self._early.clear()
            self.state = "unavailable"

        self.bus.call_async(AVAHI, "/", SERVER, "ServiceBrowserNew", "iissu",
                            (UNSPECIFIED, UNSPECIFIED, SERVICE_TYPE, "local", 0),
                            reply, failed, timeout=10)

    def _owner_changed(self, _name: str, _old: str, new: str) -> None:
        if not self._matches:
            return
        self._path = None
        self._forget()
        if new:
            self._browse()
        else:
            self._generation += 1
            self.state = "unavailable"

    @staticmethod
    def _key(interface: Any, protocol: Any, name: Any, kind: Any, domain: Any) -> tuple:
        return (int(interface), int(protocol), str(name), str(kind), str(domain))

    def _item_new(self, interface, protocol, name, kind, domain, _flags, path: str = "") -> None:
        item = self._key(interface, protocol, name, kind, domain)
        if self._path is None:
            if self.state == "starting" and len(self._early) < MAX_EARLY:
                self._early.append((str(path), item))
            return
        if str(path) == self._path:
            self._queue(item)

    def _item_remove(self, interface, protocol, name, kind, domain, _flags,
                     path: str = "") -> None:
        if self._path is None or str(path) != self._path:
            return
        if self._found.pop(self._key(interface, protocol, name, kind, domain), None):
            self._on_change()

    def _queue(self, item: tuple) -> None:
        if len(self._waiting) < MAX_WAITING:
            self._waiting.append(item)
        self._next()

    def _next(self) -> None:
        while self._waiting and self._resolving < MAX_RESOLVING:
            self._resolve(self._waiting.popleft())

    def _resolve(self, item: tuple) -> None:
        generation = self._generation
        self._resolving += 1
        interface, protocol, name, kind, domain = item

        def done() -> None:
            self._resolving = max(0, self._resolving - 1)
            self._next()

        def reply(*resolved: Any) -> None:
            if generation != self._generation:
                return
            try:
                self._resolved(item, resolved)
            finally:
                done()

        def failed(_error: Exception) -> None:
            if generation == self._generation:
                done()

        self.bus.call_async(AVAHI, "/", SERVER, "ResolveService", "iisssiu",
                            (interface, protocol, name, kind, domain, UNSPECIFIED, 0),
                            reply, failed, timeout=10)

    def _resolved(self, item: tuple, resolved: tuple) -> None:
        if len(resolved) == 1 and isinstance(resolved[0], tuple):
            resolved = resolved[0]
        if len(resolved) < 10:
            return
        index, name, address, txt = resolved[0], resolved[2], resolved[7], resolved[9]
        if not self.matcher.matches(str(name), _txt(txt)):
            return                      # not the linked iPhone: nothing is kept
        try:
            parsed = ipaddress.ip_address(str(address))
        except ValueError:
            return
        scope = int(index) if parsed.version == 6 and parsed.is_link_local else 0
        endpoint = Endpoint(str(parsed), scope)
        if self._found.get(item) != endpoint:
            self._found[item] = endpoint
            self._on_change()

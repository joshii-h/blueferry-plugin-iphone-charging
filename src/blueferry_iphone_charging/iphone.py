"""The linked iPhone's charging state, read over lockdown.

One read (:func:`read_charging`) is one attempt: the cable first (usbmuxd
lists the linked iPhone as attached over USB), then, if the phone could not
be reached that way, the iPhone's Wi-Fi addresses found by mDNS
(:mod:`blueferry_iphone_charging.avahi`). Then a lockdown session with the
stored pair record, a check that the phone's ``UniqueDeviceID`` is the
linked one, over Wi-Fi the heartbeat, and one ``GetValue`` of the battery
domain. :mod:`~blueferry_iphone_charging.charging` turns that into a state.

:func:`link_phone`, :func:`switch_wifi` and :func:`unlink_phone` are the
one-time setup over the cable. Results carry content-free codes only.

Copied from blueferry-plugin-watch's ``relay`` module (same author), where
the same client was run against a real iPhone over the cable and the Wi-Fi;
the Watch-only parts (companion proxy) are left out.
"""
from __future__ import annotations

import socket
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from blueferry_iphone_charging.charging import Reading, parse
from blueferry_iphone_charging.lockdown import (
    BATTERY_DOMAIN,
    WIFI_CONNECTIONS,
    WIRELESS_DOMAIN,
    Dial,
    LockdownFailure,
    Session,
)
from blueferry_iphone_charging.store import Link, LinkStore, PairRecord, StoreError
from blueferry_iphone_charging.usbmux import (
    Connect,
    Usbmux,
    _connected,
    _default_connect,
    find_usb,
    usb_dial,
)

DEFAULT_TIMEOUT = 6.0
# Over Wi-Fi a single step took between 0.4 and 3.8 s on a real iPhone, and
# once more than 6 s, so the same exchange gets more patience there.
WIFI_TIMEOUT = 15.0
#: At most this many Wi-Fi addresses are tried per read.
MAX_ENDPOINTS = 2


@dataclass(frozen=True, slots=True)
class Endpoint:
    """A Wi-Fi address of the linked iPhone (``scope``: interface index for
    IPv6 link-local addresses, else 0)."""

    host: str
    scope: int = 0

    def __repr__(self) -> str:
        return "Endpoint(…)"


@dataclass(frozen=True, slots=True)
class ChargeResult:
    #: ``usb``, ``wifi`` or "" (nothing was tried).
    transport: str
    #: ``ok`` or why not: a :class:`~blueferry_iphone_charging.lockdown.LockdownFailure`
    #: code, ``unreachable``, ``wrong-phone`` or ``incomplete`` (the battery
    #: domain said too little).
    outcome: str
    reading: Reading | None = None


WifiDial = Callable[[Endpoint, float], Dial]


def tcp_dial(endpoint: Endpoint, timeout: float) -> Dial:
    """A ``dial`` straight to the phone's address (numeric only, no DNS)."""

    def dial(port: int) -> socket.socket:
        family, kind, proto, _name, address = socket.getaddrinfo(
            endpoint.host, port, type=socket.SOCK_STREAM, flags=socket.AI_NUMERICHOST)[0]
        if family == socket.AF_INET6 and endpoint.scope:
            address = (address[0], port, 0, endpoint.scope)
        sock = socket.socket(family, kind, proto)
        sock.settimeout(timeout)
        try:
            sock.connect(address)
        except BaseException:
            sock.close()
            raise
        return sock

    return dial


def read_charging(
    link: Link,
    *,
    connect: Connect | None = None,
    endpoints: Sequence[Endpoint] = (),
    wifi_dial: WifiDial | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> ChargeResult:
    """One attempt to read the linked iPhone's charging state."""
    attempts: list[tuple[str, Dial, float]] = []
    device_id = find_usb(link.udid, connect=connect, timeout=min(timeout, 3.0))
    if device_id is not None:
        attempts.append(("usb", usb_dial(device_id, connect=connect, timeout=timeout), timeout))
    dialer = wifi_dial or tcp_dial
    patient = max(timeout, WIFI_TIMEOUT)
    attempts += [("wifi", dialer(endpoint, patient), patient)
                 for endpoint in list(endpoints)[:MAX_ENDPOINTS]]
    if not attempts:
        return ChargeResult("", "unreachable")
    failure = LockdownFailure("unreachable")
    transport = ""
    for transport, dial, patience in attempts:
        try:
            with Session(dial, link.record, timeout=patience) as session:
                if session.unique_id() != link.udid:
                    return ChargeResult(transport, "wrong-phone")
                if transport == "wifi":
                    session.start_heartbeat()
                values = session.domain_values(BATTERY_DOMAIN)
        except LockdownFailure as error:
            failure = error
            if error.code not in ("unreachable", "timeout"):
                break           # the phone answered: another way will not help
            continue
        reading = parse(values)
        del values              # beyond the flags and the level nothing goes further
        if reading is None:
            return ChargeResult(transport, "incomplete")
        return ChargeResult(transport, "ok", reading)
    return ChargeResult(transport, failure.code)


# ---- setup over the cable -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LinkOutcome:
    #: ``linked`` or why not: ``no-usbmuxd``, ``no-phone``, ``several-phones``,
    #: ``not-trusted``, ``bad-record``, ``wrong-phone``, ``store-failed`` or a
    #: lockdown failure code.
    code: str
    #: Whether Wi-Fi connections are on in the phone (None: unknown).
    wifi_on: bool | None = None


def _wifi_connections(session: Session) -> bool | None:
    """The phone's ``EnableWifiConnections``: a bool, or None when it does not
    report the setting at all (``MissingValue``: never set, treated as off).
    Any other failure stays a LockdownFailure."""
    try:
        value = session.value(WIFI_CONNECTIONS, domain=WIRELESS_DOMAIN)
    except LockdownFailure as error:
        if error.code == "refused:MissingValue":
            return None
        raise
    return value if isinstance(value, bool) else None


def link_phone(links: LinkStore, *, connect: Connect | None = None,
               timeout: float = DEFAULT_TIMEOUT) -> LinkOutcome:
    """Store this computer's pair record with the iPhone on the cable."""
    opener = connect or _default_connect(timeout)
    try:
        with Usbmux(_connected(opener), timeout=timeout) as mux:
            phones = [d for d in mux.devices() if d.connection == "USB"]
            if not phones:
                return LinkOutcome("no-phone")
            if len(phones) > 1:
                return LinkOutcome("several-phones")
            (phone,) = phones
            raw = mux.pair_record(phone.udid)
        if raw is None:
            return LinkOutcome("not-trusted")
        try:
            record = PairRecord.from_plist(raw)
        except StoreError:
            return LinkOutcome("bad-record")
        del raw                 # the root key and escrow bag go no further
        dial = usb_dial(phone.device_id, connect=opener, timeout=timeout)
        with Session(dial, record, timeout=timeout) as session:
            if session.unique_id() != phone.udid:
                return LinkOutcome("wrong-phone")
            wifi = _wifi_connections(session)
    except LockdownFailure as error:
        return LinkOutcome(error.code)
    try:
        previous = links.load()
    except StoreError:
        previous = None
    switched = previous is not None and previous.udid == phone.udid and previous.wifi_switched_on
    try:
        links.save(Link(phone.udid, record, wifi_switched_on=switched))
    except (StoreError, OSError):
        return LinkOutcome("store-failed")
    return LinkOutcome("linked", wifi if isinstance(wifi, bool) else None)


def _on_cable_session(link: Link, connect: Connect | None, timeout: float) -> Session | None:
    device_id = find_usb(link.udid, connect=connect, timeout=min(timeout, 3.0))
    if device_id is None:
        return None
    return Session(usb_dial(device_id, connect=connect, timeout=timeout), link.record,
                   timeout=timeout)


def switch_wifi(links: LinkStore, on: bool, *, connect: Connect | None = None,
                timeout: float = DEFAULT_TIMEOUT) -> str:
    """Switch the phone's Wi-Fi connections for trusted computers on or off.

    ``on``/``off``, ``already-on``/``already-off``, ``not-linked``,
    ``not-on-cable``, ``wrong-phone``, ``store-failed`` or a failure code.
    """
    try:
        link = links.load()
    except StoreError:
        return "not-linked"
    if link is None:
        return "not-linked"
    session = _on_cable_session(link, connect, timeout)
    if session is None:
        return "not-on-cable"
    try:
        with session:
            if session.unique_id() != link.udid:
                return "wrong-phone"
            current = _wifi_connections(session)
            if current is None:
                current = False           # never set: off
            if current is on:
                return "already-on" if on else "already-off"
            session.set_value(WIFI_CONNECTIONS, on, domain=WIRELESS_DOMAIN)
    except LockdownFailure as error:
        return error.code
    try:
        links.save(Link(link.udid, link.record, wifi_switched_on=on))
    except (StoreError, OSError):
        return "store-failed"
    return "on" if on else "off"


def unlink_phone(links: LinkStore, *, connect: Connect | None = None,
                 timeout: float = DEFAULT_TIMEOUT) -> tuple[str, str]:
    """Delete the stored link. Returns (``unlinked``/``none``, Wi-Fi step):
    the step is "" (nothing to do), ``off``, ``not-on-cable`` or a failure
    code, for Wi-Fi connections that :func:`switch_wifi` switched on."""
    try:
        link = links.load()
    except StoreError:
        link = None                     # damaged: delete it all the same
    wifi = ""
    if link is not None and link.wifi_switched_on:
        session = _on_cable_session(link, connect, timeout)
        if session is None:
            wifi = "not-on-cable"
        else:
            try:
                with session:
                    if session.unique_id() != link.udid:
                        wifi = "wrong-phone"
                    else:
                        session.set_value(WIFI_CONNECTIONS, False, domain=WIRELESS_DOMAIN)
                        wifi = "off"
            except LockdownFailure as error:
                wifi = error.code
    existed = links.forget()
    return ("unlinked" if existed or link is not None else "none", wifi)

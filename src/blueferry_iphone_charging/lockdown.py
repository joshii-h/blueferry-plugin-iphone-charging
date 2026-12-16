"""A small client for an iPhone's lockdownd, standard library only.

Acknowledgement: the message names, keys and the order of the steps come
from the protocol as documented by pymobiledevice3
(https://github.com/doronz88/pymobiledevice3) and by libimobiledevice /
usbmuxd (https://libimobiledevice.org). This is an independent
implementation written from those facts; no code was taken from either.
It was first written for blueferry-plugin-watch (same author) and copied
from there without its Watch-only parts.

The exchange, as this module speaks it:

1. A stream to TCP port 62078 of the phone (through usbmuxd, or directly
   over Wi-Fi; that is the caller's ``dial``). Every message either way is
   a 4-byte big-endian length followed by a plist dictionary. Requests
   carry ``Label`` and ``Request``; replies name the same ``Request`` and
   carry ``Error`` when refused.
2. ``QueryType`` must answer ``com.apple.mobile.lockdown``.
3. ``StartSession`` with the pair record's ``HostID`` and ``SystemBUID``.
   With ``EnableSessionSSL`` the same stream continues inside TLS, the host
   authenticating with the record's host certificate and key.
4. ``GetValue``/``SetValue`` (``Domain``, ``Key``, ``Value``); a
   ``GetValue`` with a ``Domain`` and no ``Key`` answers the whole domain
   as a dictionary (``com.apple.mobile.battery``: ``BatteryIsCharging``,
   ``ExternalConnected``, ``FullyCharged``, ``BatteryCurrentCapacity``).
   ``StartService`` (``Service``) → ``Port`` and ``EnableServiceSSL``; a
   service is a new stream to that port, in TLS when asked.
5. Over Wi-Fi the phone drops a host unless it answers the heartbeat
   service: every ``Marco`` gets a ``Polo``.

**What TLS verifies, and what not.** The pair record is a private PKI the
host made when the phone was trusted: a root, the host certificate and a
*device certificate* for the phone's key, often signed with SHA-1. There
is no hostname and no public CA, so OpenSSL's chain verification is
switched off (``CERT_NONE``, and security level 0 so that SHA-1 records
load at all). Instead, after every handshake (session and each service)
the public key of the certificate the phone presented is compared with the
public key of the record's ``DeviceCertificate``; anything else ends the
connection (``pin``). So a peer is accepted only if it holds the private
key of the device certificate in the record, the phone that was trusted.
Not checked: validity dates, the signature on the device certificate and
revocation (the record itself is the trust anchor; the dates of such
records are not maintained). pymobiledevice3 does not compare the device's
certificate at all.

The host key is handed to OpenSSL through an anonymous in-memory file
(``memfd_create``); only where that is impossible through a 0600 file in a
fresh 0700 directory (in ``$XDG_RUNTIME_DIR`` when set) that is removed
right after loading. It is never written anywhere else.
"""
from __future__ import annotations

import logging
import os
import plistlib
import re
import socket
import ssl
import struct
import tempfile
import threading
from collections.abc import Callable
from typing import Any

from blueferry_iphone_charging.store import PairRecord, valid_udid

log = logging.getLogger(__name__)

LOCKDOWN_PORT = 62078
LOCKDOWN_TYPE = "com.apple.mobile.lockdown"
HEARTBEAT_SERVICE = "com.apple.mobile.heartbeat"
WIRELESS_DOMAIN = "com.apple.mobile.wireless_lockdown"
WIFI_CONNECTIONS = "EnableWifiConnections"
BATTERY_DOMAIN = "com.apple.mobile.battery"
LABEL = "blueferry-iphone-charging"
MAX_MESSAGE = 256 * 1024
DEFAULT_TIMEOUT = 8.0

Dial = Callable[[int], socket.socket]
_ERROR_CODE = re.compile(r"[A-Za-z]{1,48}")


class LockdownFailure(Exception):
    """Something between this computer and the phone did not work.

    ``code`` is content-free and safe to log: ``unreachable``, ``timeout``,
    ``closed``, ``tls``, ``pin``, ``record``, ``garbled`` or
    ``refused:<lockdown error name>``.
    """

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _refused(error: Any) -> LockdownFailure:
    name = error if isinstance(error, str) and _ERROR_CODE.fullmatch(error) else "Unknown"
    return LockdownFailure(f"refused:{name}")


# ---- framing -----------------------------------------------------------------------------


def send_message(stream: Any, payload: dict[str, Any]) -> None:
    body = plistlib.dumps(payload, fmt=plistlib.FMT_XML)
    try:
        stream.sendall(struct.pack(">I", len(body)) + body)
    except TimeoutError:
        raise LockdownFailure("timeout") from None
    except ssl.SSLError:
        raise LockdownFailure("tls") from None
    except OSError:
        raise LockdownFailure("closed") from None


def _read_exactly(stream: Any, count: int) -> bytes:
    parts: list[bytes] = []
    missing = count
    while missing:
        try:
            chunk = stream.recv(min(missing, 65536))
        except TimeoutError:
            raise LockdownFailure("timeout") from None
        except ssl.SSLError:
            raise LockdownFailure("tls") from None
        except OSError:
            raise LockdownFailure("closed") from None
        if not chunk:
            raise LockdownFailure("closed")
        parts.append(chunk)
        missing -= len(chunk)
    return b"".join(parts)


def receive_message(stream: Any, limit: int = MAX_MESSAGE) -> dict[str, Any]:
    """One length-prefixed plist dictionary; ``garbled`` for anything else.

    The length is checked before the body is read, so an oversized message
    costs nothing. plistlib refuses XML entity declarations.
    """
    (size,) = struct.unpack(">I", _read_exactly(stream, 4))
    if not 0 < size <= limit:
        raise LockdownFailure("garbled")
    body = _read_exactly(stream, size)
    try:
        message = plistlib.loads(body)
    except Exception:
        raise LockdownFailure("garbled") from None
    if not isinstance(message, dict):
        raise LockdownFailure("garbled")
    return message


# ---- certificates ---------------------------------------------------------------------------


def _element(data: bytes, start: int, end: int) -> tuple[int, int, int, int]:
    """The DER element at ``start``: (tag, content start, content end, element end)."""
    if start + 2 > end:
        raise LockdownFailure("garbled")
    tag, first = data[start], data[start + 1]
    position = start + 2
    if first < 0x80:
        length = first
    else:
        count = first & 0x7F
        if not 0 < count <= 3 or position + count > end:
            raise LockdownFailure("garbled")
        length = int.from_bytes(data[position:position + count], "big")
        position += count
    if position + length > end:
        raise LockdownFailure("garbled")
    return tag, position, position + length, position + length


def public_key_info(der: bytes) -> bytes:
    """The ``subjectPublicKeyInfo`` element of an X.509 certificate (DER).

    Certificate → tbsCertificate → [version], serial, signature algorithm,
    issuer, validity, subject, *subjectPublicKeyInfo*.
    """
    tag, start, end, _ = _element(der, 0, len(der))
    if tag != 0x30:
        raise LockdownFailure("garbled")
    tag, start, end, _ = _element(der, start, end)
    if tag != 0x30:
        raise LockdownFailure("garbled")
    position = start
    if position < end and der[position] == 0xA0:          # explicit version
        position = _element(der, position, end)[3]
    expected = (0x02, 0x30, 0x30, 0x30, 0x30)            # serial … subject
    for want in expected:
        tag, _, _, position = _element(der, position, end)
        if tag != want:
            raise LockdownFailure("garbled")
    tag, _, _, finish = _element(der, position, end)
    if tag != 0x30:
        raise LockdownFailure("garbled")
    return bytes(der[position:finish])


def _pem_to_der(pem: bytes) -> bytes:
    try:
        return ssl.PEM_cert_to_DER_cert(pem.decode("ascii").strip())
    except (ValueError, UnicodeDecodeError):
        raise LockdownFailure("record") from None


class _Identity:
    """The host's TLS side of a pair record and the pinned device key."""

    def __init__(self, record: PairRecord) -> None:
        self.pinned = public_key_info(_pem_to_der(record.device_certificate))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE      # see the module docstring: pinned below
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.set_ciphers("DEFAULT:@SECLEVEL=0")
        _load_identity(context, record.host_certificate.rstrip(b"\n") + b"\n"
                       + record.host_private_key)
        self.context = context

    def secure(self, sock: socket.socket) -> ssl.SSLSocket:
        try:
            secured = self.context.wrap_socket(sock)
        except TimeoutError:
            raise LockdownFailure("timeout") from None
        except ssl.SSLError:
            raise LockdownFailure("tls") from None
        except OSError:
            raise LockdownFailure("closed") from None
        presented = secured.getpeercert(binary_form=True)
        try:
            matches = presented is not None and public_key_info(presented) == self.pinned
        except LockdownFailure:
            matches = False
        if not matches:
            _close(secured)
            raise LockdownFailure("pin")
        return secured


def _load_identity(context: ssl.SSLContext, pem: bytes) -> None:
    """``load_cert_chain`` wants a path; give it one that is only memory."""
    try:
        memory = os.memfd_create("blueferry-iphone-charging-identity", os.MFD_CLOEXEC)
    except (AttributeError, OSError):
        memory = -1
    if memory >= 0:
        try:
            os.write(memory, pem)
            context.load_cert_chain(f"/proc/self/fd/{memory}")
            return
        except ssl.SSLError:
            raise LockdownFailure("record") from None
        except OSError:
            pass                                    # no /proc: the fallback below
        finally:
            os.close(memory)
    folder = tempfile.mkdtemp(prefix="blueferry-iphone-charging-",
                              dir=os.environ.get("XDG_RUNTIME_DIR") or None)
    path = os.path.join(folder, "identity.pem")
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            os.write(descriptor, pem)
        finally:
            os.close(descriptor)
        context.load_cert_chain(path)
    except ssl.SSLError:
        raise LockdownFailure("record") from None
    finally:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        os.rmdir(folder)


def _close(stream: Any) -> None:
    try:
        stream.close()
    except OSError:
        pass


# ---- the session ---------------------------------------------------------------------------


class Session:
    """One lockdown session with a phone, as a context manager.

    ``dial(port)`` opens a plain stream to a port of the phone; it may raise
    ``OSError``. Every socket gets ``timeout`` seconds per operation.
    """

    def __init__(self, dial: Dial, record: PairRecord, *, timeout: float = DEFAULT_TIMEOUT,
                 label: str = LABEL) -> None:
        self._dial = dial
        self._record = record
        self._timeout = timeout
        self._label = label
        self._identity: _Identity | None = None
        self._stream: Any = None
        self._session_id: str | None = None
        self._heartbeat: Any = None
        self.secure = False

    def __enter__(self) -> Session:
        return self.open()

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _connect(self, port: int) -> socket.socket:
        try:
            sock = self._dial(port)
        except TimeoutError:
            raise LockdownFailure("timeout") from None
        except OSError:
            raise LockdownFailure("unreachable") from None
        sock.settimeout(self._timeout)
        return sock

    def _tls(self, sock: socket.socket) -> ssl.SSLSocket:
        if self._identity is None:
            self._identity = _Identity(self._record)
        return self._identity.secure(sock)

    def open(self) -> Session:
        self._stream = self._connect(LOCKDOWN_PORT)
        try:
            if self._ask("QueryType").get("Type") != LOCKDOWN_TYPE:
                raise LockdownFailure("garbled")
            reply = self._ask("StartSession", HostID=self._record.host_id,
                              SystemBUID=self._record.system_buid)
            session_id = reply.get("SessionID")
            self._session_id = session_id if isinstance(session_id, str) else None
            if reply.get("EnableSessionSSL") is True:
                self._stream = self._tls(self._stream)
                self.secure = True
        except BaseException:
            self.close()
            raise
        return self

    def _ask(self, request: str, **fields: Any) -> dict[str, Any]:
        if self._stream is None:
            raise LockdownFailure("closed")
        send_message(self._stream, {"Label": self._label, "Request": request, **fields})
        reply = receive_message(self._stream)
        if reply.get("Request") != request:
            raise LockdownFailure("garbled")
        if "Error" in reply:
            raise _refused(reply["Error"])
        return reply

    def unique_id(self) -> str:
        value = self.value("UniqueDeviceID")
        if not valid_udid(value):
            raise LockdownFailure("garbled")
        return value

    def value(self, key: str, domain: str | None = None) -> Any:
        fields: dict[str, Any] = {"Key": key}
        if domain:
            fields["Domain"] = domain
        reply = self._ask("GetValue", **fields)
        if "Value" not in reply:
            raise LockdownFailure("garbled")
        return reply["Value"]

    def domain_values(self, domain: str) -> dict[str, Any]:
        """Every value of ``domain`` (``GetValue`` with a domain and no key)."""
        reply = self._ask("GetValue", Domain=domain)
        values = reply.get("Value")
        if not isinstance(values, dict):
            raise LockdownFailure("garbled")
        return values

    def set_value(self, key: str, value: Any, domain: str | None = None) -> None:
        fields: dict[str, Any] = {"Key": key, "Value": value}
        if domain:
            fields["Domain"] = domain
        self._ask("SetValue", **fields)

    def open_service(self, name: str) -> Any:
        """Start ``name`` and return a stream to it (in TLS when asked)."""
        reply = self._ask("StartService", Service=name)
        port = reply.get("Port")
        if isinstance(port, bool) or not isinstance(port, int) or not 0 < port < 65536:
            raise LockdownFailure("garbled")
        sock = self._connect(port)
        if reply.get("EnableServiceSSL") is True:
            return self._tls(sock)
        return sock

    def start_heartbeat(self) -> None:
        """Answer the phone's heartbeat in the background (needed over Wi-Fi).
        A heartbeat that cannot be started is left for the next step to show."""
        if self._heartbeat is not None:
            return
        try:
            stream = self.open_service(HEARTBEAT_SERVICE)
        except LockdownFailure as failure:
            log.debug("no heartbeat: %s", failure.code)
            return
        stream.settimeout(None)         # waits for the next Marco until closed
        self._heartbeat = stream
        threading.Thread(target=_keep_alive, args=(stream,), daemon=True,
                         name="blueferry-iphone-charging-heartbeat").start()

    def close(self) -> None:
        stream, self._stream = self._stream, None
        heartbeat, self._heartbeat = self._heartbeat, None
        if stream is not None and self._session_id is not None:
            try:
                send_message(stream, {"Label": self._label, "Request": "StopSession",
                                      "SessionID": self._session_id})
                receive_message(stream)
            except LockdownFailure:
                pass
        self._session_id = None
        if heartbeat is not None:
            # Wakes the heartbeat thread, which is blocked in recv.
            try:
                heartbeat.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        for item in (heartbeat, stream):
            if item is not None:
                _close(item)


def _keep_alive(stream: Any) -> None:
    try:
        while True:
            if receive_message(stream).get("Command") == "Marco":
                send_message(stream, {"Command": "Polo"})
    except LockdownFailure:
        pass                            # closed with the session, or lost

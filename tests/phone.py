"""A scripted iPhone for the lockdown client: lockdownd with its battery
domain, and the heartbeat, served over local socket pairs from threads.

Nothing here touches a network or a device. ``FakePhone.dial(port)`` is
what the client's transport does on a real phone (a usbmux ``Connect`` or a
TCP connection): it hands back one end of a ``socket.socketpair`` and serves
the other end. TLS uses the fake certificates in ``tests/data`` (the device
certificate is SHA-1 signed, like in old pair records) and checks that the
client presents the host certificate of the pair record.

The knobs (``udid``, ``battery``, ``device_cert``, ``reply_override``, …)
script the edge cases; ``log`` records the requests in order.
"""
from __future__ import annotations

import plistlib
import socket
import ssl
import struct
import threading
from collections.abc import Callable
from typing import Any

from fakes import (
    DATA,
    HOST_ID,
    PHONE_BT_ADDRESS,
    PHONE_NAME,
    PHONE_SERIAL,
    PHONE_UDID,
    SYSTEM_BUID,
)

LOCKDOWN_PORT = 62078
HEARTBEAT = "com.apple.mobile.heartbeat"
WIRELESS = "com.apple.mobile.wireless_lockdown"
BATTERY = "com.apple.mobile.battery"


def frame(payload: Any) -> bytes:
    body = plistlib.dumps(payload)
    return struct.pack(">I", len(body)) + body


def read_frame(stream: Any) -> dict | None:
    header = _exactly(stream, 4)
    if header is None:
        return None
    (size,) = struct.unpack(">I", header)
    body = _exactly(stream, size)
    return None if body is None else plistlib.loads(body)


def _exactly(stream: Any, size: int) -> bytes | None:
    data = b""
    while len(data) < size:
        try:
            chunk = stream.recv(size - len(data))
        except (OSError, ssl.SSLError):
            return None
        if not chunk:
            return None
        data += chunk
    return data


def server_context(cert: str = "device") -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.set_ciphers("DEFAULT:@SECLEVEL=0")
    context.load_cert_chain(DATA / f"{cert}.pem", DATA / f"{cert}.key")
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_verify_locations(DATA / "root.pem")
    return context


class FakePhone:
    def __init__(self) -> None:
        self.udid = PHONE_UDID
        self.host_id = HOST_ID
        self.session_ssl = True
        self.service_ssl = True
        #: The certificate the phone presents ("device" matches the record).
        self.device_cert = "device"
        self.service_cert = "device"
        #: The battery domain as an iPhone 15 (iOS 27.3) answered it.
        self.battery: Any = {"BatteryCurrentCapacity": 86, "BatteryIsCharging": True,
                             "ExternalConnected": True, "FullyCharged": False}
        #: Values without a domain (identifiers the plugin must never pass on).
        self.values: dict[str, Any] = {"BluetoothAddress": PHONE_BT_ADDRESS.lower(),
                                       "SerialNumber": PHONE_SERIAL, "DeviceName": PHONE_NAME}
        #: Whether the phone reports ``EnableWifiConnections`` at all; a real
        #: iPhone that never had it set answers ``MissingValue``.
        self.wifi_reports = True
        self.wifi_connections = False
        self.heartbeat_marcos = 1
        #: Raw bytes the lockdown port sends instead of its next reply.
        self.raw_reply: dict[str, bytes] = {}
        #: Replies replacing the normal one, by request name.
        self.reply_override: dict[str, dict] = {}
        #: Requests the phone never answers (the client must time out).
        self.silent: set[str] = set()
        self.log: list[tuple] = []
        self.polos = 0
        self.client_cert_seen = False
        self._services: dict[int, Callable[[Any], None]] = {}
        self._next_port = 49152
        self._threads: list[threading.Thread] = []
        self._sockets: list[socket.socket] = []
        self.refuse_dial = False

    # ---- the transport side -------------------------------------------------------

    def dial(self, port: int) -> socket.socket:
        if self.refuse_dial:
            raise ConnectionRefusedError("refused")
        self.log.append(("dial", port))
        ours, theirs = socket.socketpair()
        self._sockets += [ours, theirs]
        if port == LOCKDOWN_PORT:
            handler: Callable[[Any], None] | None = self._lockdown
        else:
            handler = self._services.pop(port, None)
        if handler is None:
            theirs.close()
            raise ConnectionRefusedError("no such port")
        thread = threading.Thread(target=self._serve, args=(handler, theirs), daemon=True)
        thread.start()
        self._threads.append(thread)
        return ours

    def close(self) -> None:
        for sock in self._sockets:
            try:
                # shutdown wakes a thread blocked on the socket; close alone may not.
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        for thread in self._threads:
            thread.join(timeout=5)

    def _serve(self, handler: Callable[[Any], None], sock: socket.socket) -> None:
        try:
            handler(sock)
        except (OSError, ssl.SSLError):
            pass
        finally:
            try:
                sock.close()
            except OSError:
                pass

    def _secure(self, sock: socket.socket, cert: str) -> ssl.SSLSocket:
        secured = server_context(cert).wrap_socket(sock, server_side=True)
        if secured.getpeercert(binary_form=True):
            self.client_cert_seen = True
        return secured

    # ---- lockdownd ----------------------------------------------------------------------

    def _lockdown(self, stream: Any) -> None:
        while True:
            message = read_frame(stream)
            if message is None:
                return
            name = message.get("Request")
            self.log.append(("lockdown", name, message.get("Domain"), message.get("Key")))
            if name in self.silent:
                read_frame(stream)          # hang until the client gives up
                return
            if name in self.raw_reply:
                stream.sendall(self.raw_reply[name])
                continue
            reply, secure_after = self._answer(message)
            stream.sendall(frame(reply))
            if secure_after:
                stream = self._secure(stream, self.device_cert)

    def _answer(self, message: dict) -> tuple[dict, bool]:
        name = message.get("Request")
        if name in self.reply_override:
            return self.reply_override[name], False
        if name == "QueryType":
            return {"Request": name, "Type": "com.apple.mobile.lockdown"}, False
        if name == "StartSession":
            if message.get("HostID") != self.host_id or message.get("SystemBUID") != SYSTEM_BUID:
                return {"Request": name, "Error": "InvalidHostID"}, False
            return ({"Request": name, "SessionID": "FAKE-SESSION",
                     "EnableSessionSSL": self.session_ssl}, self.session_ssl)
        if name == "StopSession":
            return {"Request": name, "Result": "Success"}, False
        if name == "GetValue":
            domain, key = message.get("Domain"), message.get("Key")
            if domain is None and key == "UniqueDeviceID":
                return {"Request": name, "Key": key, "Value": self.udid}, False
            if domain is None and key in self.values:
                return {"Request": name, "Key": key, "Value": self.values[key]}, False
            if domain == BATTERY and key is None:
                if self.battery is None:
                    return {"Request": name, "Error": "MissingValue"}, False
                return {"Request": name, "Domain": domain, "Value": self.battery}, False
            if domain == WIRELESS and key == "EnableWifiConnections":
                if not self.wifi_reports:
                    return {"Request": name, "Error": "MissingValue"}, False
                return {"Request": name, "Domain": domain, "Key": key,
                        "Value": self.wifi_connections}, False
            return {"Request": name, "Error": "MissingValue"}, False
        if name == "SetValue":
            if (message.get("Domain"), message.get("Key")) == (WIRELESS, "EnableWifiConnections"):
                self.wifi_connections = bool(message.get("Value"))
                return {"Request": name}, False
            return {"Request": name, "Error": "SetProhibited"}, False
        if name == "StartService":
            service = message.get("Service")
            handlers = {HEARTBEAT: self._heartbeat}
            if service not in handlers:
                return {"Request": name, "Error": "InvalidService"}, False
            port = self._next_port
            self._next_port += 1
            self._services[port] = handlers[service]
            return {"Request": name, "Service": service, "Port": port,
                    "EnableServiceSSL": self.service_ssl}, False
        return {"Request": name, "Error": "UnknownRequest"}, False

    # ---- services -------------------------------------------------------------------------

    def _heartbeat(self, sock: socket.socket) -> None:
        stream: Any = self._secure(sock, self.service_cert) if self.service_ssl else sock
        for _ in range(self.heartbeat_marcos):
            stream.sendall(frame({"Command": "Marco", "Interval": 10}))
            answer = read_frame(stream)
            if answer is None:
                return
            if answer.get("Command") == "Polo":
                self.polos += 1
        read_frame(stream)


# ---- usbmuxd ----------------------------------------------------------------------------------


def mux_frame(payload: dict, tag: int, *, version: int = 1, kind: int = 8) -> bytes:
    body = plistlib.dumps(payload)
    return struct.pack("<IIII", 16 + len(body), version, kind, tag) + body


class FakeUsbmuxd:
    """usbmuxd's plist protocol on a socket pair: ``ListDevices``,
    ``ReadPairRecord`` and ``Connect`` (which then hands the stream to the
    fake phone's port)."""

    def __init__(self, phone: FakePhone | None = None) -> None:
        from fakes import fake_record_plist

        self.phone = phone
        self.devices: list[dict] = [{
            "MessageType": "Attached", "DeviceID": 7,
            "Properties": {"SerialNumber": PHONE_UDID, "ConnectionType": "USB",
                           "DeviceID": 7, "ProductID": 0x12A8},
        }]
        self.records: dict[str, bytes] = {PHONE_UDID: plistlib.dumps(fake_record_plist())}
        self.requests: list[dict] = []
        self.raw: bytes | None = None       # sent instead of the next reply
        self.reply_tag_offset = 0
        self.available = True
        self._threads: list[threading.Thread] = []
        self._sockets: list[socket.socket] = []

    def connect(self) -> socket.socket:
        if not self.available:
            raise FileNotFoundError("no usbmuxd")
        ours, theirs = socket.socketpair()
        self._sockets += [ours, theirs]
        thread = threading.Thread(target=self._serve, args=(theirs,), daemon=True)
        thread.start()
        self._threads.append(thread)
        return ours

    def close(self) -> None:
        for sock in self._sockets:
            try:
                # shutdown wakes a thread blocked on the socket; close alone may not.
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        for thread in self._threads:
            thread.join(timeout=5)

    def _serve(self, sock: socket.socket) -> None:
        try:
            while True:
                header = _exactly(sock, 16)
                if header is None:
                    return
                size, version, kind, tag = struct.unpack("<IIII", header)
                body = _exactly(sock, size - 16)
                if body is None:
                    return
                request = plistlib.loads(body)
                request["_header"] = (version, kind)
                self.requests.append(request)
                if self.raw is not None:
                    sock.sendall(self.raw)
                    continue
                reply_tag = tag + self.reply_tag_offset
                kind_name = request.get("MessageType")
                if kind_name == "ListDevices":
                    sock.sendall(mux_frame({"DeviceList": self.devices}, reply_tag))
                elif kind_name == "ReadPairRecord":
                    data = self.records.get(request.get("PairRecordID"))
                    reply = ({"PairRecordData": data} if data is not None
                             else {"MessageType": "Result", "Number": 2})
                    sock.sendall(mux_frame(reply, reply_tag))
                elif kind_name == "Connect":
                    port = socket.ntohs(request["PortNumber"])
                    known = any(d["DeviceID"] == request.get("DeviceID") for d in self.devices)
                    if not known or self.phone is None:
                        sock.sendall(mux_frame({"MessageType": "Result", "Number": 2}, reply_tag))
                        continue
                    try:
                        upstream = self.phone.dial(port)
                    except ConnectionRefusedError:
                        sock.sendall(mux_frame({"MessageType": "Result", "Number": 3}, reply_tag))
                        continue
                    sock.sendall(mux_frame({"MessageType": "Result", "Number": 0}, reply_tag))
                    _pump(sock, upstream)
                    return
                else:
                    sock.sendall(mux_frame({"MessageType": "Result", "Number": 1}, reply_tag))
        except OSError:
            pass
        finally:
            sock.close()


def _pump(a: socket.socket, b: socket.socket) -> None:
    """Copy bytes both ways until one side closes."""
    import selectors

    selector = selectors.DefaultSelector()
    selector.register(a, selectors.EVENT_READ, b)
    selector.register(b, selectors.EVENT_READ, a)
    try:
        while True:
            for key, _ in selector.select():
                data = key.fileobj.recv(65536)
                if not data:
                    return
                key.data.sendall(data)
    except OSError:
        return
    finally:
        b.close()

"""The small lockdown client: framing, session, TLS with the pinned device
certificate, the battery domain, services and the heartbeat, against a
scripted phone."""
from __future__ import annotations

import io
import plistlib
import socket
import ssl
import struct
import time

import pytest
from fakes import DATA, PHONE_UDID, fake_link
from phone import BATTERY, HEARTBEAT, LOCKDOWN_PORT, WIRELESS, FakePhone, frame, read_frame

from blueferry_iphone_charging import lockdown
from blueferry_iphone_charging.lockdown import (
    MAX_MESSAGE,
    LockdownFailure,
    Session,
    public_key_info,
    receive_message,
    send_message,
)

TIMEOUT = 2.0


class Pipe:
    """An in-memory stream: what was sent, and what to receive."""

    def __init__(self, incoming: bytes = b"", chunk: int = 1 << 20) -> None:
        self.sent = bytearray()
        self.incoming = io.BytesIO(incoming)
        self.chunk = chunk

    def sendall(self, data: bytes) -> None:
        self.sent += data

    def recv(self, size: int) -> bytes:
        return self.incoming.read(min(size, self.chunk))


@pytest.fixture
def phone():
    fake = FakePhone()
    yield fake
    fake.close()


def session(phone: FakePhone, **kwargs) -> Session:
    return Session(phone.dial, fake_link().record, timeout=kwargs.pop("timeout", TIMEOUT),
                   **kwargs)


# ---- framing ------------------------------------------------------------------------------


def test_a_message_is_a_big_endian_length_and_a_plist() -> None:
    pipe = Pipe()
    send_message(pipe, {"Request": "QueryType", "Label": "blueferry-iphone-charging"})
    (size,) = struct.unpack(">I", pipe.sent[:4])
    assert size == len(pipe.sent) - 4
    assert plistlib.loads(bytes(pipe.sent[4:])) == {
        "Request": "QueryType", "Label": "blueferry-iphone-charging"}


@pytest.mark.parametrize("fmt", [plistlib.FMT_XML, plistlib.FMT_BINARY])
def test_receive_reads_xml_and_binary_plists_in_pieces(fmt) -> None:
    body = plistlib.dumps({"Type": "com.apple.mobile.lockdown"}, fmt=fmt)
    pipe = Pipe(struct.pack(">I", len(body)) + body, chunk=3)
    assert receive_message(pipe) == {"Type": "com.apple.mobile.lockdown"}


@pytest.mark.parametrize(("data", "code"), [
    (b"", "closed"),                                        # nothing at all
    (b"\x00\x00", "closed"),                                # truncated length
    (struct.pack(">I", 50) + b"<?xml", "closed"),           # truncated body
    (struct.pack(">I", 0), "garbled"),                      # empty message
    (struct.pack(">I", MAX_MESSAGE + 1) + b"x", "garbled"), # oversized
    (struct.pack(">I", 9) + b"not plist", "garbled"),       # garbage
    (frame(["a", "list"]), "garbled"),                      # not a dictionary
    (frame("text"), "garbled"),
])
def test_receive_refuses_broken_messages(data: bytes, code: str) -> None:
    with pytest.raises(LockdownFailure) as caught:
        receive_message(Pipe(data))
    assert caught.value.code == code


def test_receive_refuses_xml_entities() -> None:
    body = (b'<?xml version="1.0"?><!DOCTYPE plist [<!ENTITY a "aaaa">]>'
            b'<plist version="1.0"><dict><key>k</key><string>&a;</string></dict></plist>')
    with pytest.raises(LockdownFailure) as caught:
        receive_message(Pipe(struct.pack(">I", len(body)) + body))
    assert caught.value.code == "garbled"


def test_oversized_message_is_not_read() -> None:
    pipe = Pipe(struct.pack(">I", 0xFFFFFFFF))
    with pytest.raises(LockdownFailure):
        receive_message(pipe)
    assert pipe.incoming.tell() == 4


# ---- certificates ---------------------------------------------------------------------------


def test_public_key_info_of_a_certificate() -> None:
    device = ssl.PEM_cert_to_DER_cert((DATA / "device.pem").read_text())
    other = ssl.PEM_cert_to_DER_cert((DATA / "other.pem").read_text())
    key = public_key_info(device)
    assert key[0] == 0x30 and key in device
    assert key != public_key_info(other)


@pytest.mark.parametrize("der", [b"", b"\x30", b"\x30\x84\xff\xff\xff\xff", b"\x02\x01\x00",
                                 b"\x30\x03\x30\x01\x00"])
def test_public_key_info_refuses_garbage(der: bytes) -> None:
    with pytest.raises(LockdownFailure) as caught:
        public_key_info(der)
    assert caught.value.code == "garbled"


# ---- session ---------------------------------------------------------------------------------


def test_session_start_with_tls(phone: FakePhone) -> None:
    with session(phone) as s:
        assert s.secure
        assert s.unique_id() == PHONE_UDID
    assert phone.client_cert_seen
    requests = [entry[1] for entry in phone.log if entry[0] == "lockdown"]
    assert requests == ["QueryType", "StartSession", "GetValue", "StopSession"]
    assert phone.log[0] == ("dial", LOCKDOWN_PORT)


def test_session_without_tls(phone: FakePhone) -> None:
    phone.session_ssl = False
    with session(phone) as s:
        assert not s.secure
        assert s.unique_id() == PHONE_UDID


def test_start_session_sends_host_id_and_buid(phone: FakePhone) -> None:
    phone.host_id = "SOMEONE-ELSE"
    with pytest.raises(LockdownFailure) as caught:
        session(phone).open()
    assert caught.value.code == "refused:InvalidHostID"


def test_a_device_certificate_other_than_the_records_is_refused(phone: FakePhone) -> None:
    phone.device_cert = "other"
    with pytest.raises(LockdownFailure) as caught:
        session(phone).open()
    assert caught.value.code == "pin"


def test_not_lockdownd(phone: FakePhone) -> None:
    phone.reply_override["QueryType"] = {"Request": "QueryType", "Type": "something.else"}
    with pytest.raises(LockdownFailure) as caught:
        session(phone).open()
    assert caught.value.code == "garbled"


def test_reply_to_another_request_is_refused(phone: FakePhone) -> None:
    phone.reply_override["QueryType"] = {"Request": "GetValue", "Type": "x"}
    with pytest.raises(LockdownFailure) as caught:
        session(phone).open()
    assert caught.value.code == "garbled"


def test_garbage_from_lockdownd(phone: FakePhone) -> None:
    phone.raw_reply["QueryType"] = struct.pack(">I", 7) + b"garbage"
    with pytest.raises(LockdownFailure) as caught:
        session(phone).open()
    assert caught.value.code == "garbled"


def test_error_codes_are_sanitised(phone: FakePhone) -> None:
    phone.reply_override["StartSession"] = {"Request": "StartSession",
                                            "Error": "Bad <stuff> 00008130-001A"}
    with pytest.raises(LockdownFailure) as caught:
        session(phone).open()
    assert caught.value.code == "refused:Unknown"


def test_a_silent_phone_times_out(phone: FakePhone) -> None:
    phone.silent.add("StartSession")
    with pytest.raises(LockdownFailure) as caught:
        session(phone, timeout=0.3).open()
    assert caught.value.code == "timeout"


def test_unreachable(phone: FakePhone) -> None:
    phone.refuse_dial = True
    with pytest.raises(LockdownFailure) as caught:
        session(phone).open()
    assert caught.value.code == "unreachable"


def test_values(phone: FakePhone) -> None:
    with session(phone) as s:
        assert s.value("EnableWifiConnections", domain=WIRELESS) is False
        s.set_value("EnableWifiConnections", True, domain=WIRELESS)
        assert s.value("EnableWifiConnections", domain=WIRELESS) is True
        with pytest.raises(LockdownFailure) as caught:
            s.value("NoSuchKey")
        assert caught.value.code == "refused:MissingValue"
    assert phone.wifi_connections is True


def test_battery_domain(phone: FakePhone) -> None:
    with session(phone) as s:
        assert s.domain_values(BATTERY) == {
            "BatteryCurrentCapacity": 86, "BatteryIsCharging": True,
            "ExternalConnected": True, "FullyCharged": False}
    assert ("lockdown", "GetValue", BATTERY, None) in phone.log
    assert lockdown.BATTERY_DOMAIN == BATTERY


def test_battery_domain_refused_or_not_a_dictionary(phone: FakePhone) -> None:
    phone.battery = None
    with session(phone) as s, pytest.raises(LockdownFailure) as caught:
        s.domain_values(BATTERY)
    assert caught.value.code == "refused:MissingValue"
    phone.battery = ["not", "a", "dict"]
    with session(phone) as s, pytest.raises(LockdownFailure) as caught:
        s.domain_values(BATTERY)
    assert caught.value.code == "garbled"


# ---- services and the heartbeat -------------------------------------------------------------


def test_service_start_in_tls(phone: FakePhone) -> None:
    with session(phone) as s:
        stream = s.open_service(HEARTBEAT)
        assert isinstance(stream, ssl.SSLSocket)
        assert read_frame(stream)["Command"] == "Marco"
        stream.close()
    assert ("lockdown", "StartService", None, None) in phone.log


def test_service_without_tls(phone: FakePhone) -> None:
    phone.service_ssl = False
    with session(phone) as s:
        stream = s.open_service(HEARTBEAT)
        assert not isinstance(stream, ssl.SSLSocket)
        assert read_frame(stream)["Command"] == "Marco"
        stream.close()


def test_service_certificate_is_pinned_too(phone: FakePhone) -> None:
    phone.service_cert = "other"
    with session(phone) as s, pytest.raises(LockdownFailure) as caught:
        s.open_service(HEARTBEAT)
    assert caught.value.code == "pin"


def test_service_refused(phone: FakePhone) -> None:
    with session(phone) as s, pytest.raises(LockdownFailure) as caught:
        s.open_service("com.apple.no.such.service")
    assert caught.value.code == "refused:InvalidService"


@pytest.mark.parametrize("reply", [
    {"Request": "StartService", "Port": "49152"},
    {"Request": "StartService", "Port": 0},
    {"Request": "StartService", "Port": 70000},
    {"Request": "StartService", "Port": True},
    {"Request": "StartService"},
])
def test_service_with_a_bad_port(phone: FakePhone, reply: dict) -> None:
    phone.reply_override["StartService"] = reply
    with session(phone) as s, pytest.raises(LockdownFailure) as caught:
        s.open_service(HEARTBEAT)
    assert caught.value.code == "garbled"


def test_heartbeat_is_answered(phone: FakePhone) -> None:
    phone.heartbeat_marcos = 2
    with session(phone) as s:
        s.start_heartbeat()
        s.start_heartbeat()             # once is enough
        assert s.domain_values(BATTERY)["BatteryIsCharging"] is True
        deadline = time.monotonic() + 5
        while phone.polos < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
    assert phone.polos == 2
    assert sum(entry[:2] == ("lockdown", "StartService") for entry in phone.log) == 1


def test_heartbeat_that_cannot_start_is_not_fatal(phone: FakePhone) -> None:
    original = phone._answer

    def no_heartbeat(message):
        if message.get("Service") == HEARTBEAT:
            return {"Request": "StartService", "Error": "InvalidService"}, False
        return original(message)

    phone._answer = no_heartbeat
    with session(phone) as s:
        s.start_heartbeat()
        assert s.domain_values(BATTERY)["ExternalConnected"] is True


def test_key_material_stays_in_memory(phone: FakePhone, monkeypatch) -> None:
    def no_files(*args, **kwargs):
        raise AssertionError("the key must not be written to a file")

    monkeypatch.setattr(lockdown.tempfile, "mkdtemp", no_files)
    with session(phone) as s:
        assert s.unique_id() == PHONE_UDID


def test_without_memfd_a_private_temporary_file_is_removed(
        phone: FakePhone, monkeypatch, tmp_path) -> None:
    monkeypatch.delattr(lockdown.os, "memfd_create")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    made: list[str] = []
    real = lockdown.tempfile.mkdtemp

    def mkdtemp(*args, **kwargs):
        made.append(real(*args, **kwargs))
        return made[-1]

    monkeypatch.setattr(lockdown.tempfile, "mkdtemp", mkdtemp)
    with session(phone) as s:
        assert s.unique_id() == PHONE_UDID
    assert made and all(path.startswith(str(tmp_path)) for path in made)
    assert list(tmp_path.iterdir()) == []


def test_names() -> None:
    assert lockdown.HEARTBEAT_SERVICE == HEARTBEAT
    assert lockdown.LOCKDOWN_PORT == 62078
    assert not hasattr(lockdown, "COMPANION_SERVICE")


def test_a_closed_socket_is_closed(phone: FakePhone) -> None:
    s = session(phone)
    s.open()
    s.close()
    s.close()   # twice is harmless
    with pytest.raises(LockdownFailure):
        s.unique_id()


def test_socketpair_is_a_plain_stream() -> None:
    # The client only needs sendall/recv/settimeout/close from a transport.
    a, b = socket.socketpair()
    send_message(a, {"x": 1})
    assert receive_message(b) == {"x": 1}
    a.close()
    b.close()

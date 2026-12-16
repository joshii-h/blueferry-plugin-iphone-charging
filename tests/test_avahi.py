"""Finding the linked iPhone in the Wi-Fi: Avahi over a fake system bus."""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging

import pytest
from fakes import BROWSER_PATH, HOST_ID, PHONE_ADDRESS, PHONE_WIFI_MAC, FakeSystemBus, fake_link

from blueferry_iphone_charging.avahi import AdvertMatcher, PhoneBrowser, auth_tag, hkdf
from blueferry_iphone_charging.iphone import Endpoint

OUR_NAME = f"{PHONE_WIFI_MAC}@fe80::1c2b:3a4d:5e6f:7081"
STRANGER = "a2:00:00:00:00:99@fe80::99"
IDENTIFIER = "C0FFEE00-1111-2222-3333-444455556666"


def test_hkdf_rfc5869_case_1() -> None:
    okm = hkdf(bytes([0x0B] * 22), salt=bytes(range(13)), info=bytes(range(0xF0, 0xFA)),
               length=42, digest="sha256")
    assert okm.hex() == ("3cb25f25faacd57a90434f64d0362f2a2d2d0a90cf1a5a4c5db02d56ecc4c5bf"
                         "34007208d5b887185865")


def test_auth_tag_is_hmac_of_the_identifier_under_a_key_from_the_host_id() -> None:
    key = hkdf(HOST_ID.encode(), salt=b"", info=b"", length=32, digest="sha512")
    expected = hmac.new(key, IDENTIFIER.encode(), hashlib.sha256).digest()[:8]
    assert auth_tag(HOST_ID, IDENTIFIER) == expected and len(expected) == 8


def tags_for(host_id: str, *others: str) -> list[str]:
    entries = [f"identifier={IDENTIFIER}"]
    for index, host in enumerate((host_id, *others)):
        key = "authTag" if index == 0 else f"authTag#{index}"
        entries.append(f"{key}={base64.b64encode(auth_tag(host, IDENTIFIER)).decode()}")
    return entries


@pytest.mark.parametrize(("name", "txt", "expected"), [
    (STRANGER, tags_for(HOST_ID), True),                            # our host among the tags
    (STRANGER, tags_for("OTHER-HOST", HOST_ID), True),
    (OUR_NAME, tags_for("OTHER-HOST"), False),                      # tags win over the name
    (OUR_NAME, [], True),                                           # old iOS: the Wi-Fi MAC
    (OUR_NAME.upper(), [], True),
    (STRANGER, [], False),
    (STRANGER, ["identifier=x", "authTag=!!notbase64"], False),
    ("no-at-sign", [], False),
])
def test_matcher(name: str, txt: list[str], expected: bool) -> None:
    matcher = AdvertMatcher.for_record(fake_link().record)
    assert matcher.matches(name, txt) is expected


def browser(bus: FakeSystemBus, changes: list | None = None) -> PhoneBrowser:
    sink = changes if changes is not None else []
    found = PhoneBrowser(bus, AdvertMatcher.for_record(fake_link().record),
                         lambda: sink.append(1))
    found.start()
    return found


def test_finds_our_phone_and_skips_others() -> None:
    bus = FakeSystemBus()
    bus.adverts[OUR_NAME] = (3, PHONE_ADDRESS, tags_for(HOST_ID))
    bus.adverts[STRANGER] = (3, "192.168.1.99", tags_for("OTHER-HOST"))
    found = browser(bus)
    bus.avahi_item(OUR_NAME)
    bus.avahi_item(STRANGER)
    assert found.state == "running"
    assert found.endpoints() == (Endpoint(PHONE_ADDRESS, 0),)
    assert ("org.freedesktop.Avahi.Server", "ServiceBrowserNew") in bus.methods()
    assert bus.call_args[0][2] == "_apple-mobdev2._tcp"


def test_link_local_addresses_keep_their_interface_and_come_last() -> None:
    bus = FakeSystemBus()
    bus.adverts[OUR_NAME] = (3, "fe80::1c2b:3a4d:5e6f:7081", tags_for(HOST_ID))
    bus.adverts[OUR_NAME + "-v4"] = (3, PHONE_ADDRESS, tags_for(HOST_ID))
    found = browser(bus)
    bus.avahi_item(OUR_NAME)
    bus.avahi_item(OUR_NAME + "-v4")
    assert found.endpoints() == (Endpoint(PHONE_ADDRESS, 0),
                                 Endpoint("fe80::1c2b:3a4d:5e6f:7081", 3))


def test_items_before_the_browser_path_is_known_are_not_lost() -> None:
    bus = FakeSystemBus()
    bus.adverts[OUR_NAME] = (3, PHONE_ADDRESS, tags_for(HOST_ID))
    bus.early_items.append(OUR_NAME)
    found = browser(bus)
    assert found.endpoints() == (Endpoint(PHONE_ADDRESS, 0),)


def test_items_of_other_browsers_are_ignored() -> None:
    bus = FakeSystemBus()
    bus.adverts[OUR_NAME] = (3, PHONE_ADDRESS, tags_for(HOST_ID))
    found = browser(bus)
    bus.avahi_item(OUR_NAME, path="/Client9/ServiceBrowser4")
    assert found.endpoints() == ()


def test_removal_and_failed_resolve() -> None:
    bus = FakeSystemBus()
    bus.adverts[OUR_NAME] = (3, PHONE_ADDRESS, tags_for(HOST_ID))
    found = browser(bus)
    bus.avahi_item(OUR_NAME)
    bus.avahi_item(OUR_NAME, removed=True)
    assert found.endpoints() == ()
    bus.avahi_item("ghost@fe80::5")             # resolving it fails
    assert found.endpoints() == ()


def test_without_avahi_it_degrades_to_usb_only() -> None:
    bus = FakeSystemBus(avahi=False)
    found = browser(bus)
    assert found.state == "unavailable" and found.endpoints() == ()


def test_avahi_restart_and_stop() -> None:
    bus = FakeSystemBus()
    bus.adverts[OUR_NAME] = (3, PHONE_ADDRESS, tags_for(HOST_ID))
    found = browser(bus)
    bus.avahi_item(OUR_NAME)
    bus.owner_changed("org.freedesktop.Avahi", "")
    assert found.endpoints() == () and found.state == "unavailable"
    bus.owner_changed("org.freedesktop.Avahi", ":1.9")
    assert found.state == "running"
    bus.avahi_item(OUR_NAME)
    assert found.endpoints() == (Endpoint(PHONE_ADDRESS, 0),)
    found.stop()
    assert bus.receivers == [] and found.endpoints() == ()
    assert ("org.freedesktop.Avahi.ServiceBrowser", "Free") in bus.methods()
    assert bus.paths_called("org.freedesktop.Avahi.ServiceBrowser") == [BROWSER_PATH]


def test_resolves_are_bounded() -> None:
    bus = FakeSystemBus()
    bus.hold = True
    found = browser(bus)
    bus.hold = False
    bus.deliver()               # ServiceBrowserNew
    bus.hold = True
    for index in range(50):
        bus.avahi_item(f"a2:00:00:00:00:{index:02x}@fe80::{index}")
    resolves = [c for c in bus.calls if c[3] == "ResolveService"]
    assert len(resolves) <= 8
    assert found.state == "running"


def test_logs_carry_no_addresses(caplog) -> None:
    caplog.set_level(logging.DEBUG)
    bus = FakeSystemBus()
    bus.adverts[OUR_NAME] = (3, PHONE_ADDRESS, tags_for(HOST_ID))
    bus.adverts[STRANGER] = (3, "192.168.1.99", [])
    found = browser(bus)
    bus.avahi_item(OUR_NAME)
    bus.avahi_item(STRANGER)
    found.stop()
    for secret in (PHONE_ADDRESS, "192.168.1.99", PHONE_WIFI_MAC, "fe80", IDENTIFIER):
        assert secret not in caplog.text

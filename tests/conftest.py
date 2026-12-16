"""Keep tests away from the user's configuration, cache, buses and phones."""
from __future__ import annotations

import os

from blueferry_plugin_kit.testing import isolate_environment

# No test may reach a real bus: Avahi is faked.
isolate_environment("blueferry-iphone-charging-tests-", bus_name="blueferry-iphone-charging-tests")
os.environ["DBUS_SYSTEM_BUS_ADDRESS"] = (
    "unix:path=/nonexistent/blueferry-iphone-charging-tests-system")


def _never_reach_a_phone() -> None:
    """No test may reach usbmuxd or a phone in the network: the iPhone is
    faked (tests/phone.py) and handed to the code as a ``connect``/``dial``."""
    from blueferry_iphone_charging import iphone, usbmux

    usbmux.SOCKET_PATH = "/nonexistent/blueferry-iphone-charging-tests-usbmuxd"

    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to reach a phone over the network")

    refuse.loopback_only = iphone.tcp_dial   # for the loopback test of the dial itself
    iphone.tcp_dial = refuse


_never_reach_a_phone()

# The card assertions are in English; some tests switch to German.
for _variable in ("LC_ALL", "LC_MESSAGES", "LANGUAGE"):
    os.environ.pop(_variable, None)
os.environ["LANG"] = "C.UTF-8"

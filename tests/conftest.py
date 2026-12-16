"""Keep tests away from the user's configuration, cache, buses and phones."""
from __future__ import annotations

import os

from blueferry_plugin_kit.testing import isolate_environment

# No test may reach a real bus: Avahi is faked.
isolate_environment("blueferry-iphone-charging-tests-", bus_name="blueferry-iphone-charging-tests")
os.environ["DBUS_SYSTEM_BUS_ADDRESS"] = (
    "unix:path=/nonexistent/blueferry-iphone-charging-tests-system")

# The card assertions are in English; some tests switch to German.
for _variable in ("LC_ALL", "LC_MESSAGES", "LANGUAGE"):
    os.environ.pop(_variable, None)
os.environ["LANG"] = "C.UTF-8"

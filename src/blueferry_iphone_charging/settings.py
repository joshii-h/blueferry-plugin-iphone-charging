"""BlueFerry's kill switch for this plugin. The plugin's own settings (how
often a linked iPhone is asked, whether the card shows the level) and the
iPhone link live in :mod:`blueferry_iphone_charging.store`.
"""
from __future__ import annotations

import json
import os

from blueferry_iphone_charging import PLUGIN_ID


def blueferry_disabled(plugin_id: str = PLUGIN_ID) -> bool:
    """Whether the user disabled this plugin in BlueFerry (``plugins.json``).

    A disabled plugin never asks the iPhone, even when something else
    starts it over D-Bus.
    """
    home = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    try:
        with open(os.path.join(home, "blueferry", "plugins.json"), encoding="utf-8") as stream:
            value = json.loads(stream.read(1024 * 1024))
    except (OSError, ValueError):
        return False
    disabled = value.get("disabled") if isinstance(value, dict) else None
    return isinstance(disabled, list) and plugin_id in disabled

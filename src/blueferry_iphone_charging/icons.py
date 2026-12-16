"""The plugin's own symbolic icons: an iPhone, with a bolt while it charges
and with a plug while it is on power without charging (or full).

A card item names its icon by theme name, and icon themes differ in which
charging icons they have. So the plugin puts its icons into the user's
``hicolor`` theme (``$XDG_DATA_HOME/icons/hicolor/scalable/status``), where
GTK and Qt find them under any theme and recolour them like every other
``-symbolic`` icon. Files are only written when missing or different.
"""
from __future__ import annotations

import logging
import os
from importlib import resources
from pathlib import Path

from blueferry_iphone_charging.charging import CHARGING, FULL, PLUGGED

log = logging.getLogger(__name__)

PHONE = "blueferry-iphone-symbolic"
#: The iPhone with a bolt, while it charges.
CHARGING_ICON = "blueferry-iphone-charging-symbolic"
#: The iPhone with a plug: on power and not charging, or full.
PLUGGED_ICON = "blueferry-iphone-plugged-symbolic"


def for_state(state: str) -> str:
    if state == CHARGING:
        return CHARGING_ICON
    if state in (FULL, PLUGGED):
        return PLUGGED_ICON
    return PHONE


def names() -> list[str]:
    return [PHONE, CHARGING_ICON, PLUGGED_ICON]


def _data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")


def install(data_home: Path | None = None) -> list[Path]:
    """Copy the icons into the user's hicolor theme; returns what was written.

    Never raises: without the icons the clients show their placeholder.
    """
    base = (data_home or _data_home()) / "icons" / "hicolor"
    target = base / "scalable" / "status"
    written: list[Path] = []
    try:
        source = resources.files("blueferry_iphone_charging") / "icons"
        target.mkdir(parents=True, exist_ok=True)
        for name in names():
            data = (source / f"{name}.svg").read_bytes()
            path = target / f"{name}.svg"
            if path.is_file() and path.read_bytes() == data:
                continue
            temporary = path.with_name(path.name + ".tmp")
            temporary.write_bytes(data)
            os.replace(temporary, path)
            written.append(path)
        if written:
            # Icon themes notice new files by the theme directory's mtime.
            os.utime(base)
    except OSError as error:
        log.info("could not install the icons: %s", type(error).__name__)
    return written

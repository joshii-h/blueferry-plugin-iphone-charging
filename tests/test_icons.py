"""The iPhone icons the plugin puts into the user's hicolor theme."""
from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from importlib import resources
from pathlib import Path

from blueferry.plugin_api.surfaces import icon_name

from blueferry_iphone_charging import icons


def test_every_icon_has_a_valid_name() -> None:
    assert icons.names() == ["blueferry-iphone-symbolic", "blueferry-iphone-charging-symbolic",
                             "blueferry-iphone-plugged-symbolic"]
    # BlueFerry drops icon names it does not accept.
    assert all(icon_name(name) == name for name in icons.names())


def test_icon_per_state() -> None:
    assert icons.for_state("charging") == icons.CHARGING_ICON
    assert icons.for_state("full") == icons.PLUGGED_ICON
    assert icons.for_state("plugged") == icons.PLUGGED_ICON
    for state in ("unplugged", "waiting", "unreachable", ""):
        assert icons.for_state(state) == icons.PHONE


def test_install_writes_parseable_icons_once(tmp_path: Path) -> None:
    written = icons.install(tmp_path)
    target = tmp_path / "icons" / "hicolor" / "scalable" / "status"
    assert sorted(path.name for path in written) == sorted(f"{n}.svg" for n in icons.names())
    for path in written:
        assert path.parent == target
        root = ET.parse(path).getroot()
        assert root.tag.endswith("svg") and root.get("viewBox") == "0 0 16 16"
    assert not list(target.glob("*.tmp"))
    # Unchanged files are left alone.
    assert icons.install(tmp_path) == []


def test_install_replaces_a_different_file(tmp_path: Path) -> None:
    icons.install(tmp_path)
    path = tmp_path / "icons" / "hicolor" / "scalable" / "status" / f"{icons.PHONE}.svg"
    path.write_text("old", encoding="utf-8")
    assert icons.install(tmp_path) == [path]
    assert path.read_text(encoding="utf-8").startswith("<?xml")


def test_install_never_raises(tmp_path: Path) -> None:
    blocked = tmp_path / "file"
    blocked.write_text("", encoding="utf-8")
    assert icons.install(blocked) == []
    assert not os.path.isdir(blocked)


def test_the_charging_icon_is_the_phone_with_a_bolt() -> None:
    def paths(name: str) -> list[str]:
        root = ET.fromstring((resources.files("blueferry_iphone_charging") / "icons"
                              / f"{name}.svg").read_bytes())
        return [p.get("d") for p in root]

    plain = paths(icons.PHONE)
    assert len(plain) == 1
    for name in (icons.CHARGING_ICON, icons.PLUGGED_ICON):
        drawn = paths(name)
        # The same phone outline, then the bolt or the plug.
        assert drawn[0] == plain[0] and len(drawn) == 2

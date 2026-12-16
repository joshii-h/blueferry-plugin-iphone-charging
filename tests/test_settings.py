"""BlueFerry's kill switch for this plugin (``plugins.json``)."""
from __future__ import annotations

import json
from pathlib import Path

from blueferry_iphone_charging import PLUGIN_ID
from blueferry_iphone_charging.settings import blueferry_disabled


def write(home: Path, value: object) -> None:
    (home / "blueferry").mkdir(parents=True, exist_ok=True)
    (home / "blueferry" / "plugins.json").write_text(json.dumps(value))


def test_disabled_follows_plugins_json(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert blueferry_disabled() is False
    write(tmp_path, {"disabled": [PLUGIN_ID]})
    assert blueferry_disabled() is True
    write(tmp_path, {"disabled": ["io.weirdware.blueferry.watch"]})
    assert blueferry_disabled() is False


def test_unreadable_plugins_json_means_enabled(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    (tmp_path / "blueferry").mkdir()
    (tmp_path / "blueferry" / "plugins.json").write_text("{not json")
    assert blueferry_disabled() is False
    write(tmp_path, {"disabled": PLUGIN_ID})
    assert blueferry_disabled() is False

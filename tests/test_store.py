"""The iPhone link and the setting on disk: owner-only, atomic, no symlinks."""
from __future__ import annotations

import os
import plistlib
import stat
from pathlib import Path

import pytest
from fakes import fake_link, fake_record_plist

from blueferry_iphone_charging import store
from blueferry_iphone_charging.store import (
    DEFAULT_CHECK_MINUTES,
    Link,
    LinkStore,
    PairRecord,
    Settings,
    SettingsStore,
    StoreError,
)


def mode(path: Path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


def test_link_round_trip_is_owner_only(tmp_path: Path) -> None:
    links = LinkStore(tmp_path / "data" / "plugin")
    assert links.load() is None
    link = fake_link(wifi_switched_on=True)
    links.save(link)
    assert mode(links.directory) == 0o700
    assert mode(links.path) == 0o600
    loaded = links.load()
    assert loaded is not None
    assert loaded.udid == link.udid and loaded.wifi_switched_on
    assert loaded.record.to_plist() == link.record.to_plist()
    # No temporary files are left behind.
    assert sorted(p.name for p in links.directory.iterdir()) == ["iphone-link.plist"]


def test_only_what_a_session_needs_is_stored(tmp_path: Path) -> None:
    raw = fake_record_plist()
    raw["RootPrivateKey"] = b"-----BEGIN RSA PRIVATE KEY-----\nroot\n"
    raw["EscrowBag"] = b"escrow"
    links = LinkStore(tmp_path)
    links.save(Link("00008130-0000000000000001", PairRecord.from_plist(raw)))
    text = links.path.read_bytes()
    assert b"RootPrivateKey" not in text and b"EscrowBag" not in text and b"escrow" not in text
    assert b"HostPrivateKey" in text


def test_reprs_carry_no_secrets() -> None:
    link = fake_link()
    assert "BEGIN" not in repr(link) and link.udid not in repr(link)
    assert repr(link.record) == "PairRecord(…)"


def test_directory_is_tightened(tmp_path: Path) -> None:
    directory = tmp_path / "plugin"
    directory.mkdir(mode=0o755)
    LinkStore(directory).save(fake_link())
    assert mode(directory) == 0o700


def test_symlinked_directory_is_refused(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    (tmp_path / "link").symlink_to(real)
    links = LinkStore(tmp_path / "link")
    with pytest.raises(StoreError):
        links.save(fake_link())
    assert list(real.iterdir()) == []
    with pytest.raises(StoreError):
        links.load()


def test_symlinked_file_is_refused(tmp_path: Path) -> None:
    links = LinkStore(tmp_path / "plugin")
    links.save(fake_link())
    target = tmp_path / "elsewhere"
    target.write_bytes(links.path.read_bytes())
    target.chmod(0o600)
    links.path.unlink()
    links.path.symlink_to(target)
    with pytest.raises(StoreError):
        links.load()
    # Saving refuses too, and never writes through the link.
    before = target.read_bytes()
    with pytest.raises(StoreError):
        links.save(fake_link(wifi_switched_on=True))
    assert target.read_bytes() == before
    assert links.path.is_symlink()
    assert sorted(p.name for p in links.directory.iterdir()) == ["iphone-link.plist"]


def test_readable_by_others_is_refused(tmp_path: Path) -> None:
    links = LinkStore(tmp_path / "plugin")
    links.save(fake_link())
    links.path.chmod(0o644)
    with pytest.raises(StoreError, match="other users"):
        links.load()


def test_oversized_and_damaged_files_are_refused(tmp_path: Path) -> None:
    links = LinkStore(tmp_path / "plugin")
    store.write_private(links.path, b"x" * (store.MAX_FILE_BYTES + 1))
    with pytest.raises(StoreError, match="too large"):
        links.load()
    store.write_private(links.path, b"<plist garbage")
    with pytest.raises(StoreError, match="damaged"):
        links.load()
    store.write_private(links.path, plistlib.dumps({"Version": 99}))
    with pytest.raises(StoreError, match="format"):
        links.load()


def test_atomic_write_keeps_the_old_file_on_failure(tmp_path: Path, monkeypatch) -> None:
    links = LinkStore(tmp_path / "plugin")
    links.save(fake_link())
    before = links.path.read_bytes()

    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(store.os, "replace", broken)
    with pytest.raises(OSError):
        links.save(fake_link(wifi_switched_on=True))
    assert links.path.read_bytes() == before
    assert sorted(p.name for p in links.directory.iterdir()) == ["iphone-link.plist"]


def test_forget_removes_file_and_empty_directory(tmp_path: Path) -> None:
    links = LinkStore(tmp_path / "plugin")
    assert links.forget() is False
    links.save(fake_link())
    assert links.forget() is True
    assert not links.directory.exists()
    assert links.load() is None


def test_record_validation() -> None:
    raw = fake_record_plist()
    del raw["HostPrivateKey"]
    with pytest.raises(StoreError, match="HostPrivateKey"):
        PairRecord.from_plist(raw)
    raw = fake_record_plist()
    raw["DeviceCertificate"] = b"not a certificate"
    with pytest.raises(StoreError, match="DeviceCertificate"):
        PairRecord.from_plist(raw)
    with pytest.raises(StoreError):
        PairRecord.from_plist(["not", "a", "dict"])
    with pytest.raises(StoreError):
        LinkStore(Path("/nonexistent")).save(Link("../../etc", fake_link().record))


def test_settings(tmp_path: Path) -> None:
    settings = SettingsStore(tmp_path / "config")
    assert settings.load() == Settings(DEFAULT_CHECK_MINUTES, True, True)
    settings.save(Settings(12, False))
    assert settings.load() == Settings(12, False, True)
    settings.save(Settings(12, True, False))
    assert settings.load() == Settings(12, True, False)
    assert mode(settings.path) == 0o600
    for bad in (1, 31, True, "5"):
        with pytest.raises(StoreError):
            settings.save(Settings(bad, True))  # type: ignore[arg-type]
    for bad in (1, "yes", None):
        with pytest.raises(StoreError):
            settings.save(Settings(5, bad))  # type: ignore[arg-type]
        with pytest.raises(StoreError):
            settings.save(Settings(5, True, bad))  # type: ignore[arg-type]
    store.write_private(settings.path, b'{"check_minutes": 0}')
    with pytest.raises(StoreError):
        settings.load()
    store.write_private(settings.path, b'{"check_minutes": 5, "show_level": 1}')
    with pytest.raises(StoreError):
        settings.load()
    store.write_private(settings.path, b'{"check_minutes": 5, "report_battery": "on"}')
    with pytest.raises(StoreError):
        settings.load()


def test_a_config_of_0_1_0_shows_the_level(tmp_path: Path) -> None:
    settings = SettingsStore(tmp_path / "config")
    store.write_private(settings.path, b'{"check_minutes": 12}')
    assert settings.load() == Settings(12, True, True)


def test_a_config_of_0_2_0_reports_the_battery(tmp_path: Path) -> None:
    settings = SettingsStore(tmp_path / "config")
    store.write_private(settings.path, b'{"check_minutes": 12, "show_level": false}')
    assert settings.load() == Settings(12, False, True)


def test_default_directories_follow_xdg(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "d"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "c"))
    assert LinkStore().path == (tmp_path / "d" / "blueferry" / "plugins"
                                / "io.weirdware.blueferry.iphonecharging" / "iphone-link.plist")
    assert SettingsStore().path.parent == (tmp_path / "c" / "blueferry" / "plugins"
                                           / "io.weirdware.blueferry.iphonecharging")

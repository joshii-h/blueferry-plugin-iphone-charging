"""What the plugin keeps on disk: its settings and the iPhone link.

Both are owner-only files written atomically into owner-only directories:

- ``$XDG_CONFIG_HOME/blueferry/plugins/io.weirdware.blueferry.iphonecharging/config.json``:
  how often the linked iPhone is asked (``check_minutes``), whether the
  card shows the level (``show_level``) and whether BlueFerry gets the
  battery (``report_battery``). Not secret.
- ``$XDG_DATA_HOME/blueferry/plugins/io.weirdware.blueferry.iphonecharging/iphone-link.plist``:
  written by ``blueferry-iphone-charging link``. It holds the part of this computer's
  pair record with the iPhone that a session needs (host certificate and
  **private key**, HostID, SystemBUID, the iPhone's device certificate and
  Wi-Fi address) plus the iPhone's UDID. That is a credential: whoever has
  it can open a lockdown session with the iPhone as this computer. The
  record's root private key and escrow bag are never stored.

Every file operation goes through a directory descriptor opened with
``O_NOFOLLOW``: a symlinked directory or file is refused, never followed.
Writes go to a fresh ``O_EXCL`` temporary file (0600) in the same directory,
are synced, then renamed over the target. Reading refuses files that are
not regular, not the user's, readable by others or larger than the limit.
"""
from __future__ import annotations

import json
import os
import plistlib
import secrets
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from blueferry_iphone_charging import PLUGIN_ID

MAX_FILE_BYTES = 64 * 1024
LINK_FILE = "iphone-link.plist"
CONFIG_FILE = "config.json"
LINK_VERSION = 1

#: How often the linked iPhone is asked, in minutes (manifest ``check_minutes``).
DEFAULT_CHECK_MINUTES = 5
CHECK_MINUTES_MIN, CHECK_MINUTES_MAX = 2, 30

#: The pair record fields a session needs; everything else is dropped.
_RECORD_TEXT = ("HostID", "SystemBUID")
_RECORD_PEM = ("HostCertificate", "HostPrivateKey", "DeviceCertificate")


class StoreError(Exception):
    """A stored file or its directory is unusable. The message names no content."""


def _home(variable: str, *fallback: str) -> Path:
    return Path(os.environ.get(variable) or Path.home().joinpath(*fallback))


def config_dir() -> Path:
    return _home("XDG_CONFIG_HOME", ".config") / "blueferry" / "plugins" / PLUGIN_ID


def data_dir() -> Path:
    return _home("XDG_DATA_HOME", ".local", "share") / "blueferry" / "plugins" / PLUGIN_ID


# ---- owner-only files ---------------------------------------------------------------

_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def _open_dir(directory: Path, *, create: bool) -> int:
    """A descriptor of ``directory``: the user's own, 0700, not a symlink."""
    if create:
        directory.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.mkdir(directory, 0o700)
        except FileExistsError:
            pass
    try:
        descriptor = os.open(directory, _DIR_FLAGS)
    except FileNotFoundError:
        raise
    except OSError as error:
        raise StoreError(f"{directory.name} is not a plain directory") from error
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            raise StoreError(f"{directory.name} has the wrong owner or type")
        if stat.S_IMODE(info.st_mode) != 0o700:
            os.fchmod(descriptor, 0o700)
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def write_private(path: Path, data: bytes) -> None:
    """Replace ``path`` atomically with an owner-only (0600) file holding ``data``."""
    directory = _open_dir(path.parent, create=True)
    temporary = f".{path.name}.{secrets.token_hex(6)}.tmp"
    try:
        descriptor = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600, dir_fd=directory,
        )
        try:
            os.fchmod(descriptor, 0o600)
            view = memoryview(data)
            while view:
                view = view[os.write(descriptor, view):]
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        try:
            info = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            info = None
        if info is not None and not stat.S_ISREG(info.st_mode):
            raise StoreError(f"{path.name} is not a regular file")
        os.replace(temporary, path.name, src_dir_fd=directory, dst_dir_fd=directory)
        temporary = ""
        os.fsync(directory)
    finally:
        if temporary:
            try:
                os.unlink(temporary, dir_fd=directory)
            except FileNotFoundError:
                pass
        os.close(directory)


def read_private(path: Path, limit: int = MAX_FILE_BYTES) -> bytes:
    """The bytes of an owner-only file; ``FileNotFoundError`` when it (or its
    directory) is missing, :class:`StoreError` for anything unsafe."""
    directory = _open_dir(path.parent, create=False)
    try:
        try:
            descriptor = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC,
                                 dir_fd=directory)
        except FileNotFoundError:
            raise
        except OSError as error:
            raise StoreError(f"{path.name} is not a plain file") from error
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                raise StoreError(f"{path.name} has the wrong owner or type")
            if stat.S_IMODE(info.st_mode) & 0o077:
                raise StoreError(f"{path.name} is readable by other users")
            data = stream.read(limit + 1)
    finally:
        os.close(directory)
    if len(data) > limit:
        raise StoreError(f"{path.name} is too large")
    return data


def delete_private(path: Path) -> bool:
    """Remove ``path`` (never through a symlinked directory); whether it existed."""
    try:
        directory = _open_dir(path.parent, create=False)
    except FileNotFoundError:
        return False
    try:
        try:
            info = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            return False
        if stat.S_ISDIR(info.st_mode):
            raise StoreError(f"{path.name} is a directory")
        os.unlink(path.name, dir_fd=directory)
        os.fsync(directory)
        return True
    finally:
        os.close(directory)


def file_stamp(path: Path) -> tuple[int, int, int] | None:
    """(inode, size, mtime) of ``path`` without following a symlink, or None."""
    try:
        info = os.lstat(path)
    except OSError:
        return None
    return (info.st_ino, info.st_size, info.st_mtime_ns)


# ---- the iPhone link ------------------------------------------------------------------


@dataclass(frozen=True, slots=True, repr=False)
class PairRecord:
    """The fields of a lockdown pair record a session needs. ``repr`` shows
    nothing, so the record never lands in a traceback or log by accident."""

    host_id: str
    system_buid: str
    host_certificate: bytes
    host_private_key: bytes
    device_certificate: bytes
    wifi_mac: str = ""

    def __repr__(self) -> str:
        return "PairRecord(…)"

    @classmethod
    def from_plist(cls, raw: Any) -> PairRecord:
        """From a usbmuxd/lockdown pair record (dict). Raises StoreError."""
        if not isinstance(raw, dict):
            raise StoreError("the pair record is not a dictionary")
        values: dict[str, Any] = {}
        for key in _RECORD_TEXT:
            value = raw.get(key)
            if not isinstance(value, str) or not 0 < len(value) <= 128:
                raise StoreError(f"the pair record has no usable {key}")
            values[key] = value
        for key in _RECORD_PEM:
            value = raw.get(key)
            if isinstance(value, str):
                value = value.encode("ascii", "replace")
            if not isinstance(value, bytes) or b"-----BEGIN " not in value[:64] \
                    or len(value) > 16 * 1024:
                raise StoreError(f"the pair record has no usable {key}")
            values[key] = value
        mac = raw.get("WiFiMACAddress", "")
        return cls(
            host_id=values["HostID"], system_buid=values["SystemBUID"],
            host_certificate=values["HostCertificate"],
            host_private_key=values["HostPrivateKey"],
            device_certificate=values["DeviceCertificate"],
            wifi_mac=mac if isinstance(mac, str) and len(mac) <= 64 else "",
        )

    def to_plist(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "HostID": self.host_id, "SystemBUID": self.system_buid,
            "HostCertificate": self.host_certificate,
            "HostPrivateKey": self.host_private_key,
            "DeviceCertificate": self.device_certificate,
        }
        if self.wifi_mac:
            data["WiFiMACAddress"] = self.wifi_mac
        return data


@dataclass(frozen=True, slots=True, repr=False)
class Link:
    """The iPhone whose charging state this computer reads."""

    udid: str
    record: PairRecord
    #: ``link`` switched on Wi-Fi connections on the iPhone (``unlink``
    #: switches them off again).
    wifi_switched_on: bool = False

    def __repr__(self) -> str:
        return f"Link(wifi_switched_on={self.wifi_switched_on})"


def valid_udid(value: Any) -> bool:
    return (isinstance(value, str) and 8 <= len(value) <= 64
            and all(ch.isalnum() or ch == "-" for ch in value))


class LinkStore:
    def __init__(self, directory: Path | None = None) -> None:
        self.directory = directory or data_dir()

    @property
    def path(self) -> Path:
        return self.directory / LINK_FILE

    def stamp(self) -> tuple[int, int, int] | None:
        return file_stamp(self.path)

    def load(self) -> Link | None:
        """The stored link; None when there is none. Raises StoreError."""
        try:
            data = read_private(self.path)
        except FileNotFoundError:
            return None
        try:
            raw = plistlib.loads(data)
        except Exception:
            raise StoreError(f"{LINK_FILE} is damaged") from None
        if not isinstance(raw, dict) or raw.get("Version") != LINK_VERSION:
            raise StoreError(f"{LINK_FILE} has an unknown format")
        udid = raw.get("UDID")
        if not valid_udid(udid):
            raise StoreError(f"{LINK_FILE} has no usable iPhone id")
        return Link(udid=udid, record=PairRecord.from_plist(raw.get("PairRecord")),
                    wifi_switched_on=raw.get("WifiSwitchedOn") is True)

    def save(self, link: Link) -> None:
        if not valid_udid(link.udid):
            raise StoreError("unusable iPhone id")
        write_private(self.path, plistlib.dumps({
            "Version": LINK_VERSION, "UDID": link.udid,
            "PairRecord": link.record.to_plist(),
            "WifiSwitchedOn": link.wifi_switched_on,
        }, fmt=plistlib.FMT_XML))

    def forget(self) -> bool:
        """Delete the link; whether there was one. The directory goes too when empty."""
        existed = delete_private(self.path)
        try:
            self.directory.rmdir()
        except OSError:
            pass
        return existed


# ---- the settings ------------------------------------------------------------------------


def valid_minutes(value: Any) -> bool:
    return (isinstance(value, int) and not isinstance(value, bool)
            and CHECK_MINUTES_MIN <= value <= CHECK_MINUTES_MAX)


@dataclass(frozen=True, slots=True)
class Settings:
    """The manifest's ``[Config]`` values."""

    check_minutes: int = DEFAULT_CHECK_MINUTES
    #: Whether the card shows the battery level with the state.
    show_level: bool = True
    #: Whether BlueFerry gets the battery through ``GetPhoneBattery``
    #: (proposed capability ``battery``).
    report_battery: bool = True


class SettingsStore:
    def __init__(self, directory: Path | None = None) -> None:
        self.directory = directory or config_dir()

    @property
    def path(self) -> Path:
        return self.directory / CONFIG_FILE

    def load(self) -> Settings:
        """The stored settings; defaults for what is not stored (a 0.1.0 file
        has no ``show_level``, a 0.2.0 file no ``report_battery``). Raises
        StoreError."""
        try:
            raw = json.loads(read_private(self.path).decode("utf-8"))
        except FileNotFoundError:
            return Settings()
        except ValueError:
            raise StoreError(f"{CONFIG_FILE} is not valid JSON") from None
        if not isinstance(raw, dict):
            raise StoreError(f"{CONFIG_FILE} is not an object")
        minutes = raw.get("check_minutes", DEFAULT_CHECK_MINUTES)
        if not valid_minutes(minutes):
            raise StoreError(f"{CONFIG_FILE} has an unusable check_minutes")
        show_level = raw.get("show_level", True)
        if not isinstance(show_level, bool):
            raise StoreError(f"{CONFIG_FILE} has an unusable show_level")
        report_battery = raw.get("report_battery", True)
        if not isinstance(report_battery, bool):
            raise StoreError(f"{CONFIG_FILE} has an unusable report_battery")
        return Settings(minutes, show_level, report_battery)

    def save(self, settings: Settings) -> None:
        if not valid_minutes(settings.check_minutes):
            raise StoreError("check_minutes out of range")
        if not isinstance(settings.show_level, bool):
            raise StoreError("show_level is not on or off")
        if not isinstance(settings.report_battery, bool):
            raise StoreError("report_battery is not on or off")
        data = {"check_minutes": settings.check_minutes, "show_level": settings.show_level,
                "report_battery": settings.report_battery}
        write_private(self.path, (json.dumps(data, indent=2) + "\n").encode("utf-8"))

"""``blueferry-iphone-charging serve|setup|status|link|unlink|probe``.

``link`` stores this computer's pairing with the iPhone on the cable, so
that the plugin can read whether it charges; it asks before switching on
the iPhone's Wi-Fi connections. ``unlink`` undoes that. ``probe`` makes one
read of the linked iPhone and prints only non-identifying results (the
flags, the state and the battery level).
``status`` prints whether an iPhone is linked and, when the plugin is
running, the line its card shows. Nothing here prints an id, an address or
a name.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import shlex
import shutil
import sys
from collections.abc import Callable
from pathlib import Path

from blueferry.plugin_api.manifest import ManifestError, default_directories, parse_manifest
from blueferry.plugin_api.service import run

from blueferry_iphone_charging import PLUGIN_ID, manifest_text

ENTRY_POINT = "blueferry-iphone-charging"
PROBE_SECONDS = 8
MAX_PROBE_SECONDS = 30
STATUS_TIMEOUT = 3.0


def _data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")


def _command() -> list[str]:
    """How the bus and BlueFerry should start this plugin."""
    beside = Path(sys.executable).parent / ENTRY_POINT
    if beside.is_file() and os.access(beside, os.X_OK):
        return [str(beside)]
    installed = shutil.which(ENTRY_POINT)
    if installed:
        return [installed]
    import blueferry.plugin_api as api

    roots = [
        str(Path(__file__).resolve().parents[1]),
        str(Path(api.__file__).resolve().parents[2]),
    ]
    return [
        "/usr/bin/env", "PYTHONPATH=" + ":".join(dict.fromkeys(roots)),
        sys.executable, "-m", "blueferry_iphone_charging",
    ]


def install_activation(data_home: Path | None = None) -> list[Path]:
    """Write the user manifest and D-Bus service file unless the system has them
    (for a checkout; ``blueferry plugins install`` does this itself)."""
    data_home = data_home or _data_home()
    template = parse_manifest(manifest_text())
    written: list[Path] = []
    system = [d for d in default_directories() if not str(d).startswith(str(data_home))]
    if not any((directory / f"{PLUGIN_ID}.plugin").exists() for directory in system):
        command = _command()
        text = manifest_text().replace(
            f"Exec={ENTRY_POINT} serve", "Exec=" + shlex.join([*command, "serve"]),
        ).replace(f"Cli={ENTRY_POINT}", "Cli=" + shlex.join(command))
        parse_manifest(text)  # never install something clients would ignore
        target = data_home / "blueferry" / "plugins" / f"{PLUGIN_ID}.plugin"
        _write(target, text)
        written.append(target)
        service = data_home / "dbus-1" / "services" / f"{template.bus_name}.service"
        _write(service, "[D-BUS Service]\nName={}\nExec={}\n".format(
            template.bus_name, shlex.join([*command, "serve"]),
        ))
        written.append(service)
    return written


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.chmod(0o644)
    os.replace(temporary, path)


def setup() -> int:
    from blueferry_iphone_charging import icons

    for path in [*install_activation(), *icons.install()]:
        print(f"Installed {path}")
    print("Done. Link the iPhone with `blueferry-iphone-charging link` (iPhone on the cable).")
    return 0


# ---- status ----------------------------------------------------------------------------------


def _running_plugin() -> str | None:
    """``GetCharging`` of the running plugin; None when it is not running
    (it is not started for this)."""
    import dbus

    bus = dbus.SessionBus()
    bus_name = parse_manifest(manifest_text()).bus_name
    if not bus.name_has_owner(bus_name):
        return None
    from blueferry_iphone_charging.service import CHARGING_INTERFACE

    proxy = bus.get_object(bus_name, "/io/weirdware/BlueFerry/Plugin", introspect=False)
    return str(proxy.GetCharging(dbus_interface=CHARGING_INTERFACE, timeout=STATUS_TIMEOUT))


def reply_level(data: dict) -> int | None:
    """``percent`` of a ``GetCharging`` reply; None when missing or odd."""
    from blueferry_iphone_charging.charging import level_of

    return level_of(data.get("percent"))


def card_line(data: dict, show_level: bool = True) -> str:
    """The card's line for a ``GetCharging`` reply (``show_level``: the setting)."""
    from blueferry_iphone_charging.charging import STATES, Shown
    from blueferry_iphone_charging.i18n import t
    from blueferry_iphone_charging.service import describe

    state = data.get("state")
    if state == "unlinked":
        return t("setup_title")
    if state == "disabled":
        return t("disabled")
    if state == "broken":
        return t("link_unusable")
    age = data.get("age_seconds")
    age = float(age) if isinstance(age, int) and not isinstance(age, bool) else None
    # The plugin says how old an answer is once it is older than the interval;
    # the terminal says it always.
    aged = state in STATES and age is not None and age >= 60
    return describe(Shown(str(state), age, aged),
                    reply_level(data) if state in STATES and show_level else None)


def status(*, links=None, settings=None,
           fetch: Callable[[], str | None] = _running_plugin) -> int:
    from blueferry_iphone_charging.store import StoreError

    links, settings = _stores(links), _settings(settings)
    try:
        stored = links.load()
    except StoreError as error:
        print(f"iPhone linked: the stored link is unusable ({error})")
        stored = None
    else:
        print(f"iPhone linked: {'yes' if stored is not None else 'no'}")
    if stored is not None:
        print("Wi-Fi connections switched on by link: "
              + ("yes" if stored.wifi_switched_on else "no"))
    show_level = True
    try:
        stored_settings = settings.load()
    except StoreError as error:
        print(f"Check interval: unreadable ({error})")
    else:
        show_level = stored_settings.show_level
        print(f"Check interval: {stored_settings.check_minutes} min")
        print(f"Level on the card: {'on' if show_level else 'off'}")
        print(f"Battery to BlueFerry: {'on' if stored_settings.report_battery else 'off'}")
    try:
        reply = fetch()
    except Exception as error:      # D-Bus missing or the plugin did not answer
        print(f"Plugin: no answer ({type(error).__name__})")
        return 0
    if reply is None:
        print("Plugin: not running (`blueferry-iphone-charging probe` reads once)")
        return 0
    try:
        data = json.loads(reply)
    except ValueError:
        print("Plugin: unreadable answer")
        return 1
    data = data if isinstance(data, dict) else {}
    print(f"Card: {card_line(data, show_level)}")
    level = reply_level(data)
    if level is not None:
        print(f"Level: {level} %")
    return 0


# ---- the iPhone: link, unlink, probe -------------------------------------------------------------

_LINK_FAILURES = {
    "no-usbmuxd": "usbmuxd is not running. Install and start usbmuxd (from libimobiledevice), "
                  "then run link again.",
    "no-phone": "No iPhone on the cable. Connect your iPhone, unlock it and run link again.",
    "several-phones": "More than one iPhone on the cable. Connect only your own iPhone.",
    "not-trusted": "This computer has no pairing with the iPhone yet. Unlock the iPhone and tap "
                   "Trust when it asks (for example after `idevicepair pair`), then run link "
                   "again.",
    "bad-record": "usbmuxd's pair record for this iPhone is incomplete. Pair again "
                  "(`idevicepair unpair`, `idevicepair pair`), then run link again.",
    "pin": "The iPhone did not present the certificate of its pair record. Nothing was stored.",
    "store-failed": "Could not store the copy (see the README: What is stored).",
}

_WIFI_QUESTION = ("Switch on Wi-Fi connections for trusted computers in the iPhone, so that it "
                  "is also read while it is in the same Wi-Fi? [y/N] ")


def _stores(links):
    from blueferry_iphone_charging.store import LinkStore

    return links or LinkStore()


def _settings(settings):
    from blueferry_iphone_charging.store import SettingsStore

    return settings or SettingsStore()


def link(wifi: bool | None = None, *, links=None, connect=None, ask=input) -> int:
    """Store the pairing with the iPhone on the cable; ask about Wi-Fi."""
    from blueferry_iphone_charging import iphone

    links = _stores(links)
    outcome = iphone.link_phone(links, connect=connect)
    if outcome.code != "linked":
        message = _LINK_FAILURES.get(
            outcome.code, f"Linking did not work ({outcome.code}). Is the iPhone unlocked?")
        print(message, file=sys.stderr)
        return 1
    print("Linked the iPhone on the cable.")
    print(f"Stored a copy of this computer's pairing with it (owner-only): {links.path}")
    print("That copy is a key to the iPhone: whoever has it can open a session with the "
          "iPhone as this computer. Keep it private; `blueferry-iphone-charging unlink` "
          "deletes it.")
    if outcome.wifi_on:
        print("Wi-Fi connections are already on in the iPhone: it is also read in the same "
              "Wi-Fi.")
        return 0
    if wifi is None:
        try:
            wifi = ask(_WIFI_QUESTION).strip().lower() in ("y", "yes")
        except EOFError:
            wifi = False
    if not wifi:
        print("Wi-Fi connections stay off: the iPhone is read only while it is on the cable. "
              "Run `blueferry-iphone-charging link --wifi` to change that.")
        return 0
    code = iphone.switch_wifi(links, True, connect=connect)
    if code in ("on", "already-on"):
        print("Wi-Fi connections are on. `blueferry-iphone-charging unlink` switches them off "
              "again (with the iPhone on the cable).")
        return 0
    print(f"Could not switch on Wi-Fi connections ({code}); the cable still works.",
          file=sys.stderr)
    return 1


def unlink(*, links=None, connect=None) -> int:
    """Delete the stored pairing; switch Wi-Fi connections off if link switched them on."""
    from blueferry_iphone_charging import iphone

    links = _stores(links)
    code, wifi = iphone.unlink_phone(links, connect=connect)
    if code == "none":
        print("No iPhone was linked.")
        return 0
    print(f"Deleted the stored copy of the pairing: {links.path}")
    if wifi == "off":
        print("Wi-Fi connections for trusted computers are switched off again in the iPhone.")
    elif wifi:
        print("Wi-Fi connections stay on in the iPhone (it is not on the cable). This "
              "computer can no longer use them.")
    print("The iPhone still trusts this computer (usbmuxd keeps its own record). To withdraw "
          "that trust: on the iPhone, Settings > General > Transfer or Reset iPhone > Reset > "
          "Reset Location & Privacy.")
    return 0


def _no_usbmuxd():
    raise FileNotFoundError("not asked: --via wifi")


def _yes_no(value: bool | None) -> str:
    return {True: "yes", False: "no", None: "unknown"}[value]


def probe(via: str = "any", *, links=None, bus=None, connect=None, wifi_dial=None,
          seconds: int = PROBE_SECONDS) -> int:
    """One read of the linked iPhone; prints nothing identifying."""
    from blueferry_iphone_charging import iphone
    from blueferry_iphone_charging.i18n import t
    from blueferry_iphone_charging.store import StoreError

    try:
        stored = _stores(links).load()
    except StoreError as error:
        print(f"The stored link is unusable: {error}", file=sys.stderr)
        return 1
    if stored is None:
        print("No iPhone linked: run `blueferry-iphone-charging link` with the iPhone on the "
              "cable.")
        return 1
    endpoints: tuple = ()
    if via in ("wifi", "any"):
        from blueferry_iphone_charging.avahi import AdvertMatcher, PhoneBrowser

        if bus is None:
            import dbus
            from dbus.mainloop.glib import DBusGMainLoop

            DBusGMainLoop(set_as_default=True)
            bus = dbus.SystemBus()
        browser = PhoneBrowser(bus, AdvertMatcher.for_record(stored.record), lambda: None)
        browser.start()
        _wait(lambda: bool(browser.endpoints()) or browser.state == "unavailable", seconds)
        endpoints = browser.endpoints()
        wifi_state = browser.state
        browser.stop()
        if via == "wifi" and not endpoints:
            print("Wi-Fi: the linked iPhone was not found"
                  + (" (Avahi is not running)" if wifi_state == "unavailable" else ""))
    result = iphone.read_charging(stored,
                                  connect=_no_usbmuxd if via == "wifi" else connect,
                                  endpoints=endpoints if via != "usb" else (),
                                  wifi_dial=wifi_dial)
    print(f"Transport: {result.transport or 'none'}")
    if result.outcome != "ok" or result.reading is None:
        print(f"iPhone answered: no ({result.outcome})")
        return 1
    reading = result.reading
    print("iPhone answered: yes")
    print(f"Charging: {_yes_no(reading.charging)}")
    print(f"External power: {_yes_no(reading.external)}")
    print(f"Fully charged: {_yes_no(reading.full)}")
    print(f"Level: {'unknown' if reading.level is None else f'{reading.level} %'}")
    print(f"State: {t(reading.state)}")
    return 0


def _wait(done, seconds: int) -> None:
    """Run the main loop until ``done()`` or ``seconds`` passed."""
    if done() or seconds <= 0:
        return
    from gi.repository import GLib

    loop = GLib.MainLoop()
    started = GLib.get_monotonic_time()

    def check() -> bool:
        if done() or GLib.get_monotonic_time() - started > seconds * 1_000_000:
            loop.quit()
            return False
        return True

    GLib.timeout_add(100, check)
    try:
        loop.run()
    except KeyboardInterrupt:
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=ENTRY_POINT, description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve", help="serve on the session bus (started by D-Bus)")
    commands.add_parser("setup", help="install the activation files (for a checkout)")
    commands.add_parser("status", help="print the link and, if the plugin runs, its card line")
    linking = commands.add_parser(
        "link", help="store the pairing with the iPhone on the cable")
    choice = linking.add_mutually_exclusive_group()
    choice.add_argument("--wifi", dest="wifi", action="store_true", default=None,
                        help="also switch on the iPhone's Wi-Fi connections, without asking")
    choice.add_argument("--no-wifi", dest="wifi", action="store_false",
                        help="leave the iPhone's Wi-Fi connections as they are, without asking")
    commands.add_parser("unlink", help="delete the stored pairing (Wi-Fi off again if needed)")
    probing = commands.add_parser("probe", help="read the linked iPhone once")
    probing.add_argument("--via", choices=("usb", "wifi", "any"), default="any",
                         help="the way to the iPhone (default: cable, else Wi-Fi)")
    probing.add_argument("--seconds", type=int, default=PROBE_SECONDS,
                         help=f"how long to look for the iPhone in the Wi-Fi "
                              f"(at most {MAX_PROBE_SECONDS})")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    if args.command == "setup":
        return setup()
    if args.command == "status":
        return status()
    if args.command == "link":
        return link(args.wifi)
    if args.command == "unlink":
        return unlink()
    if args.command == "probe":
        return probe(args.via, seconds=max(0, min(args.seconds, MAX_PROBE_SECONDS)))
    try:
        manifest = parse_manifest(manifest_text())
    except ManifestError as error:
        print(error, file=sys.stderr)
        return 1
    from blueferry_iphone_charging import icons
    from blueferry_iphone_charging.service import ChargingService

    icons.install()
    return run(lambda bus: ChargingService(manifest, bus).start())


if __name__ == "__main__":
    sys.exit(main())

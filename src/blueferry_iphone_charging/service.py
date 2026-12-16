"""The plugin process: whether the linked iPhone charges, as a card and on a
small D-Bus interface for other desktop tools.

Threads: Avahi signals and replies, the timer and ``GetCharging`` run on the
GLib main loop; they build an immutable :class:`View` under the lock.
``GetCardItems``, ``Status``, the setting and the settings buttons run on
the SDK's worker threads and only read that view (the buttons talk to the
iPhone over the cable themselves, on that worker). The one blocking piece on
the plugin's side, a read of the iPhone (sockets with short timeouts), runs
on a worker thread, at most one at a time, and hands its result back to the
main loop. The main loop itself only ``stat``s the link file once per tick
and reads it (a few KiB) when it changed.

Which iPhone: the one ``link`` stored. BlueFerry's plugin API does not tell
a plugin which phone BlueFerry is paired with (``GetStatus`` offers only a
random profile id, no address), so the plugin cannot compare the iPhone's
lockdown ``BluetoothAddress`` with it. Every read checks that the phone's
``UniqueDeviceID`` is the linked one; on the cable only the linked UDID is
dialled, in the Wi-Fi only adverts carrying this computer's ``authTag``.

The iPhone's battery for BlueFerry (capability ``battery``, proposed for
plugin API 1.7/1.8, not in the released library): ``GetPhoneBattery`` and the
content-free ``PhoneBatteryChanged`` are declared here on Plugin1 directly,
the way the released ``blueferry-plugin-api`` 1.6 exports every method, so
the plugin needs no newer library. A BlueFerry without the capability drops
``battery`` from the manifest and never calls the method; nothing else
changes there. The signal goes out on every successful reading (also an
unchanged one, which restarts BlueFerry's 180 s) and once when the value
goes. While BlueFerry takes the value (it called ``GetPhoneBattery`` within
:data:`CONSUMER_SECONDS`), the iPhone is read every
:data:`BATTERY_READ_SECONDS` instead of the user's interval, still one
attempt at a time, so the value does not lapse between readings.

Nothing identifying reaches the log, the card or the D-Bus reply: states,
outcome codes, counts and the battery level only.
"""
from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import dbus
import dbus.service
from blueferry.plugin_api import PLUGIN_INTERFACE
from blueferry.plugin_api.config import ConfigError
from blueferry.plugin_api.manifest import PluginManifest
from blueferry.plugin_api.service import CardService, PluginCallError
from blueferry.plugin_api.surfaces import ActionResult, CardItem

from blueferry_iphone_charging import icons, iphone
from blueferry_iphone_charging.charging import (
    STATES,
    UNREACHABLE,
    WAITING,
    Sample,
    Shown,
    shown,
)
from blueferry_iphone_charging.i18n import t
from blueferry_iphone_charging.settings import blueferry_disabled
from blueferry_iphone_charging.store import (
    DEFAULT_CHECK_MINUTES,
    LinkStore,
    Settings,
    SettingsStore,
    StoreError,
    valid_minutes,
)

log = logging.getLogger(__name__)

#: The interface other tools read (``GetCharging``, ``Changed``).
CHARGING_INTERFACE = "io.github.joshii_h.BlueFerryCharging1"
CHARGING_VERSION = 1
TICK_SECONDS = 30
#: The shortest time between two attempts when something asked for an early one.
EARLY_SECONDS = 20
#: The interval while BlueFerry takes the battery: it keeps a value for 180 s
#: after it was read (PLUGINS.md, ``battery``), so a reading every 2 minutes
#: keeps it shown and one failed attempt lets it lapse for a minute at most.
BATTERY_READ_SECONDS = 2 * 60
#: How long after its last ``GetPhoneBattery`` BlueFerry counts as taking the
#: value. BlueFerry calls once per ``PhoneBatteryChanged`` and never polls.
CONSUMER_SECONDS = 10 * 60
#: The largest ``age_seconds`` the contract allows.
MAX_BATTERY_AGE = 86400

Every = Callable[[int, Callable[[], bool]], object]
ChargeRead = Callable[[Any, tuple], iphone.ChargeResult]


def _every(seconds: int, callback: Callable[[], bool]) -> object:
    from gi.repository import GLib

    return GLib.timeout_add_seconds(seconds, callback)


def _system_browser(matcher: Any, on_change: Callable[[], None]) -> Any:
    from blueferry_iphone_charging.avahi import PhoneBrowser

    return PhoneBrowser(dbus.SystemBus(), matcher, on_change)


@dataclass(frozen=True, slots=True)
class View:
    #: ``starting``, ``disabled``, ``unlinked``, ``broken`` (the link file is
    #: unusable) or ``linked``.
    mode: str
    sample: Sample | None = None
    #: When the current link was picked up (monotonic seconds).
    since: float | None = None
    minutes: int = DEFAULT_CHECK_MINUTES
    show_level: bool = True
    report_battery: bool = True


def shown_of(view: View, now: float) -> Shown:
    return shown(view.sample, now, view.minutes * 60, view.since)


def _ago(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes >= 120:
        return t("hours_ago", hours=minutes // 60)
    return t("minutes_ago", minutes=minutes)


def describe(result: Shown, level: int | None = None) -> str:
    """The card subtitle (and the CLI line) for a linked iPhone; ``level``
    (percent) goes in front of a state, never with "not reachable"."""
    if result.state in STATES:
        text = t(result.state)
        if level is not None:
            text = t("level", percent=level) + " · " + text
        if result.aged and result.age is not None:
            text += " · " + t("seen", ago=_ago(result.age))
        return text
    if result.state == UNREACHABLE:
        return t("unreachable")
    return t("waiting")


def card_of(view: View, now: float) -> list[CardItem]:
    if view.mode == "disabled":
        return [CardItem("state", t("disabled"), icons.PHONE)]
    if view.mode == "starting":
        return [CardItem("state", t("starting"), icons.PHONE)]
    if view.mode == "unlinked":
        return [CardItem("setup", t("setup_title"), icons.PHONE, t("setup_hint"))]
    if view.mode == "broken":
        return [CardItem("setup", t("link_unusable"), icons.PHONE, t("link_unusable_hint"))]
    result = shown_of(view, now)
    return [CardItem("iphone", t("iphone"), icons.for_state(result.state),
                     describe(result, card_level(view, result)))]


def level_of(result: Shown) -> int | None:
    """The level of the reading shown, None while none is shown."""
    return result.reading.level if result.reading is not None else None


def card_level(view: View, result: Shown) -> int | None:
    """The level for the card and ``Status``: only with ``show_level`` on."""
    return level_of(result) if view.show_level else None


def charging_json(view: View, now: float) -> dict[str, object]:
    """``GetCharging``'s reply (see the README)."""
    data: dict[str, object] = {
        "version": CHARGING_VERSION, "linked": view.mode == "linked", "state": view.mode,
        "charging": None, "full": None, "external": None, "percent": None,
        "age_seconds": None, "transport": None,
    }
    if view.mode != "linked":
        return data
    result = shown_of(view, now)
    data["state"] = result.state
    if result.age is not None:
        data["age_seconds"] = int(result.age)
    if result.reading is not None and view.sample is not None:
        data.update(charging=result.reading.charging, full=result.reading.full,
                    external=result.reading.external, percent=result.reading.level,
                    transport=view.sample.transport or None)
    return data


def battery_json(view: View, now: float) -> dict[str, object]:
    """``GetPhoneBattery``'s reply: the reading shown, all null without one
    (waiting, not reachable, not linked) or with ``report_battery`` off."""
    data: dict[str, object] = {"percent": None, "charging": None, "full": None,
                               "age_seconds": 0}
    if view.mode != "linked" or not view.report_battery:
        return data
    result = shown_of(view, now)
    if result.reading is None or result.age is None:
        return data
    reading = result.reading
    # BlueFerry reads "full" as "fully charged on a charger". Seen on a real
    # iPhone: off the cable at 100 % it still answers FullyCharged true, and
    # BlueFerry then said "fully charged" for a phone that was not plugged in.
    full = reading.full if reading.external is not False else False
    data.update(percent=reading.level, charging=reading.charging, full=full,
                age_seconds=min(MAX_BATTERY_AGE, max(0, int(result.age))))
    return data


def battery_known(data: dict[str, object]) -> bool:
    return any(data[key] is not None for key in ("percent", "charging", "full"))


class ChargingService(CardService):
    """Capability ``card``, the proposed ``battery`` (``GetPhoneBattery``,
    ``PhoneBatteryChanged`` on Plugin1) and
    ``io.github.joshii_h.BlueFerryCharging1``."""

    def __init__(
        self,
        manifest: PluginManifest,
        bus: Any = None,
        *,
        browser_factory: Callable[[Any, Callable[[], None]], Any] = _system_browser,
        links: LinkStore | None = None,
        settings: SettingsStore | None = None,
        charge_read: ChargeRead | None = None,
        usbmux_connect: Any = None,
        wifi_dial: Any = None,
        every: Every | None = _every,
        disabled: Callable[[], bool] = blueferry_disabled,
        **kwargs: Any,
    ) -> None:
        super().__init__(manifest, bus, **kwargs)
        self._browser_factory = browser_factory
        self._links = links or LinkStore()
        self._settings = settings or SettingsStore()
        self._connect = usbmux_connect
        self._wifi_dial = wifi_dial
        self._charge_read = charge_read or self._read
        self._every = every
        self._disabled = disabled
        self._lock = threading.Lock()          # guards _view
        self._view = View("starting")
        self._shown_key: tuple | None = None
        # Main loop only.
        stored = self._load_settings()
        self._minutes = stored.check_minutes
        self._show_level = stored.show_level
        self._report_battery = stored.report_battery
        # When BlueFerry last called GetPhoneBattery; whether it last heard of a value.
        self._consumer_at: float | None = None
        self._battery_known = False
        self._link: Any = None
        self._broken = False
        self._link_stamp: Any = None
        self._since: float | None = None
        self._browser: Any = None
        self._sample: Sample | None = None
        self._last_attempt: float | None = None
        self._early = False
        self._attempting = False
        self._read_logged: tuple | None = None
        self._off = False

    # ---- lifecycle (main loop) ---------------------------------------------------

    def start(self) -> ChargingService:
        if self._every is not None:
            self._every(TICK_SECONDS, self.tick)
        self.tick()
        return self

    def tick(self) -> bool:
        """Every 30 s: follow BlueFerry's kill switch and the link file, ask
        the iPhone when it is time, keep the process alive while linked."""
        self._off = self._disabled()
        if self._off:
            self.stop()
            self._publish(View("disabled"))
            return True
        self._follow_link()
        self._maybe_attempt()
        if self._link is not None:
            # The state only reaches the clients while the process runs.
            self.last_activity = self._clock()
        self._changed()             # a reading may have aged
        return True

    def stop(self) -> None:
        if self._browser is not None:
            self._browser.stop()
        self._browser = None
        self._link = self._link_stamp = None
        self._broken = False
        self._sample = None

    # ---- the link (main loop) --------------------------------------------------------

    def _follow_link(self) -> None:
        """Pick up ``link``/``unlink`` (CLI or settings button) by the file's stamp."""
        stamp = self._links.stamp()
        if stamp == self._link_stamp:
            return
        self._link_stamp = stamp
        broken = False
        try:
            link = self._links.load() if stamp is not None else None
        except StoreError as error:
            log.info("iPhone link unusable: %s", type(error).__name__)
            link, broken = None, True
        self._broken = broken
        if link is not None and self._link is not None and \
                link.udid == self._link.udid and \
                link.record.to_plist() == self._link.record.to_plist():
            self._link = link       # only the Wi-Fi flag changed
            return
        self._link = link
        self._sample = None
        self._last_attempt = None
        self._since = self._clock()
        if self._browser is not None:
            self._browser.stop()
            self._browser = None
        if link is not None:
            from blueferry_iphone_charging.avahi import AdvertMatcher

            self._browser = self._browser_factory(AdvertMatcher.for_record(link.record),
                                                  self._soon)
            self._browser.start()
        log.info("iPhone %s", "linked" if link is not None else "not linked")

    def _relink(self) -> None:
        """After a settings button: read the link now and try at once."""
        self._link_stamp = object()         # differs from any stamp: reload
        self._follow_link()
        self._maybe_attempt()
        self._changed()

    # ---- reading (main loop, one read on a worker) -------------------------------------

    def _soon(self) -> None:
        """The iPhone appeared in (or left) the Wi-Fi: ask before the interval
        is over, still at most one attempt every :data:`EARLY_SECONDS`."""
        self._early = True
        self._maybe_attempt()

    def _maybe_attempt(self) -> None:
        if self._off or self._link is None or self._attempting:
            return
        now = self._clock()
        wait = EARLY_SECONDS if self._early else self._interval(now)
        if self._last_attempt is not None and now - self._last_attempt < wait:
            return
        self._early = False
        self._attempting = True
        self._last_attempt = now
        link = self._link
        endpoints = self._browser.endpoints() if self._browser is not None else ()

        def work() -> None:
            try:
                result = self._charge_read(link, endpoints)
            except Exception as error:      # never let a read take the plugin down
                log.info("iPhone read failed: %s", type(error).__name__)
                result = iphone.ChargeResult("", "error")
            self._to_main(lambda: self._read_done(link, result))

        self._start_worker(work)

    def _interval(self, now: float) -> float:
        """The user's interval, or :data:`BATTERY_READ_SECONDS` while
        BlueFerry takes the battery (``report_battery`` on)."""
        interval = self._minutes * 60
        if self._report_battery and self._consumer_at is not None and \
                now - self._consumer_at <= CONSUMER_SECONDS:
            return min(interval, BATTERY_READ_SECONDS)
        return interval

    def _read(self, link: Any, endpoints: tuple) -> iphone.ChargeResult:
        """The real read (worker thread)."""
        return iphone.read_charging(link, connect=self._connect, endpoints=endpoints,
                                    wifi_dial=self._wifi_dial)

    def _read_done(self, link: Any, result: iphone.ChargeResult) -> None:
        self._attempting = False
        if link is not self._link:
            return                          # unlinked or relinked meanwhile
        state = result.reading.state if result.reading is not None else ""
        summary = (result.outcome, result.transport, state)
        if summary != self._read_logged:
            self._read_logged = summary
            log.info("iPhone read: %s via %s; %s", result.outcome,
                     result.transport or "nothing", state or "no state")
        if result.outcome != "ok" or result.reading is None:
            return                          # a failed attempt changes nothing on screen
        self._sample = Sample(result.reading, self._clock(), result.transport)
        self._changed(fresh=True)

    # ---- the view ---------------------------------------------------------------------

    def _changed(self, *, fresh: bool = False) -> None:
        """``fresh``: a new reading just arrived."""
        if self._off:
            return
        if self._link is not None:
            mode = "linked"
        else:
            mode = "broken" if self._broken else "unlinked"
        self._publish(View(mode, self._sample, self._since, self._minutes, self._show_level,
                           self._report_battery), fresh=fresh)

    def _publish(self, view: View, *, fresh: bool = False) -> None:
        """Keep the new view; ping the clients when what they see changed."""
        with self._lock:
            self._view = view
        now = self._clock()
        self._battery_changed(view, now, fresh)
        key = tuple((item.id, item.icon, item.title, item.subtitle)
                    for item in card_of(view, now)) + (view.mode,)
        if key == self._shown_key:
            return
        self._shown_key = key
        result = shown_of(view, now) if view.mode == "linked" else None
        log.info("view: %s%s", view.mode, f", {result.state}" if result else "")
        self.emit_card_changed()
        self._to_main(self.Changed)

    def _battery_changed(self, view: View, now: float, fresh: bool) -> None:
        """``PhoneBatteryChanged`` on every new reading BlueFerry may have
        (unchanged ones too: they restart its 180 s) and once when the value
        goes (not reachable, unlinked, disabled, switched off)."""
        known = battery_known(battery_json(view, now))
        if (known and fresh) or known != self._battery_known:
            self._to_main(self.PhoneBatteryChanged)
        self._battery_known = known

    def view(self) -> View:
        with self._lock:
            return self._view

    # ---- card and status (worker thread) ----------------------------------------------

    def card_items(self) -> list[CardItem]:
        return card_of(self.view(), self._clock())

    def status(self) -> dict[str, object]:
        view = self.view()
        if view.mode == "disabled":
            return {"state": "unconfigured", "detail": t("disabled")}
        if view.mode == "starting":
            return {"state": "busy", "detail": t("starting")}
        if view.mode == "unlinked":
            return {"state": "unconfigured", "detail": t("setup_title")}
        if view.mode == "broken":
            return {"state": "error", "detail": t("link_unusable")}
        result = shown_of(view, self._clock())
        detail = t("status_state", state=describe(result, card_level(view, result)))
        return {"state": "busy" if result.state == WAITING else "ok", "detail": detail}

    # ---- setting and settings buttons (worker thread) ---------------------------------

    def _load_settings(self) -> Settings:
        try:
            return self._settings.load()
        except StoreError as error:
            log.info("settings unreadable: %s", type(error).__name__)
            return Settings()

    def config_values(self) -> dict[str, object]:
        try:
            stored = self._settings.load()
        except StoreError:
            raise PluginCallError(t("settings_unreadable")) from None
        return {"check_minutes": stored.check_minutes, "show_level": stored.show_level,
                "report_battery": stored.report_battery}

    def apply_config(self, values: dict[str, object]) -> None:
        stored = self._load_settings()      # for a key the update leaves out
        minutes = values.get("check_minutes", stored.check_minutes)
        if not valid_minutes(minutes):
            raise ConfigError("check_minutes", t("minutes_range"))
        show_level = values.get("show_level", stored.show_level)
        if not isinstance(show_level, bool):
            raise ConfigError("show_level", t("on_or_off"))
        report_battery = values.get("report_battery", stored.report_battery)
        if not isinstance(report_battery, bool):
            raise ConfigError("report_battery", t("on_or_off"))
        wanted = Settings(int(minutes), show_level, report_battery)  # type: ignore[arg-type]
        try:
            self._settings.save(wanted)
        except (StoreError, OSError):
            raise ConfigError("", t("store_failed")) from None

        def take() -> None:
            self._minutes, self._show_level = wanted.check_minutes, wanted.show_level
            self._report_battery = wanted.report_battery
            self._changed()

        self._to_main(take)

    def config_action(self, action_id: str) -> ActionResult:
        if action_id == "link_iphone":
            outcome = iphone.link_phone(self._links, connect=self._connect)
            log.info("settings: link %s", outcome.code)
            messages = {"linked": "link_done", "no-phone": "link_no_phone",
                        "several-phones": "link_several", "not-trusted": "link_not_trusted",
                        "no-usbmuxd": "link_no_usbmuxd"}
            key = messages.get(outcome.code, "link_failed")
            self._to_main(self._relink)
            return ActionResult(outcome.code == "linked", t(key, code=outcome.code))
        if action_id == "allow_wifi":
            code = iphone.switch_wifi(self._links, True, connect=self._connect)
            log.info("settings: Wi-Fi %s", code)
            messages = {"on": "wifi_on", "already-on": "wifi_already",
                        "not-linked": "not_linked", "not-on-cable": "not_on_cable"}
            ok = code in ("on", "already-on")
            return ActionResult(ok, t(messages.get(code, "wifi_failed"), code=code))
        if action_id == "unlink_iphone":
            code, wifi = iphone.unlink_phone(self._links, connect=self._connect)
            log.info("settings: unlink %s, Wi-Fi %s", code, wifi or "untouched")
            self._to_main(self._relink)
            if code == "none":
                return ActionResult(True, t("nothing_linked"))
            if wifi == "off":
                return ActionResult(True, t("unlinked_wifi_off"))
            if wifi:
                return ActionResult(True, t("unlinked_wifi_left"))
            return ActionResult(True, t("unlinked"))
        return ActionResult(False, t("link_failed", code="unknown"))

    # ---- D-Bus: Plugin1, proposed capability ``battery`` ----------------------------------

    @dbus.service.method(
        PLUGIN_INTERFACE, in_signature="", out_signature="s", sender_keyword="sender",
    )
    def GetPhoneBattery(self, sender=None) -> str:
        """JSON ``{"percent", "charging", "full", "age_seconds"}`` (PLUGINS.md,
        ``battery``); memory only, answers at once on the main loop."""
        before = self.last_activity
        self.admit(sender)
        view = self.view()
        if view.mode != "linked":
            self.last_activity = before     # as GetCharging
        elif view.report_battery:
            self._consumer_at = self._clock()
        return json.dumps(battery_json(view, self._clock()))

    @dbus.service.signal(PLUGIN_INTERFACE, signature="")
    def PhoneBatteryChanged(self) -> None:
        """Content-free: BlueFerry calls GetPhoneBattery."""

    # ---- D-Bus: io.github.joshii_h.BlueFerryCharging1 ----------------------------------

    @dbus.service.method(
        CHARGING_INTERFACE, in_signature="", out_signature="s", sender_keyword="sender",
    )
    def GetCharging(self, sender=None) -> str:
        """JSON, see the README; memory only, answers at once."""
        before = self.last_activity
        self.admit(sender)
        view = self.view()
        if view.mode != "linked":
            # A client polling keeps a plugin with an iPhone to follow alive,
            # not one that has nothing to report.
            self.last_activity = before
        return json.dumps(charging_json(view, self._clock()))

    @dbus.service.signal(CHARGING_INTERFACE, signature="")
    def Changed(self) -> None:
        """Content-free: call GetCharging again."""


__all__ = ["CHARGING_INTERFACE", "ChargingService", "describe"]

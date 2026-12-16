"""User-visible strings in German and English, picked from the locale
(the same scheme as blueferry-plugin-watch, -airpods, -calendar,
-localsend and -webdav)."""
from __future__ import annotations

import os

_DE = {
    "iphone": "iPhone",
    "charging": "lädt",
    "full": "voll geladen",
    "plugged": "angeschlossen, lädt nicht",
    "unplugged": "nicht angeschlossen",
    "level": "{percent} %",
    "waiting": "wartet auf die erste Antwort des iPhones",
    "unreachable": "nicht erreichbar",
    "seen": "Stand {ago}",
    "minutes_ago": "vor {minutes} min",
    "hours_ago": "vor {hours} h",
    "setup_title": "Kein iPhone verknüpft",
    "setup_hint": (
        "iPhone per Kabel anschliessen und entsperren, dann in den Einstellungen dieses "
        "Plugins «iPhone verknüpfen» drücken (README: Verknüpfen)"
    ),
    "link_unusable": "Die gespeicherte Verknüpfung ist unbrauchbar",
    "link_unusable_hint": "Das iPhone neu verknüpfen (README: Verknüpfen)",
    "starting": "Starte …",
    "disabled": "In BlueFerry deaktiviert",
    "status_state": "iPhone: {state}",
    "minutes_range": "Bitte 2 bis 30 Minuten.",
    "on_or_off": "Bitte ein oder aus.",
    "store_failed": "Konnte nicht gespeichert werden.",
    "settings_unreadable": "Einstellungen nicht lesbar",
    "link_done": "iPhone verknüpft. Die gespeicherte Kopie ist ein Schlüssel zum iPhone (README).",
    "link_no_phone": "Kein iPhone am Kabel: anschliessen, entsperren und nochmals versuchen.",
    "link_several": "Mehr als ein iPhone am Kabel: nur das eigene iPhone anschliessen.",
    "link_not_trusted": (
        "Das iPhone vertraut diesem Computer noch nicht: entsperren, «Vertrauen» tippen, "
        "nochmals versuchen."
    ),
    "link_no_usbmuxd": "usbmuxd läuft nicht: usbmuxd installieren und starten.",
    "link_failed": "Verknüpfen hat nicht geklappt ({code}).",
    "wifi_on": "WLAN-Verbindungen sind an: das iPhone wird auch im selben WLAN gelesen.",
    "wifi_already": "WLAN-Verbindungen waren schon an.",
    "not_linked": "Zuerst das iPhone verknüpfen.",
    "not_on_cable": "Das verknüpfte iPhone mit dem Kabel anschliessen und entsperren.",
    "wifi_failed": "WLAN-Verbindungen liessen sich nicht schalten ({code}).",
    "unlinked": "iPhone getrennt, die gespeicherte Kopie ist gelöscht.",
    "unlinked_wifi_off": "iPhone getrennt, WLAN-Verbindungen sind wieder aus.",
    "unlinked_wifi_left": (
        "iPhone getrennt. Die WLAN-Verbindungen bleiben an, weil das iPhone nicht am Kabel "
        "ist (README: Rückgängig machen)."
    ),
    "nothing_linked": "Es war kein iPhone verknüpft.",
}

_EN = {
    "iphone": "iPhone",
    "charging": "charging",
    "full": "fully charged",
    "plugged": "plugged in, not charging",
    "unplugged": "not plugged in",
    "level": "{percent} %",
    "waiting": "waiting for the iPhone's first answer",
    "unreachable": "not reachable",
    "seen": "seen {ago}",
    "minutes_ago": "{minutes} min ago",
    "hours_ago": "{hours} h ago",
    "setup_title": "No iPhone linked",
    "setup_hint": (
        "Connect the iPhone by cable and unlock it, then press Link iPhone in this "
        "plugin's settings (README: Link)"
    ),
    "link_unusable": "The stored link is unusable",
    "link_unusable_hint": "Link the iPhone again (README: Link)",
    "starting": "Starting …",
    "disabled": "Disabled in BlueFerry",
    "status_state": "iPhone: {state}",
    "minutes_range": "Use 2 to 30 minutes.",
    "on_or_off": "Use on or off.",
    "store_failed": "Could not store it.",
    "settings_unreadable": "Settings unreadable",
    "link_done": "iPhone linked. The stored copy is a key to the iPhone (README).",
    "link_no_phone": "No iPhone on the cable: connect it, unlock it and try again.",
    "link_several": "More than one iPhone on the cable: connect only your own iPhone.",
    "link_not_trusted": (
        "The iPhone does not trust this computer yet: unlock it, tap Trust and try again."
    ),
    "link_no_usbmuxd": "usbmuxd is not running: install and start usbmuxd.",
    "link_failed": "Linking did not work ({code}).",
    "wifi_on": "Wi-Fi connections are on: the iPhone is also read in the same Wi-Fi.",
    "wifi_already": "Wi-Fi connections were already on.",
    "not_linked": "Link the iPhone first.",
    "not_on_cable": "Connect the linked iPhone with the cable and unlock it.",
    "wifi_failed": "Could not switch Wi-Fi connections ({code}).",
    "unlinked": "iPhone unlinked; the stored copy is deleted.",
    "unlinked_wifi_off": "iPhone unlinked; Wi-Fi connections are off again.",
    "unlinked_wifi_left": (
        "iPhone unlinked. Wi-Fi connections stay on because the iPhone is not on the cable "
        "(README: Undo)."
    ),
    "nothing_linked": "No iPhone was linked.",
}


def german() -> bool:
    for variable in ("LC_ALL", "LC_MESSAGES", "LANGUAGE", "LANG"):
        value = os.environ.get(variable)
        if value:
            return value.split(":")[0].lower().startswith("de")
    return False


def t(key: str, **values: object) -> str:
    table = _DE if german() else _EN
    return table.get(key, _EN.get(key, key)).format(**values)

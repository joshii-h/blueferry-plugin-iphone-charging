# Changelog

All notable changes to blueferry-plugin-iphone-charging.

## 0.1.0 – 2026-12-16

First version, for plugin API 1.5 (settings buttons from 1.6). `link`,
`probe` over the cable and over Wi-Fi and the card ran against a real
iPhone 15 (iOS 27.3); the rest is tested with fakes (see "What is verified
on hardware" in the README).

- One card line "iPhone": charging, fully charged, plugged in (not
  charging), not plugged in, with the age of the answer once it is older
  than the interval, and "not reachable" once the iPhone has not answered
  for three intervals. The level is not repeated: BlueFerry has it over
  Bluetooth.
- `blueferry-iphone-charging link` (or the settings button "Link iPhone")
  stores a private, owner-only copy of this computer's pair record with the
  iPhone on the cable and asks before switching on the iPhone's Wi-Fi
  connections; `unlink` deletes it and switches Wi-Fi connections off again
  if `link` switched them on. Only the linked iPhone is ever contacted.
- Every few minutes (setting "iPhone check interval", 2 to 30, default 5)
  one quiet attempt over the cable or, found through Avahi by its auth tag,
  the Wi-Fi; about 20 seconds after the iPhone appears in the Wi-Fi once
  more.
- `io.github.joshii_h.BlueFerryCharging1` on the plugin's bus name:
  `GetCharging()` as JSON and the content-free `Changed()` signal.
- `status` and `probe` on the command line, printing nothing identifying.
- Standard-library lockdown, usbmuxd and mDNS client copied from
  blueferry-plugin-watch 0.2.1 (verified there against a real iPhone), with
  the iPhone's TLS certificate pinned to the pair record's device
  certificate.

# Changelog

All notable changes to blueferry-plugin-iphone-charging.

## 0.3.0 – 2026-12-16

- BlueFerry's own battery display can use the iPhone's battery: the plugin
  declares the capability `battery`, **proposed for plugin API 1.7/1.8 and
  not merged yet**, and answers `Plugin1.GetPhoneBattery()` with the
  reading the card shows (`percent`, `charging`, `full`, `age_seconds`;
  all `null` without one, including "not reachable"). It emits
  `PhoneBatteryChanged()` after every successful reading and once when the
  value goes. Such a BlueFerry uses it after Bluetooth LE and USB, before
  the hands-free 20 % steps. On other versions nothing changes: the
  unknown capability is dropped and the card stays; the plugin still
  depends on `blueferry-plugin-api` 1.6.0 and declares method and signal
  itself.
- While BlueFerry takes the value (it asked within the last 10 minutes),
  the iPhone is read every 2 minutes instead of the interval, because
  BlueFerry keeps a value for 180 seconds only; still one attempt at a
  time. Otherwise the interval stays as set.
- Setting "Give BlueFerry the battery level" (on by default, under
  "Advanced") to switch the report off; `status` prints "Battery to
  BlueFerry: on/off".
- Tested with fakes only; not yet run against a BlueFerry with the
  capability.

## 0.2.0 – 2026-12-16

- The card shows the exact battery level with the state, for example
  "82 % · charging" or "100 % · fully charged", as a fallback: BlueFerry
  has the exact level only while its Bluetooth LE link works, otherwise
  only the hands-free indicator in 20 % steps. The plugin cannot feed
  BlueFerry's own battery display. Without a usable level the line stays as
  before; with "not reachable" no level is shown.
- Setting "Show the battery level on the card" (on by default, under
  "Advanced") to leave it off the card.
- `GetCharging` adds `percent` (whole number 0 to 100, or `null`); `probe`
  and `status` print "Level: 82 %"; `status` also prints whether the level
  is on the card.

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

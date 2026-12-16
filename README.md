# blueferry-plugin-iphone-charging

Whether your iPhone is charging, in BlueFerry: **charging**, **fully
charged**, **plugged in, not charging** or **not plugged in**, with the
exact battery level in front ("82 % · charging"), read from the iPhone's
lockdown service over the USB cable or, after a one-time setup, over the
Wi-Fi.

A plugin for [BlueFerry](https://github.com/joshii-h/blueferry) that shows
one line in the "From plugins" section of the phone card (capability `card`,
plugin name "iPhone charging"), and offers the same state on a small D-Bus
interface for other desktop tools. It runs as its own process on the
session bus and talks to BlueFerry only through `blueferry.plugin_api`
(plugin API 1.5, settings buttons from 1.6, and the proposed `battery`
capability where BlueFerry has it; see `PLUGINS.md` in the BlueFerry
repository).

Card and status texts are German or English, following the locale
(`LC_ALL`, `LC_MESSAGES`, `LANGUAGE`, `LANG`), as in the other plugins; the
command line stays English apart from the card lines `status` and `probe`
print.

## Why

Over Bluetooth the iPhone reports its battery level but **no charging
flag**: the LE Battery Service has only the level, HFP only its battery
indicator. BlueFerry therefore shows the level exactly, but cannot say
whether the phone is on a charger.

BlueFerry's opt-in core feature for the USB charging state
([erikwb/blueferry#465](https://github.com/erikwb/blueferry/issues/465)) asks
the iPhone through libimobiledevice while it is plugged into **this
computer**. This plugin adds the **Wi-Fi**: the iPhone on a charger
elsewhere in the flat, in the same Wi-Fi, is read too. On the cable both
work; the core feature notices a plug-in faster.

The exact level comes along with the charging state, and the card shows it
as a fallback: BlueFerry has the exact level only while its Bluetooth LE
link to the iPhone works. That link can fail for a long time; BlueFerry then
has only the hands-free indicator in 20 % steps (seen: "about 100 %" at a
real 82 %). The released plugin API has no way to feed BlueFerry's own
battery display, so the level appears on the plugin's line, not in the
header. Switch it off with the setting **Show the battery level on the
card** if the header is enough for you. A BlueFerry with the proposed
`battery` capability takes the level into its own display as well; see
[The battery in BlueFerry's own display](#the-battery-in-blueferrys-own-display).

## Requirements

- **usbmuxd** running (from libimobiledevice), for the setup and for
  reading over the cable.
- Your **iPhone**, trusted by this computer (tap "Trust" on the iPhone when
  you connect it the first time, or run `idevicepair pair`).
- For reading without the cable: the iPhone in the **same Wi-Fi** with
  "Wi-Fi connections" for trusted computers switched on (the setup asks),
  and **avahi-daemon** running (mDNS); without Avahi only the cable is used.

## Install

```sh
blueferry plugins install https://github.com/joshii-h/blueferry-plugin-iphone-charging
```

BlueFerry shows the source, the version tag and commit, the capabilities and
the command it will run, and installs only after you confirm. Update with
`blueferry plugins update io.weirdware.blueferry.iphonecharging`, remove with
`blueferry plugins remove io.weirdware.blueferry.iphonecharging`. BlueFerry
installs only from `https://` Git URLs; from a local checkout run
`.venv/bin/blueferry-iphone-charging setup` instead (see "Develop").

The two settings, **iPhone check interval (minutes)** (2 to 30, default 5)
and **Show the battery level on the card** (default on), both under
"Advanced", are in the plugin's settings, next to the buttons **Link
iPhone**, **Also read over Wi-Fi** and **Unlink iPhone**.

## Link

With the iPhone on the cable and unlocked:

```sh
blueferry-iphone-charging link      # or: blueferry plugins charging link
```

or press **Link iPhone** in the plugin's settings (BlueFerry with plugin
API 1.6). `link`

1. asks usbmuxd for this computer's pair record with the iPhone on the
   cable (usbmuxd hands it out only while the iPhone is attached; exactly
   one iPhone may be on the cable),
2. opens a session with it to check that it works and that it is that
   iPhone,
3. stores a private copy for your user (see "What is stored"), and
4. **asks** whether to switch on the iPhone's Wi-Fi connections for trusted
   computers (`--wifi`/`--no-wifi` answer in advance; the settings button
   **Also read over Wi-Fi** does the same). That switch can only be changed
   over the cable.

### Which iPhone counts

Only the iPhone you linked. The design wanted the iPhone BlueFerry is paired
with (its lockdown `BluetoothAddress` compared with BlueFerry's phone), but
BlueFerry's plugin API does not tell a plugin which phone that is: there is
no phone address in it, and the daemon's `GetStatus` names only a random
profile id. So the plugin binds to the iPhone `link` stored:

- over the cable, only the phone whose UDID usbmuxd lists as the linked one
  is dialled; another iPhone on the cable is never contacted;
- in the Wi-Fi, only an advert carrying the `authTag` the linked iPhone
  publishes for this computer's HostID is used (older iOS: its Wi-Fi MAC);
  other phones are never contacted;
- every session checks that the phone's `UniqueDeviceID` is the linked one
  before anything else is read.

If BlueFerry's phone and the linked iPhone differ, the plugin shows the
linked one. Link the iPhone BlueFerry is paired with.

## What it shows

One line, titled "iPhone":

| State | Card (English) | Card (German) |
| --- | --- | --- |
| Not linked | No iPhone linked — Connect the iPhone by cable and unlock it, then press Link iPhone in this plugin's settings (README: Link) | Kein iPhone verknüpft — iPhone per Kabel anschliessen und entsperren, dann in den Einstellungen dieses Plugins «iPhone verknüpfen» drücken (README: Verknüpfen) |
| Linked, no answer yet | waiting for the iPhone's first answer | wartet auf die erste Antwort des iPhones |
| Charging | 82 % · charging | 82 % · lädt |
| Full | 100 % · fully charged | 100 % · voll geladen |
| On power, holding its charge | 82 % · plugged in, not charging | 82 % · angeschlossen, lädt nicht |
| On battery | 82 % · not plugged in | 82 % · nicht angeschlossen |
| Answer older than the interval | 82 % · charging · seen 12 min ago | 82 % · lädt · Stand vor 12 min |
| No answer for long | not reachable | nicht erreichbar |
| Link file unusable | The stored link is unusable — Link the iPhone again (README: Link) | Die gespeicherte Verknüpfung ist unbrauchbar — Das iPhone neu verknüpfen (README: Verknüpfen) |

Without a usable level (missing, or not a whole number from 0 to 100), or
with the setting **Show the battery level on the card** off, the line is
the state alone ("charging"). The level always belongs to the reading shown:
once the card says "not reachable", it shows no level either.

"Disabled in BlueFerry" replaces the line when the plugin is switched off
there.

How the four states come from the iPhone's battery domain
(`com.apple.mobile.battery`):

1. `BatteryIsCharging` true: charging.
2. `ExternalConnected` false: not plugged in.
3. `FullyCharged` true: fully charged.
4. `ExternalConnected` true: plugged in, not charging. A real iPhone 15
   reported this at 86 % for a while, holding its charge on the cable.
5. Anything else (no charging flag, or "not charging" without knowing
   whether power is connected) is not used: the card never guesses.

How an answer ages: up to one interval (plus 90 s for the attempt itself)
the state is shown as it is; after that with how old it is ("seen 12 min
ago"); once the iPhone has not answered for three intervals (at least
15 minutes) the card says **not reachable** instead of an old state. The
same holds when the iPhone never answered since it was linked.

The icon is an iPhone with a bolt while it charges, with a plug while it is
on power without charging (or full), and a plain iPhone otherwise. The
plugin brings these three symbolic icons and copies them into your
`hicolor` theme (`~/.local/share/icons/hicolor/scalable/status`) when it
starts. The item sends no `glance` (the level is in the line itself).

The card appears in every BlueFerry client and in `blueferry cards`.

## The battery in BlueFerry's own display

Since 0.3.0 the plugin also declares the capability `battery`
(`Capabilities=card;battery;`). It needs a BlueFerry that has it: the
capability is **proposed for plugin API 1.7/1.8 and not merged yet**
([erikwb/blueferry#467](https://github.com/erikwb/blueferry/pull/467)). Such
a BlueFerry uses the level and the charging state in its own battery
display and low-battery warning, in every client, as a **fallback**: an
exact Bluetooth LE level comes first, then the level read over this
computer's USB cable, then this plugin's level (shown as exact), and only
then the hands-free 20 % steps. "Charging" and "fully charged" from the
plugin appear next to the battery when USB says nothing.

**On other BlueFerry versions nothing changes.** BlueFerry and plugin API
1.6 drop the unknown capability and load the plugin with its card as
before (the manifest keeps `ApiVersion=1.5`); nobody calls the method.
The plugin needs no newer `blueferry-plugin-api` either: it declares the
method and the signal itself, on BlueFerry's `Plugin1` interface.

What BlueFerry gets, from memory, on `Plugin1.GetPhoneBattery() → s`:

```json
{"percent": 82, "charging": true, "full": false, "age_seconds": 40}
```

- `percent`, `charging` and `full` are those of the reading the card shows
  (`percent` `null` when the iPhone sent no usable level, `full` `null`
  when it sent no flag), `age_seconds` is how long ago it arrived.
- All `null` (and `age_seconds` 0) while there is no such reading: no link,
  no answer yet, "not reachable", disabled in BlueFerry, or the setting
  **Give BlueFerry the battery level** (on by default, under "Advanced")
  off. The card and `GetCharging` do not depend on that setting.
- The content-free signal `PhoneBatteryChanged()` goes out after **every**
  successful reading, also when nothing changed, and once when the value
  goes (not reachable, unlinked, disabled, switched off). BlueFerry calls
  `GetPhoneBattery` on each signal and never polls.

**Why every 2 minutes then.** BlueFerry keeps a value for 180 seconds after
the plugin read it (`age_seconds` plus the time since its reply). With the
default interval of 5 minutes the level would be shown for 3 minutes of
every 5 and then fall back to the 20 % steps; an honest `age_seconds` and
signals without a new reading cannot stretch that. So while BlueFerry takes
the value (it called `GetPhoneBattery` within the last 10 minutes) and the
setting is on, the plugin reads the iPhone every **2 minutes** instead of
the interval (or the interval, if that is shorter), still one attempt at a
time. A single failed attempt then lets the value lapse for about a
minute. Without such a BlueFerry nobody calls the method and the plugin
stays at your interval, so older versions cost nothing extra. Switching
the setting off also ends the shorter interval.

BlueFerry cannot check that the value belongs to the iPhone it is paired
with; this plugin only reads the iPhone you linked (see "Which iPhone
counts"), and BlueFerry names the plugin as the source in `blueferry
phone-status` and `blueferry doctor`.

## How it reads

While an iPhone is linked, every *interval* minutes (default 5) the plugin
makes **one** attempt, off its main loop, with short timeouts (6 s per step
over the cable, 15 s over the Wi-Fi, where single steps took 0.4 to 3.8 s
and once more than 6 s on a real iPhone): over the cable if usbmuxd lists
the linked iPhone, otherwise at the addresses Avahi found for it
(`_apple-mobdev2._tcp`, at most two). A failed attempt changes nothing on
screen and is retried at the next interval. When the iPhone appears in the
Wi-Fi, it is asked again within about 20 seconds instead of at the next
interval.

One attempt is: a lockdown session with the stored record, the check that
the phone's `UniqueDeviceID` is the linked one, over the Wi-Fi the
heartbeat (without it the iPhone closes a Wi-Fi host's connections), and
one `GetValue` of the battery domain. Of its answer the plugin keeps
`BatteryIsCharging`, `ExternalConnected`, `FullyCharged` and the level
`BatteryCurrentCapacity`; anything else is dropped at once.

TLS: the pair record is a private PKI made when the iPhone was trusted, its
certificates often SHA-1 signed and without a hostname, so the usual chain
check is off. Instead the public key of the certificate the iPhone presents
(for the session and for each service) is compared with the device
certificate in the record; anything else ends the connection. Validity
dates and the signature of the record's certificates are not checked (the
record is the trust anchor). The host key reaches OpenSSL through an
in-memory file (`memfd`); only without that through a 0600 file in a 0700
directory that is removed at once.

While an iPhone is linked the plugin keeps running, so that changes reach
the clients. Without a link it exits after 10 minutes like other plugins;
`GetCharging` calls from other tools do not keep it running then. Disabled
in BlueFerry, it asks the iPhone nothing, even if another tool starts it
over D-Bus.

## Check it once

```sh
blueferry-iphone-charging probe --via usb     # iPhone on the cable
blueferry-iphone-charging probe --via wifi    # cable out, same Wi-Fi, iPhone awake
blueferry-iphone-charging status              # the link and, if it runs, the card line
```

`probe` prints only the transport, whether the iPhone answered, the three
flags, the level ("Level: 82 %", or "unknown") and the state. `status`
prints the settings (with "Battery to BlueFerry: on"), the card line and,
when the plugin has one, "Level: 82 %". No ids, addresses or names.

## Undo

```sh
blueferry-iphone-charging unlink              # or the settings button "Unlink iPhone"
```

deletes the stored copy and, if `link` switched on Wi-Fi connections and
the iPhone is on the cable, switches them off again. Off the cable they
stay on (the deleted copy can no longer use them). The iPhone still trusts
this computer afterwards, because usbmuxd keeps its own record; to
withdraw that trust: on the iPhone, Settings > General > Transfer or Reset
iPhone > Reset > Reset Location & Privacy.

## Limits

- **A sleeping iPhone.** A locked iPhone on battery stopped answering in
  the Wi-Fi after some minutes (seen with other tools while building
  blueferry-plugin-watch). Whether it stays reachable while it is on a
  charger is **not known yet**. Until then expect "not reachable" for a
  locked iPhone away from the cable.
- **Same Wi-Fi only**, with Wi-Fi connections for trusted computers on and
  avahi-daemon running. An iPhone with a private Wi-Fi address on an iOS
  without `authTag` is not found in the Wi-Fi; the cable still works.
- **Minutes, not seconds.** The state is a reading every few minutes (at
  most every 2 minutes, also while BlueFerry takes the battery, plus about
  20 s after the iPhone appears in the Wi-Fi). Plugging in or out shows up at the next answer. For the cable
  BlueFerry's core feature (#465) is quicker.
- One linked iPhone, chosen by `link`, not by BlueFerry's pairing (see
  "Which iPhone counts").

## Privacy and security

- **The stored link is a credential.**
  `~/.local/share/blueferry/plugins/io.weirdware.blueferry.iphonecharging/iphone-link.plist`
  (`$XDG_DATA_HOME` respected) holds the iPhone's UDID, whether `link`
  switched on Wi-Fi connections, and of the pair record only what a session
  needs: HostID, SystemBUID, the host certificate **and its private key**,
  the iPhone's device certificate and its Wi-Fi MAC address. The record's
  root private key and escrow bag are not copied. Whoever has this file can
  open a lockdown session with your iPhone as this computer, over the cable
  and, with Wi-Fi connections on, in the same network. Keep it out of
  backups you share. The file is 0600 in a 0700 directory, written
  atomically, and refused when it or its directory is a symlink, belongs to
  someone else or is readable by others. `unlink` deletes it. (usbmuxd
  keeps the same record, readable by root only, in `/var/lib/lockdown/`.)
- The settings are in
  `~/.config/blueferry/plugins/io.weirdware.blueferry.iphonecharging/config.json`.
- No UDID, serial number, Bluetooth, Wi-Fi or IP address, device name or
  anything of the pair record reaches the log, the card, the D-Bus replies,
  `status` or `probe`. Log lines carry states, outcome codes and counts
  only; the battery level is shown on the card and in the replies. The
  tests check this for the log and every reply.
- The plugin asks the iPhone for its identity and its battery domain only;
  the one setting it ever changes is the iPhone's "Wi-Fi connections", and
  only when you ask for it.
- Avahi calls are asynchronous and the read runs on a worker thread:
  nothing blocks the plugin's main loop.
- The D-Bus interface and `GetPhoneBattery` check the caller's Unix user
  like every plugin method (BlueFerry's SDK), and are rate-limited. The
  battery reply carries the level and two flags only.

## What is verified on hardware, and what with fakes only

Run against a real iPhone (iPhone 15 with iOS 27.3, 2026-12-16), from a
checkout:

- `blueferry-iphone-charging link` with the iPhone on the cable stored the
  link; Wi-Fi connections were already on.
- `probe --via usb` and, with the cable still in, `probe --via wifi` both
  answered "Charging: yes, External power: yes, Fully charged: no, State:
  charging". So the read of the whole battery domain (`GetValue` with a
  domain and no key) works as the fake answers it.
- After `setup` BlueFerry listed the plugin; `blueferry cards` showed
  "iPhone — waiting for the iPhone's first answer" and some seconds later
  "iPhone — charging"; `status` reported the same from the running plugin.

The lockdown, usbmuxd and mDNS client is the one of blueferry-plugin-watch
0.2.1 (same author), which also ran against that iPhone with the cable
unplugged: three of three reads over Wi-Fi alone, single steps of 0.4 to
3.8 s.

That run was version 0.1.0, which dropped the level. The iPhone sent
`BatteryCurrentCapacity` as a whole number (86 while holding its charge),
so 0.2.0 shows the level from the same answer.

Version 0.2.0 on the same iPhone the same day: `probe --via usb` and
`probe --via wifi` printed "Level: 93 %" with "State: charging", and the
card in `blueferry cards` and `status` showed "93 % · charging".

Version 0.3.0 against a BlueFerry build that has the proposed capability
(same iPhone, 2026-12-16, off the cable, read over Wi-Fi): `blueferry
phone-status` went from "about 100 %" (hands-free steps) to "Battery:
100 %" with the plugin named as the source, about a minute after the
plugin started. The iPhone answered "fully charged" at 100 % off the
charger; the plugin now reports `full` only with external power.

With fakes only so far: "fully charged", "plugged in, not charging" and
"not plugged in" as this plugin shows them (the iPhone was seen reporting
external power without charging at 86 %, with other tools), the ageing to
"not reachable", a read over Wi-Fi with the cable unplugged by this plugin,
an iPhone on a charger that is locked and idle (a locked iPhone on battery
stopped answering in the Wi-Fi after some minutes), wireless charging, the
card as drawn in a BlueFerry window, and `unlink` switching Wi-Fi
connections off. See "Check it once".

The `battery` capability (0.3.0) is tested with fakes only: the reply is
checked against the proposed contract, and that the released manifest
parser (plugin API 1.6) keeps the card and drops `battery`. It has not run
against a BlueFerry with the capability, nor on a real bus.

## D-Bus interface for other tools

On the plugin's own bus name (D-Bus activated, only callable by your user):

- bus name `io.weirdware.BlueFerry.Plugin.io.weirdware.blueferry.iphonecharging`
- object `/io/weirdware/BlueFerry/Plugin`
- interface `io.github.joshii_h.BlueFerryCharging1`
  - `GetCharging() → s`: JSON, answered from memory at once
  - `Changed()`: content-free signal, call `GetCharging` again

```json
{"version": 1, "linked": true, "state": "plugged", "charging": false,
 "full": false, "external": true, "percent": 82, "age_seconds": 120,
 "transport": "wifi"}
```

`state` is `charging`, `full`, `plugged`, `unplugged`, `waiting` (linked,
no answer yet), `unreachable` (no answer for three intervals),
`unlinked`, `broken` (the link file is unusable), `disabled` or
`starting`. `charging`, `full` and `external` are the iPhone's flags
(`null` when it did not send one, and always `null` unless one of the four
reading states is shown). `percent` is the battery level, a whole number
from 0 to 100 (since 0.2.0; `null` when the iPhone sent none or an odd
value, and under the same rule as the flags; the setting **Show the battery
level on the card** does not affect it). `age_seconds` is how old the last
answer is (`null` without one), `transport` how it came (`usb`, `wifi`, `null`).
Later versions only add keys. For BlueFerry itself the plugin also
answers `GetPhoneBattery` on `io.weirdware.BlueFerry.Plugin1` (see
[The battery in BlueFerry's own display](#the-battery-in-blueferrys-own-display)).

```sh
busctl --user call io.weirdware.BlueFerry.Plugin.io.weirdware.blueferry.iphonecharging \
    /io/weirdware/BlueFerry/Plugin io.github.joshii_h.BlueFerryCharging1 GetCharging
```

## Develop

```sh
python3 -m venv --system-site-packages .venv   # dbus-python, PyGObject from the system
.venv/bin/pip install -e ".[dev]"
.venv/bin/ruff check . && .venv/bin/python -m pytest -q
.venv/bin/blueferry-iphone-charging setup      # activation files for this checkout
```

`blueferry-plugin-api` comes from the `plugin-api` directory of the BlueFerry
repository; the tests use the strict fake host from
[blueferry-plugin-kit](https://github.com/joshii-h/blueferry-plugin-kit).
Avahi is a scripted fake system bus (`tests/fakes.py`) with made-up
addresses. The iPhone and usbmuxd are scripted too (`tests/phone.py`):
lockdownd with its battery domain and the heartbeat over local socket
pairs, with real TLS using the throwaway certificates in `tests/data`
(made for the tests, they protect nothing). No test reaches usbmuxd, a
phone, the network or a real bus. The tests also check that no id,
address, name or anything of the pair record reaches a reply or the log.

## Acknowledgements

The lockdown and usbmuxd exchange (message and key names, byte layouts, the
order of the steps, the mDNS `authTag`) was learned from the documentation
and sources of [pymobiledevice3](https://github.com/doronz88/pymobiledevice3)
and from [libimobiledevice / usbmuxd](https://libimobiledevice.org). They
informed this independent implementation, first written for
blueferry-plugin-watch; no code was taken from them.

## License

GPL-2.0-or-later, like BlueFerry. See `LICENSE`.

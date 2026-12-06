# PN532 / MIFARE card toolkit (native macOS app)

Read, crack, back up and clone 13.56 MHz MIFARE Classic access cards with a $5 PN532
module and a $1 USB-TTL adapter. Native window, double-click to run, no third-party
driver install.

[中文](README.md) · [Wiring](docs/hardware.md) · [Drivers](docs/macos-driver.md) ·
[How it works](docs/how-it-works.md) · [Troubleshooting](docs/troubleshooting.md)

![UI](docs/screenshot.png)

## What it does

- Identify cards (UID / ATQA / SAK) and say up front whether the card is workable
- Crack keys: default key set, then nested attack; handles mixed-key cards
  (factory keys on the first sectors, vendor keys later)
- Per-sector Key A / Key B / auth status, plus a hex block viewer
- Write a dump to a **CUID/FUID magic card** (including block 0 / UID), then read back and diff
- One file per dump: `.mfd` / `.dump` (raw 1024/4096-byte image, works with mfoc and nfc-mifare-classic).
  No key sidecar — mfoc / nfckeys write the recovered KeyA/KeyB back into the sector trailers, and
  UID / ATQA / SAK already live in block 0
- File dialogs remember the folder you picked last time
- Ships as `~/Applications/<name>.app`: native WKWebView window + local Python backend

## Hardware

| Part | Note |
|---|---|
| PN532 V3 module (red board) | 13.56 MHz, onboard antenna; DIP switches to HSU (both OFF) |
| USB-TTL adapter | PL2303 / CH340 / CP2102 / FTDI — **FTDI is the most reliable** |
| 4 jumper wires | VCC / GND / TX / RX, TX–RX crossed |
| CUID magic card (optional) | Required for cloning; a plain blank M1 cannot write block 0 |

```
Mac --USB--> USB-TTL (PL2303) --VCC/GND/TX/RX--> PN532 red board --> 13.56 MHz coil
                                TX <-> RX crossed
```

Two traps worth knowing before you wire: the red board silkscreens UART as
`SDA = TX` / `SCL = RX` (do not wire it as I²C), and the DIP switches must be in
HSU mode — otherwise the power LED is lit and the UART stays completely mute.

## Quick start (macOS)

```bash
git clone https://github.com/chenweiask/pn532-mifare-toolkit.git
cd pn532-mifare-toolkit

bash scripts/install_deps.sh      # brew: libnfc + mfcuk, build mfoc / nfckeys into bin/
python3 tools/probe.py            # expect "PN532 v1.6 (IC 0x32)" + card UID
python3 app.py                    # opens the UI in your browser
bash scripts/build_app.sh         # or package it as a double-clickable .app
bash scripts/make_dmg.sh          # or build a shareable .dmg (see below)
```

`install_deps.sh` does four things: installs `libnfc` and `mfcuk`, builds `mfoc` from
source (Homebrew does not package it), and builds `nfckeys` (known-key read / write /
format). Manual equivalent:

```bash
brew install libnfc mfcuk
bash scripts/build_mfoc.sh && bash scripts/build_nfckeys.sh
```

## Packaging (DMG)

`bash scripts/make_dmg.sh` produces `dist/<name>-<version>-<arch>.dmg`; drag the app into
`/Applications` and double-click. If you don't want to build it yourself, grab the DMG
(Apple Silicon) from [Releases](https://github.com/chenweiask/pn532-mifare-toolkit/releases).
Unlike `build_app.sh` (a thin shell that runs `app.py`
from the checkout, so it breaks when moved), the DMG is self-contained:

- `Contents/Resources/app/` — `app.py`, `pn532.py`, `static/index.html` (stdlib only)
- `Contents/Resources/bin/` — `mfoc`, `nfckeys`
- `Contents/Resources/lib/` — `libnfc` and `libusb` dylibs with their install names
  rewritten to `@executable_path/../lib` / `@loader_path`, so the target Mac needs
  **no Homebrew and no libnfc**
- Data (`dumps/`, `tmp/`, `.port`, `.uistate.json`, `server.log`) goes to
  `~/Library/Application Support/<name>/`, never into the bundle — so it even runs
  straight from a read-only DMG

Before writing the DMG the script verifies itself: no leftover `/opt/homebrew` paths,
`mfoc --help` actually runs, the backend is started once and pinged, and the backend is
confirmed to resolve the bundled `mfoc` / `nfckeys` (`app.py` sits in `Resources/app/`
while the binaries are in `Resources/bin/` — a wrong path there makes every read fail
with "mfoc not found"). Any failure aborts the build.

```bash
APP_NAME="Card Tool" bash scripts/make_dmg.sh          # rename
APP_VERSION=1.2.0 bash scripts/make_dmg.sh             # set version
DMG_NAME=card-tool-1.2.0.dmg bash scripts/make_dmg.sh  # only rename the dmg
```

Release assets use ASCII names (GitHub strips non-ASCII): `pn532-mifare-toolkit-<version>-arm64.dmg`.

Pushing a `v*` tag triggers `.github/workflows/release.yml`: it builds one DMG on
macos-latest (Apple Silicon) and attaches it to the GitHub Release. `Actions → release →
Run workflow` builds the DMG as an artifact without publishing a release. On an Intel Mac,
`bash scripts/make_dmg.sh` already produces an x86_64 build.

**Signing**: ad-hoc by default (`codesign -s -`). Fine on the machine that built it, but a copy
downloaded from the internet is blocked by Gatekeeper on first launch with the dialog
"Apple could not verify…" and **only two buttons: "Done" and "Move to Trash"**. That is just a
missing notarization, not malware. Since macOS 15 there is no "right-click → Open" workaround
any more, so use System Settings:

1. Click "Done" (never "Move to Trash")
2. System Settings → Privacy & Security → scroll down to "Security"
3. It says `"…" was blocked…` → click **Open Anyway**, authenticate
4. Double-click the app again and confirm "Open" — it won't ask again

Or just drop the quarantine flag (same effect):

```bash
xattr -dr com.apple.quarantine "/Applications/门禁卡工具.app"
```

Alternative: don't use a browser to download — browsers tag downloads with
`com.apple.quarantine`, `curl` does not: `curl -LO <direct dmg url>`, mount, drag to
Applications, and it opens with no prompt at all. (The DMG also ships a 「首次打开说明.txt」
with these steps.)

For a completely clean download you need a paid Developer ID certificate plus notarization:

```bash
CODESIGN_ID="Developer ID Application: Your Name (TEAMID)" \
NOTARY_PROFILE=notary-profile-name bash scripts/make_dmg.sh
```

**Architecture**: `mfoc`/`libnfc` are built for the machine that packages them (Apple
Silicon → arm64). For Intel Macs, run the same script on an Intel Mac (or with
`arch -x86_64` and an Intel Homebrew prefix).

**Licensing**: this repo is MIT, but the bundled `mfoc` is GPL-2.0 and `libnfc` is
LGPL-2.1. Fine for personal or internal use; if you publish the DMG, ship the mfoc
sources (or a written offer) as the GPL requires — the upstream URL is in
`scripts/build_mfoc.sh`.

## Usage

1. Plug in the reader, open the app — the header shows the firmware version.
2. Lay the card flat on the coil, hit Scan; confirm UID/SAK before anything else.
3. "Read & crack": default keys first, then nested attack; live progress and log.
   mfcuk (DarkSide) only runs when nothing else got in, and it is **off by default**
   because it tends to spin in `NP_ACTIVATE_FIELD` on PN532 HSU — enable it with
   `NFC_ALLOW_MFCUK=1 python3 app.py` (or `launchctl setenv NFC_ALLOW_MFCUK 1` before
   opening the .app).
4. Pick a sector to inspect blocks in the hex viewer.
5. Clone: put a CUID magic card on the coil, select a dump, write. The card is read
   back and diffed block by block afterwards.

Dumps live in `dumps/` (one file each), temporary reads in `tmp/`. The file dialogs
reopen in the folder you used last time.

## Platform

macOS 14+ on Apple Silicon or Intel. The `.app` shell is a native WKWebView window;
the only host requirement is the system Python 3 plus Xcode Command Line Tools (the DMG
bundles libnfc/mfoc, but uses the system Python 3 — if the CLT is missing the launcher
says so and kicks off the installer).

## Android / iOS?

No, and not planned. The blocker is not the UI (`static/index.html` drops into a WebView
as-is) but device access:

- A non-root Android app cannot open `/dev/ttyUSBx`; USB-TTL has to go through
  `usb-serial-for-android`, so libnfc's `pn532_uart` (termios) is unusable. `mfoc` would either
  need an NDK rebuild plus a USB-fd backend for libnfc, or a from-scratch reimplementation of its
  Crypto1 auth/attack layer — the path that already burned this project once (see below).
- Using the phone's own NFC (`android.nfc.tech.MifareClassic`) removes the dongle, but plenty of
  phones ship NFC chipsets without MIFARE Classic, and nested / darkside attacks have to infer keys
  from auth timeouts — slower than mfoc and device-dependent.
- Both routes mean rewriting the device layer *and* the business layer: ~5–8 weeks for the dongle
  route, ~4–6 weeks for the phone-NFC route (plus per-device testing), far above the upkeep of the
  current macOS build.

For reading / writing / formatting a card whose keys are **already known**, the open-source
MIFARE Classic Tool (MCT) on Android does the job without root; coming back to this tool on a Mac
is still the cheapest way to crack a card with unknown keys.

## Tested configuration and compatibility

**Only one combination has been tested on real hardware**: PN532 V3 red board + a clone
PL2303 USB-TTL adapter. Everything else below is "should work" inferred from the protocol
and device naming — not verified.

| Case | Status |
|---|---|
| CH340 / CP2102 / FTDI adapter | ⚠️ untested (node patterns are already covered) |
| PN532 v1.5 or clone firmware | ⚠️ untested (no firmware version check) |
| DIP switches not in HSU, or board preset to I2C / 9600 | ❌ will not work |

The device node is re-discovered by globbing `/dev/cu.*` before every operation, and child
processes (mfoc / nfckeys, plus mfcuk when `NFC_ALLOW_MFCUK=1`) inherit the current node via
`LIBNFC_DEFAULT_DEVICE`, so replugging or swapping boards needs no reconfiguration. Set
`NFC_DEVICE` when more than one adapter is plugged in.

## Driver: nothing to install

macOS ships `com.apple.DriverKit-AppleUSBPLCOM`, a user-space DriverKit driver for PL2303
that also binds clone chips. Use `/dev/cu.*` (not `/dev/tty.*`), and never hardcode the
node name — it changes after a replug, which is why the tool re-globs the device before
every operation. Do **not** install the App Store "PL2303 Serial" package on a recent
macOS.

## Why a hand-written driver

`pn532.py` speaks the PN532 HSU frame protocol over the serial port with nothing but the
Python standard library, and only does the light work: firmware probe, card polling,
card identification. Authentication, block reads and writes go through libnfc + mfoc,
because PN532's `InDataExchange` silently fails at MIFARE auth on these modules — a
hand-rolled Crypto1 layer looks correct and never works. The two traps that cost real
time (HSU wakeup must share the same `write()` as the first command; SAMConfiguration
must precede any card command) are documented in [docs/how-it-works.md](docs/how-it-works.md).

## Limits

| Card | Result |
|---|---|
| MIFARE Classic 1K (SAK 0x08) / 4K (0x18) | read, crack, clone |
| Ultralight / NTAG (SAK 0x00) | no Crypto1, out of scope |
| CPU card / bank card (SAK 0x20) | PN532 cannot open it; not possible |
| 125 kHz ID card (EM4100/T5577) | wrong frequency, invisible to PN532 |

Some door controllers match on UID, so a plain blank M1 with correct data still will not
open the door — that needs a CUID/FUID magic card with block 0 writable.

## Legal

Use this only on cards you own or are authorised to manage. Cloning someone else's
access card, or attacking a system you do not administer, is illegal in most
jurisdictions. No real card data, keys or dumps are included in this repository.

## Credits

[libnfc](https://github.com/nfc-tools/libnfc), [mfoc](https://github.com/nfc-tools/mfoc),
[mfcuk](https://github.com/nfc-tools/mfcuk). MIT licensed.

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
- Keys are parsed out of mfoc's output into a `.json` sidecar — MIFARE never returns them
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

bash scripts/install_deps.sh      # brew: libnfc + mfcuk, build mfoc into bin/
python3 tools/probe.py            # expect "PN532 v1.6 (IC 0x32)" + card UID
python3 app.py                    # opens the UI in your browser
bash scripts/build_app.sh         # or package it as a double-clickable .app
```

Manual equivalent: `brew install libnfc mfcuk && bash scripts/build_mfoc.sh`
(mfoc is not packaged by Homebrew).

## Usage

1. Plug in the reader, open the app — the header shows the firmware version.
2. Lay the card flat on the coil, hit Scan; confirm UID/SAK before anything else.
3. "Read & crack": default keys first, then nested attack; live progress and log.
4. Pick a sector to inspect blocks in the hex viewer.
5. Clone: put a CUID magic card on the coil, select a dump, write. The card is read
   back and diffed block by block afterwards.

Dumps and key sidecars live in `dumps/`, temporary reads in `tmp/`.

## Platform

macOS 14+ on Apple Silicon or Intel. The `.app` shell is a native WKWebView window;
the only host requirement is the system Python 3 plus Xcode Command Line Tools.

## Tested configuration and compatibility

**Only one combination has been tested on real hardware**: PN532 V3 red board + a clone
PL2303 USB-TTL adapter + an Apple Silicon Mac. Everything else below is "should work"
inferred from the protocol and device naming — not verified.

| Case | Status |
|---|---|
| Different USB port, node renamed after replug, through a hub | ✅ tested |
| Another PN532 + PL2303 of the same type, same Mac | ⚠️ untested, expected to work |
| Another Mac (Apple Silicon or Intel) | ⚠️ untested (rerun `install_deps.sh` and `build_app.sh`) |
| CH340 / CP2102 / FTDI adapter | ⚠️ untested (node patterns are already covered) |
| PN532 v1.5 or clone firmware | ⚠️ untested (no firmware version check) |
| DIP switches not in HSU, or board preset to I2C / 9600 | ❌ will not work |

The device node is re-discovered by globbing `/dev/cu.*` before every operation, and child
processes (mfoc / mfcuk / nfc-list) inherit the current node via `LIBNFC_DEFAULT_DEVICE`,
so a new port or a new machine does not break the tool. Set `NFC_DEVICE` when more than one
adapter is plugged in.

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

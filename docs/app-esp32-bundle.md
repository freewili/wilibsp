# One UF2 for both halves of a DISPLAY + ESP32 app

An app with a half on the ESP32-C5 can carry that half inside its own `.uf2`.
The file in `/apps` is then the whole app: the DISPLAY image, followed by the
ESP32 app image.

**Status: needs firmware that is not released yet.** The stock firmware
released so far ignores the ESP32 half: a bundled UF2 launches exactly like
the same app without one and the ESP32 keeps the firmware it has. A
development build of the MAIN and ESP32 firmware reads the bundle and starts
the ESP32 half automatically; the whole path was run on hardware against that
build on 2026-11-29
([findings](superpowers/findings/2026-11-29-esp32-bundle-e2e.md)). Until a
release carries it, treat "Device behaviour" below as what that development
build does, not as what a customer's unit does.

## Making one

Write the ESP32 half with the `esp32/` package of the
[OneWili repository](https://github.com/freewili/onewili) (an ESP-IDF
component and a complete example that pairs with `apps/dualcpu`), build it
with ESP-IDF, then name its build folder (the one holding
`flasher_args.json`) or its app `.bin` when building the DISPLAY half. Either
in the app's `CMakeLists.txt`:

```cmake
fw2_display_app(dualcpu
    VERSION 002
    DESCRIPTION "..."
    ESP32_APP "${CMAKE_CURRENT_LIST_DIR}/../../esp/build")
```

or, since that path usually differs from machine to machine, as a cache
variable named after the target, with nothing in the `CMakeLists.txt`:

```bash
cmake -B build -DFW2_ESP32_APP_dualcpu=path/to/esp-idf-build
fw build dualcpu
fw install-app build/apps/dualcpu/dualcpu.uf2
```

The build then bundles the ESP32 image into the UF2 after linking and checks
the result. With neither set the UF2 is the DISPLAY half alone, as before. A
path that is not an ESP-IDF build folder or app image fails the build.

The same step by hand, for a UF2 that already exists:

```bash
fw bundle-esp32 build/apps/dualcpu/dualcpu.uf2 path/to/esp-idf-build
```

The UF2 is rewritten in place unless `-o OUT.uf2` is given. Running it again
replaces the ESP32 half.

Only the app image is carried. The ESP32's bootloader and partition table are
not part of an app and are never included.

```bash
fw bundle-info build/apps/dualcpu/dualcpu.uf2              # what it carries
fw bundle-info build/apps/dualcpu/dualcpu.uf2 --extract out  # app.bin + manifest.json
```

`fw bundle-esp32` refuses:

- a UF2 that is not a valid DISPLAY app (the `fw install-app` rules);
- a file that is not an ESP-IDF **app** image, which catches the bootloader
  and the partition table from the same build folder;
- an image larger than 3,080,192 bytes (`0x2F0000`), one app slot of the
  partition layout below. `--max-size BYTES` changes the limit and
  `--max-size 0` removes it.

`fw install-app` verifies the ESP32 half of every UF2 it is given and refuses
a damaged one before it touches the device.

## Size

The ESP32 image travels in 448-byte pieces, one per 512-byte UF2 block, so it
adds about 1.14 times its own size. A 1.5 MiB image adds 1.71 MiB to the UF2.

## File format

A UF2 is a sequence of 512-byte blocks. The DISPLAY image's blocks are
unchanged except for their block counters. The ESP32 half follows them in
blocks that use the UF2 specification's *file container* form and also set the
*not main flash* flag:

| Offset | Field | Value in an appended block |
| --- | --- | --- |
| 0, 4 | start magics | `0x0A324655`, `0x9E5D5157` |
| 8 | flags | `0x00001001` (not main flash, file container) |
| 12 | target address | byte offset of this piece within its file |
| 16 | payload size | bytes of file data in this block (448, less in a file's last block) |
| 20 | block number | continues from the DISPLAY image's last block |
| 24 | total blocks | block count of the whole file |
| 28 | file size | total size of the file this piece belongs to |
| 32 | data | the file data, then the file name and a NUL |
| 508 | end magic | `0x0AB16F30` |

Rules a reader can rely on, all enforced by the packer and by the host
readers:

- Appended blocks come last. No DISPLAY image block follows one.
- **Every** block of the file, DISPLAY blocks included, carries the same total
  and its own position as block number. Tools that compare the declared count
  with the file see one consistent file.
- Two files are carried, each in one unbroken run of blocks in ascending
  offset order with no gaps: `esp32/manifest.json`, then `esp32/app.bin`.
- File names are printable ASCII without spaces.

A loader that honours the not-main-flash flag stages the same bytes from a
bundled UF2 as from the plain one. MAIN's Run App path does: bundled UF2s
launched normally in the hardware run.

### `esp32/manifest.json`

Compact JSON, ASCII, at most 2,048 bytes:

```json
{"app":{"crc32":"1c291ca3","file":"esp32/app.bin","sha256":"a9ce...","size":1572864},
 "chip":"esp32c5","chip_id":23,"format":1,"idf":"v5.5.1",
 "name":"dualcpu_esp","processor":"esp32","version":"1.2.3"}
```

| Key | Meaning |
| --- | --- |
| `format` | `1`. A reader must refuse a format it does not know. |
| `processor` | `"esp32"`. |
| `chip_id` | The chip identifier from the image header (bytes 12-13). A flasher should compare it with the chip it is about to write. |
| `chip` | The chip name from the ESP-IDF build folder, for example `"esp32c5"`. Absent when a bare `.bin` was bundled. |
| `name`, `version`, `idf` | Project name, version and ESP-IDF version from the image's app description. |
| `app.file` | `"esp32/app.bin"`. |
| `app.size` | Image size in bytes. |
| `app.sha256`, `app.crc32` | Hashes of the whole image, lowercase hex. The SHA-256 identifies the image: a device that records the hash it last wrote can skip writing the same image again. |

### `esp32/app.bin`

The ESP-IDF app image, byte for byte as the build produced it. An app image
can be written to any app partition, so the file carries no flash offset.

## Device behaviour

What the development firmware does with a bundled UF2. See the status note at
the top: no released firmware does this yet.

The ESP32-C5 has 8 MB of flash. Its stock firmware stays in a partition that
is never rewritten, and two more app slots hold custom images. The bootloader
starts whichever image a small boot-selection partition names, and the stock
firmware when it names none:

| Partition | Offset | Size | |
| --- | --- | --- | --- |
| settings | `0x009000` | 24 KB | unchanged from released units |
| radio calibration | `0x00F000` | 4 KB | unchanged |
| stock firmware | `0x010000` | 2 MB | unchanged, never rewritten |
| stock file storage | `0x210000` | 16 KB | unchanged |
| boot selection | `0x214000` | 8 KB | new |
| custom-app settings | `0x216000` | 24 KB | new, separate from the stock settings |
| custom app slot A | `0x220000` | `0x2F0000` (2.94 MB) | new |
| custom app slot B | `0x510000` | `0x2F0000` (2.94 MB) | new |

When MAIN launches an app (the Apps browser, or the Run App command):

1. It starts the DISPLAY half as usual. An app with no ESP32 half goes no
   further; the ESP32 is not powered or asked anything.
2. It reads the manifest and asks the ESP32 to hash each custom slot over the
   image's length.
3. If a slot already holds exactly that image, MAIN tells the ESP32 to restart
   into it. Otherwise it writes `esp32/app.bin` to a slot first, checks the
   slot's SHA-256 against the manifest, and then restarts the ESP32 into it.
   An empty slot is used before one holding another app.
4. When the stock DISPLAY firmware starts again, which is how every app ends
   (HOME hold, a display reset, a MAIN restart), MAIN returns the ESP32 to the
   stock firmware. It asks the running image first and, if that does not
   answer, erases the boot selection itself.

Measured on one unit with a 1.79 MB image:

| | |
| --- | --- |
| DISPLAY half running after Run App | 2.7 s |
| ESP32 half restarting, image already in a slot | 0.5 s after the DISPLAY half |
| ESP32 half restarting, image written first | 55 s after the DISPLAY half |
| ESP32 back on stock after the app ends | under 1 s |

So the first launch of an app, or of a new build of it, takes about a minute
before the ESP32 half answers, and later launches do not. The DISPLAY half is
running throughout and sees a silent ESP32 until then.

An app still follows the rules in "The ESP32-C5 and peer streams" in
`AGENTS.md`: hold power zone 5 up, set ESP32 Mode, and treat a silent ESP32 as
a normal condition.

Not covered by the hardware run:

- The launch path in which the DISPLAY loads the UF2 itself. It needs DISPLAY
  firmware from the same development build, and the run used a released
  DISPLAY. MAIN gets no result from that load, so it starts the ESP32 half on
  the request; if the load fails, the ESP32 half stays up until the next
  launch or display restart.
- Units that have not taken the new ESP32 partition table. Their ESP32
  firmware does not answer the slot query, and MAIN gives up without touching
  the ESP32.

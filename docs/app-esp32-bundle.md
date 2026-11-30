# One UF2 for both halves of a DISPLAY + ESP32 app

An app with a half on the ESP32-C5 can carry that half inside its own `.uf2`.
The file in `/apps` is then the whole app: the DISPLAY image, followed by the
ESP32 app image.

**Status: host tooling only.** `fw bundle-esp32` writes the file, and
`fw bundle-info`, `fw install-app` and the build's UF2 check read and verify
it. No device firmware reads the ESP32 half yet, so a bundled UF2 launches
exactly like the same app without one and the ESP32 keeps whatever firmware it
already has. Everything under "Intended device behaviour" is design intent,
not a result. Nothing here has been run on hardware.

## Making one

Build the DISPLAY half as usual and the ESP32 half with ESP-IDF, then:

```bash
fw build dualcpu
fw bundle-esp32 build/apps/dualcpu/dualcpu.uf2 path/to/esp-idf-build
fw install-app build/apps/dualcpu/dualcpu.uf2
```

The second argument is an ESP-IDF build folder (the one holding
`flasher_args.json`; the app image it names is used) or the app `.bin` itself.
The UF2 is rewritten in place unless `-o OUT.uf2` is given. Running it again
replaces the ESP32 half, so it is safe to repeat after either half is rebuilt.
A rebuild of the DISPLAY half writes a fresh UF2 without an ESP32 half; bundle
again afterwards.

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
  proposed partition layout below. `--max-size BYTES` changes the limit and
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
bundled UF2 as from the plain one. Whether every launch path of the stock
firmware skips flagged blocks has not been tested on hardware with a bundled
file.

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

## Intended device behaviour

Design intent for the firmware side, recorded so both ends are built against
the same picture. None of it exists yet.

The ESP32-C5 has 8 MB of flash and its stock partition layout uses about
2.1 MB of it.
The stock firmware would stay where it is, in a partition that is never
rewritten, and custom app images would go in two new app slots. The
bootloader chooses which image to start from a small boot-selection
partition on every reset:

| Partition | Offset | Size | |
| --- | --- | --- | --- |
| settings | `0x009000` | 24 KB | as today |
| radio calibration | `0x00F000` | 4 KB | as today |
| stock firmware | `0x010000` | 2 MB | as today, never rewritten |
| stock file storage | `0x210000` | 16 KB | as today |
| boot selection | `0x214000` | 8 KB | new |
| custom-app settings | `0x216000` | 24 KB | new, separate from the stock settings |
| custom app slot A | `0x220000` | `0x2F0000` (2.94 MB) | new |
| custom app slot B | `0x510000` | `0x2F0000` (2.94 MB) | new |

On launching a bundled app, MAIN would:

1. read the manifest and compare `app.sha256` with the hash it recorded for
   each slot;
2. write `esp32/app.bin` to a slot only when no slot already holds that image
   (tens of seconds, once per image);
3. select that slot and reset the ESP32, which takes a second or two;
4. on leaving the app, clear the boot selection and reset the ESP32 again so
   it returns to the stock firmware. This step must not depend on the custom
   app answering.

An app would still follow the rules in "The ESP32-C5 and peer streams" in
`AGENTS.md`: hold power zone 5 up, set ESP32 Mode, and treat a silent ESP32 as
a normal condition. On firmware that does not read the bundle, the ESP32 half
never arrives and the DISPLAY half sees exactly that: no answer.

Open points for whoever builds the firmware side:

- Whether the stock file-storage partition really sits at `0x210000` on
  shipped units. The table assumes it directly follows the stock firmware.
- Whether every launch path skips not-main-flash blocks, and whether any
  progress display counts blocks from the header (the total now includes the
  ESP32 half).
- Launch time: the whole file is read at launch, so a bundled UF2 takes longer
  to open than its DISPLAY half alone. Not measured.

"""Carry an ESP32 app image inside a DISPLAY app UF2.

An app with an ESP32 half ships as one file: the DISPLAY image in ordinary UF2
blocks, followed by the ESP32 app image in UF2 *file-container* blocks. Every
appended block also sets the "not main flash" flag, which tells a UF2 loader
the block is not part of the image it is loading. The format is specified in
docs/app-esp32-bundle.md; this module is the reference packer and reader.

Appended block layout (the UF2 specification's file container):

    flags        0x00001001   NOT_MAIN_FLASH | FILE_CONTAINER
    targetAddr   byte offset of this chunk within its file
    payloadSize  bytes of file data in this block
    blockNo      continues the DISPLAY image's numbering
    numBlocks    total blocks in the whole file (rewritten in every block)
    word 7       total size of the file this chunk belongs to
    data         payloadSize file bytes, then the NUL-terminated file name

Two files are carried, manifest first:

    esp32/manifest.json   what the image is, its size and its hashes
    esp32/app.bin         the ESP-IDF app image, unmodified
"""
import hashlib
import json
import pathlib
import struct
import zlib

from make_app_uf2 import UF2_MAGIC0, UF2_MAGIC1, UF2_MAGIC_END

UF2_FLAG_NOT_MAIN_FLASH = 0x00000001
UF2_FLAG_FILE_CONTAINER = 0x00001000
BUNDLE_FLAGS = UF2_FLAG_NOT_MAIN_FLASH | UF2_FLAG_FILE_CONTAINER
UF2_DATA_BYTES = 476
CHUNK_BYTES = 448              # leaves 28 bytes for the name and its NUL

MANIFEST_NAME = "esp32/manifest.json"
APP_NAME = "esp32/app.bin"
MANIFEST_FORMAT = 1
MANIFEST_MAX_BYTES = 2048      # small enough to parse from one static buffer

# The largest image the packer accepts by default: one app slot of the proposed
# two-slot ESP32 partition layout (docs/app-esp32-bundle.md). The layout is a
# proposal until the ESP32 firmware adopts it; `fw bundle-esp32 --max-size`
# overrides this.
ESP32_APP_SLOT_BYTES = 0x2F0000

ESP_IMAGE_MAGIC = 0xE9
ESP_APP_DESC_OFFSET = 32       # 24-byte image header + 8-byte segment header
ESP_APP_DESC_MAGIC = 0xABCD5432
ESP_APP_DESC_BYTES = 176       # through app_elf_sha256


class BundleError(ValueError):
    pass


def _text(raw):
    return raw.split(b"\0", 1)[0].decode("ascii", "replace")


def describe_esp_image(image):
    """Read the fields of an ESP-IDF app image the manifest records.

    Refuses anything that is not an app image: a bootloader or a partition
    table also lives in an ESP-IDF build folder and would be accepted by a
    check on the first byte alone.
    """
    if len(image) < ESP_APP_DESC_OFFSET + ESP_APP_DESC_BYTES:
        raise BundleError("ESP32 image is too short to be an app image")
    if image[0] != ESP_IMAGE_MAGIC:
        raise BundleError("ESP32 image does not start with the 0xE9 image magic")
    desc = image[ESP_APP_DESC_OFFSET:ESP_APP_DESC_OFFSET + ESP_APP_DESC_BYTES]
    if struct.unpack_from("<I", desc)[0] != ESP_APP_DESC_MAGIC:
        raise BundleError(
            "ESP32 image has no app description: pass the app .bin, not the "
            "bootloader or the partition table")
    return {
        "chip_id": struct.unpack_from("<H", image, 12)[0],
        "version": _text(desc[16:48]),
        "name": _text(desc[48:80]),
        "idf": _text(desc[112:144]),
    }


def find_esp_app(source):
    """(image path, chip name or None) for a .bin file or an ESP-IDF build folder."""
    source = pathlib.Path(source)
    if source.is_file():
        return source, None
    manifest = source / "flasher_args.json"
    if not manifest.is_file():
        raise BundleError(
            f"{source} is neither an app .bin nor an ESP-IDF build folder "
            "(no flasher_args.json)")
    try:
        args = json.loads(manifest.read_text(encoding="utf-8"))
        app = source / args["app"]["file"]
    except (ValueError, KeyError, TypeError) as error:
        raise BundleError(f"{manifest} does not name an app image: {error}") from error
    if not app.is_file():
        raise BundleError(f"{manifest} names {app.name}, which is missing; build first")
    chip = args.get("extra_esptool_args", {}).get("chip")
    return app, chip if isinstance(chip, str) else None


def build_manifest(image, chip=None):
    info = describe_esp_image(image)
    manifest = {
        "format": MANIFEST_FORMAT,
        "processor": "esp32",
        "chip_id": info["chip_id"],
        "name": info["name"],
        "version": info["version"],
        "idf": info["idf"],
        "app": {
            "file": APP_NAME,
            "size": len(image),
            "sha256": hashlib.sha256(image).hexdigest(),
            "crc32": "%08x" % (zlib.crc32(image) & 0xFFFFFFFF),
        },
    }
    if chip:
        manifest["chip"] = chip
    encoded = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("ascii")
    if len(encoded) > MANIFEST_MAX_BYTES:
        raise BundleError("bundle manifest exceeds %d bytes" % MANIFEST_MAX_BYTES)
    return encoded


def _blocks(data):
    if not data or len(data) % 512:
        raise BundleError("UF2 must contain complete 512-byte blocks")
    for index in range(len(data) // 512):
        block = data[index * 512:(index + 1) * 512]
        if (struct.unpack_from("<2I", block) != (UF2_MAGIC0, UF2_MAGIC1)
                or struct.unpack_from("<I", block, 508)[0] != UF2_MAGIC_END):
            raise BundleError(f"UF2 block {index} has invalid magic")
        yield index, block


def _is_bundle_block(block):
    return bool(struct.unpack_from("<I", block, 8)[0] & UF2_FLAG_FILE_CONTAINER)


def strip_bundle(data):
    """The UF2's own blocks, without any file-container blocks."""
    return [block for _index, block in _blocks(data) if not _is_bundle_block(block)]


def _file_blocks(name, content):
    encoded = name.encode("ascii") + b"\0"
    if CHUNK_BYTES + len(encoded) > UF2_DATA_BYTES:
        raise BundleError(f"bundle file name {name!r} is too long")
    for offset in range(0, len(content), CHUNK_BYTES):
        chunk = content[offset:offset + CHUNK_BYTES]
        body = chunk + encoded
        yield (offset, len(chunk), len(content),
               body + bytes(UF2_DATA_BYTES - len(body)))


def pack(uf2, image, chip=None, max_size=ESP32_APP_SLOT_BYTES):
    """Return `uf2` carrying `image` as its ESP32 half.

    A bundle already present is replaced, so packing is repeatable. Every
    block is renumbered: host tools and the device both compare the declared
    block count with the file, and neither accepts two counts in one file.
    """
    if max_size and len(image) > max_size:
        raise BundleError(
            f"ESP32 image is {len(image)} bytes; the limit is {max_size} "
            "(one ESP32 app slot)")
    manifest = build_manifest(image, chip)
    own = strip_bundle(uf2)
    if not own:
        raise BundleError("UF2 has no blocks of its own")
    appended = list(_file_blocks(MANIFEST_NAME, manifest))
    appended += list(_file_blocks(APP_NAME, image))
    total = len(own) + len(appended)
    out = bytearray()
    for number, block in enumerate(own):
        block = bytearray(block)
        struct.pack_into("<2I", block, 20, number, total)
        out += block
    for number, (offset, size, file_size, body) in enumerate(appended, len(own)):
        out += struct.pack("<8I", UF2_MAGIC0, UF2_MAGIC1, BUNDLE_FLAGS, offset,
                           size, number, total, file_size)
        out += body + struct.pack("<I", UF2_MAGIC_END)
    return bytes(out)


def read_files(data):
    """{name: bytes} for the file-container blocks of a UF2, in file order.

    Fails closed on anything a streaming reader could not follow: a container
    block ahead of the image it accompanies, chunks out of order, a gap, or a
    file whose chunks do not add up to its declared size.
    """
    files = {}
    sizes = {}
    current = None
    seen_bundle = False
    for index, block in _blocks(data):
        flags, offset, size = struct.unpack_from("<3I", block, 8)
        if not flags & UF2_FLAG_FILE_CONTAINER:
            if seen_bundle:
                raise BundleError(
                    f"UF2 block {index} follows the bundle; bundle blocks must come last")
            continue
        seen_bundle = True
        if not flags & UF2_FLAG_NOT_MAIN_FLASH:
            raise BundleError(f"bundle block {index} lacks the not-main-flash flag")
        if size == 0 or size >= UF2_DATA_BYTES:
            raise BundleError(f"bundle block {index} has an invalid payload size")
        file_size = struct.unpack_from("<I", block, 28)[0]
        raw_name = block[32 + size:508]
        if b"\0" not in raw_name:
            raise BundleError(f"bundle block {index} has an unterminated file name")
        raw_name = raw_name.split(b"\0", 1)[0]
        if not raw_name or any(byte < 0x21 or byte > 0x7E for byte in raw_name):
            raise BundleError(f"bundle block {index} has an invalid file name")
        name = raw_name.decode("ascii")
        if name != current:
            if name in files:
                raise BundleError(f"bundle file {name!r} is not contiguous")
            files[name] = bytearray()
            sizes[name] = file_size
            current = name
        if file_size != sizes[name]:
            raise BundleError(f"bundle file {name!r} declares two sizes")
        if offset != len(files[name]):
            raise BundleError(f"bundle file {name!r} has a gap or is out of order")
        files[name] += block[32:32 + size]
    for name, content in files.items():
        if len(content) != sizes[name]:
            raise BundleError(
                f"bundle file {name!r} is {len(content)} bytes, declared {sizes[name]}")
    return {name: bytes(content) for name, content in files.items()}


def read_bundle(data):
    """(manifest dict, ESP32 image) of a bundled UF2, or None when it has none.

    Verifies everything the manifest claims, so a caller that gets a result
    back may hand the image on.
    """
    files = read_files(data)
    if not files:
        return None
    if list(files) != [MANIFEST_NAME, APP_NAME]:
        raise BundleError(
            "bundle must hold %s then %s, found: %s"
            % (MANIFEST_NAME, APP_NAME, ", ".join(files)))
    raw = files[MANIFEST_NAME]
    if len(raw) > MANIFEST_MAX_BYTES:
        raise BundleError("bundle manifest exceeds %d bytes" % MANIFEST_MAX_BYTES)
    try:
        manifest = json.loads(raw.decode("ascii"))
        app = manifest["app"]
        claimed = (manifest["format"], manifest["processor"], app["file"],
                   app["size"], app["sha256"], app["crc32"], manifest["chip_id"])
    except (ValueError, KeyError, TypeError) as error:
        raise BundleError(f"bundle manifest is malformed: {error}") from error
    image = files[APP_NAME]
    info = describe_esp_image(image)
    actual = (MANIFEST_FORMAT, "esp32", APP_NAME, len(image),
              hashlib.sha256(image).hexdigest(),
              "%08x" % (zlib.crc32(image) & 0xFFFFFFFF), info["chip_id"])
    for label, want, have in zip(
            ("format", "processor", "app file", "app size", "app sha256",
             "app crc32", "chip_id"), claimed, actual):
        if want != have:
            raise BundleError(
                f"bundle manifest {label} is {want!r}, but the bundle holds {have!r}")
    return manifest, image


def summary(manifest):
    return "ESP32 app %s %s, %d bytes, chip %s, sha256 %s" % (
        manifest.get("name") or "(unnamed)", manifest.get("version") or "(no version)",
        manifest["app"]["size"],
        manifest.get("chip") or "id %d" % manifest["chip_id"],
        manifest["app"]["sha256"][:16])

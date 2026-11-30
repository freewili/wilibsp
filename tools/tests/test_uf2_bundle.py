import hashlib
import json
import struct
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import check_app_uf2
import fw
import uf2_bundle
from make_app_uf2 import RP2350_ARM_S_FAMILY_ID, UF2_FLAG_FAMILY_ID


def app_uf2(blocks=3, base=0x20000000):
    """A DISPLAY app UF2 as make_app_uf2 writes it: 256-byte SRAM blocks."""
    out = bytearray()
    for number in range(blocks):
        payload = bytes([number + 1]) * 256
        out += struct.pack("<8I", 0x0A324655, 0x9E5D5157, UF2_FLAG_FAMILY_ID,
                           base + number * 256, 256, number, blocks,
                           RP2350_ARM_S_FAMILY_ID)
        out += payload + bytes(476 - 256) + struct.pack("<I", 0x0AB16F30)
    return bytes(out)


def esp_app(size=5000, chip_id=23, name="dualcpu_esp", version="1.2.3",
            idf="v5.5.1"):
    """The parts of an ESP-IDF app image the packer reads, padded to `size`."""
    image = bytearray(size)
    image[0] = 0xE9
    struct.pack_into("<H", image, 12, chip_id)
    struct.pack_into("<I", image, 32, 0xABCD5432)
    image[32 + 16:32 + 16 + len(version)] = version.encode()
    image[32 + 48:32 + 48 + len(name)] = name.encode()
    image[32 + 112:32 + 112 + len(idf)] = idf.encode()
    for index in range(256, size):
        image[index] = (index * 7) & 0xFF
    return bytes(image)


def block(data, index):
    return data[index * 512:(index + 1) * 512]


def test_pack_round_trips_the_image_and_describes_it():
    image = esp_app()
    packed = uf2_bundle.pack(app_uf2(), image, chip="esp32c5")

    manifest, recovered = uf2_bundle.read_bundle(packed)

    assert recovered == image
    assert manifest["app"] == {
        "file": "esp32/app.bin", "size": len(image),
        "sha256": hashlib.sha256(image).hexdigest(),
        "crc32": manifest["app"]["crc32"]}
    assert (manifest["name"], manifest["version"], manifest["idf"]) == (
        "dualcpu_esp", "1.2.3", "v5.5.1")
    assert (manifest["chip"], manifest["chip_id"]) == ("esp32c5", 23)
    assert manifest["format"] == 1 and manifest["processor"] == "esp32"


def test_packed_file_is_still_a_valid_app_and_loads_the_same_bytes(tmp_path):
    plain = tmp_path / "plain.uf2"
    plain.write_bytes(app_uf2())
    packed = tmp_path / "packed.uf2"
    packed.write_bytes(uf2_bundle.pack(app_uf2(), esp_app()))

    assert fw.check_app_uf2(packed) == "SRAM"
    # What a loader stages is every block without the not-main-flash flag.
    assert check_app_uf2.load_image(packed) == check_app_uf2.load_image(plain)


def test_every_block_declares_the_new_total_and_bundle_blocks_are_flagged():
    packed = uf2_bundle.pack(app_uf2(blocks=3), esp_app(size=1000))
    total = len(packed) // 512
    assert total == 3 + 1 + 3            # app, manifest, 1000 bytes in 448s
    for index in range(total):
        flags, _addr, _size, number, declared = struct.unpack_from(
            "<5I", block(packed, index), 8)
        assert (number, declared) == (index, total)
        assert flags == (UF2_FLAG_FAMILY_ID if index < 3 else 0x1001)


def test_bundle_block_carries_offset_file_size_and_name():
    image = esp_app(size=1000)
    packed = uf2_bundle.pack(app_uf2(blocks=3), image)
    second = block(packed, 5)            # second chunk of esp32/app.bin
    _flags, offset, size = struct.unpack_from("<3I", second, 8)
    assert (offset, size) == (448, 448)
    assert struct.unpack_from("<I", second, 28)[0] == 1000
    assert second[32:32 + 448] == image[448:896]
    assert second[32 + 448:32 + 448 + 14] == b"esp32/app.bin\0"


def test_packing_again_replaces_the_bundle():
    once = uf2_bundle.pack(app_uf2(), esp_app(name="first"))
    twice = uf2_bundle.pack(once, esp_app(name="second", size=600))

    manifest, image = uf2_bundle.read_bundle(twice)

    assert manifest["name"] == "second" and len(image) == 600
    assert uf2_bundle.strip_bundle(twice) == uf2_bundle.strip_bundle(
        uf2_bundle.pack(app_uf2(), esp_app(size=600)))


def test_uf2_without_a_bundle_reads_as_none():
    assert uf2_bundle.read_bundle(app_uf2()) is None


def test_pack_refuses_an_image_larger_than_the_slot():
    with pytest.raises(uf2_bundle.BundleError, match="limit"):
        uf2_bundle.pack(app_uf2(), esp_app(size=4096), max_size=4095)
    uf2_bundle.pack(app_uf2(), esp_app(size=4096), max_size=0)


@pytest.mark.parametrize("damage, message", [
    (lambda image: image[:100], "too short"),
    (lambda image: b"\x00" + image[1:], "0xE9"),
    (lambda image: image[:32] + bytes(4) + image[36:], "app description"),
])
def test_pack_refuses_what_is_not_an_app_image(damage, message):
    with pytest.raises(uf2_bundle.BundleError, match=message):
        uf2_bundle.pack(app_uf2(), damage(esp_app()))


def corrupt(packed, index, offset, value):
    data = bytearray(packed)
    data[index * 512 + offset] ^= value
    return bytes(data)


def test_read_refuses_a_changed_image_byte():
    packed = uf2_bundle.pack(app_uf2(blocks=3), esp_app(size=1000))
    with pytest.raises(uf2_bundle.BundleError, match="sha256"):
        uf2_bundle.read_bundle(corrupt(packed, 5, 32 + 300, 0x01))


def test_read_refuses_a_missing_chunk():
    packed = uf2_bundle.pack(app_uf2(blocks=3), esp_app(size=1000))
    truncated = packed[:5 * 512] + packed[6 * 512:]
    with pytest.raises(uf2_bundle.BundleError, match="gap or is out of order"):
        uf2_bundle.read_bundle(truncated)


def test_read_refuses_a_truncated_file():
    packed = uf2_bundle.pack(app_uf2(blocks=3), esp_app(size=1000))
    with pytest.raises(uf2_bundle.BundleError, match="declared 1000"):
        uf2_bundle.read_bundle(packed[:-512])


def test_read_refuses_app_blocks_after_the_bundle():
    packed = uf2_bundle.pack(app_uf2(blocks=3), esp_app(size=1000))
    with pytest.raises(uf2_bundle.BundleError, match="must come last"):
        uf2_bundle.read_bundle(packed + block(packed, 0))


def test_read_refuses_a_bundle_block_a_loader_would_stage():
    packed = uf2_bundle.pack(app_uf2(blocks=3), esp_app(size=1000))
    with pytest.raises(uf2_bundle.BundleError, match="not-main-flash"):
        uf2_bundle.read_bundle(corrupt(packed, 4, 8, 0x01))


def idf_build(tmp_path, image, chip="esp32c5"):
    folder = tmp_path / "esp-build"
    (folder / "bootloader").mkdir(parents=True)
    (folder / "bootloader" / "bootloader.bin").write_bytes(b"\xE9" + bytes(300))
    (folder / "dualcpu_esp.bin").write_bytes(image)
    (folder / "flasher_args.json").write_text(json.dumps({
        "flash_files": {"0x2000": "bootloader/bootloader.bin",
                        "0x10000": "dualcpu_esp.bin"},
        "app": {"offset": "0x10000", "file": "dualcpu_esp.bin"},
        "extra_esptool_args": {"chip": chip}}))
    return folder


def test_fw_bundle_esp32_takes_an_idf_build_folder_and_rewrites_in_place(tmp_path):
    uf2 = tmp_path / "dualcpu.uf2"
    uf2.write_bytes(app_uf2())
    image = esp_app()

    assert fw.main(["bundle-esp32", str(uf2), str(idf_build(tmp_path, image))]) == 0

    manifest, recovered = uf2_bundle.read_bundle(uf2.read_bytes())
    assert recovered == image and manifest["chip"] == "esp32c5"
    assert not (tmp_path / "dualcpu.uf2.tmp").exists()


def test_fw_bundle_esp32_refuses_the_bootloader_and_leaves_the_uf2_alone(tmp_path, capsys):
    uf2 = tmp_path / "dualcpu.uf2"
    uf2.write_bytes(app_uf2())
    bootloader = idf_build(tmp_path, esp_app()) / "bootloader" / "bootloader.bin"

    assert fw.main(["bundle-esp32", str(uf2), str(bootloader)]) == 2

    assert "app description" in capsys.readouterr().err
    assert uf2.read_bytes() == app_uf2()


def test_fw_bundle_esp32_refuses_a_uf2_that_is_not_an_app(tmp_path, capsys):
    uf2 = tmp_path / "firmware.uf2"
    uf2.write_bytes(app_uf2(base=0x10000000))

    assert fw.main(["bundle-esp32", str(uf2), str(idf_build(tmp_path, esp_app()))]) == 2

    assert "QSPI flash" in capsys.readouterr().err


def test_fw_bundle_info_reports_and_extracts(tmp_path, capsys):
    uf2 = tmp_path / "dualcpu.uf2"
    image = esp_app()
    uf2.write_bytes(uf2_bundle.pack(app_uf2(), image, chip="esp32c5"))
    out = tmp_path / "out"

    assert fw.main(["bundle-info", str(uf2), "--extract", str(out)]) == 0

    assert "ESP32 app dualcpu_esp 1.2.3, 5000 bytes, chip esp32c5" in capsys.readouterr().out
    assert (out / "app.bin").read_bytes() == image
    assert json.loads((out / "manifest.json").read_text())["app"]["size"] == 5000


def test_fw_bundle_info_on_a_plain_app(tmp_path, capsys):
    uf2 = tmp_path / "plain.uf2"
    uf2.write_bytes(app_uf2())
    assert fw.main(["bundle-info", str(uf2)]) == 0
    assert "no ESP32 app image" in capsys.readouterr().out


def test_install_app_refuses_a_damaged_esp32_half_before_touching_the_device(tmp_path, monkeypatch):
    uf2 = tmp_path / "dualcpu.uf2"
    packed = uf2_bundle.pack(app_uf2(blocks=3), esp_app(size=1000))
    uf2.write_bytes(corrupt(packed, 5, 32 + 300, 0x01))
    monkeypatch.setattr(fw, "_fwfinder_main_port",
                        lambda serial: pytest.fail("reached the device"))

    with pytest.raises(ValueError, match="sha256"):
        fw.install_app(uf2)

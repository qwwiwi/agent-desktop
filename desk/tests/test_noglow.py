"""The change of the Plank library: one byte in the right place, or a stopped build."""

import importlib.util
import struct
import tempfile
import unittest
import unittest.mock
from pathlib import Path

SOURCE = Path(__file__).parent.parent / "build" / "noglow.py"
SPEC = importlib.util.spec_from_file_location("noglow", SOURCE)
noglow = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(noglow)

CODE, ADDRESS = 0x200, 0x5200  # the place of the code in the file and in memory
HEAD = b"\x7fELF\x02\x01"


def library(
    name: bytes = noglow.NAME, machine: int = 62, info: int = 0x12, flags: int = 6, kind: int = 1, place: int = 16
) -> bytes:
    """Make a small library with two symbols; the second one is as given, a function by default."""
    names = b"\0other\0" + name + b"\0"
    table = b"".join(
        struct.pack("<IBBHQQ", at, info, 0, section, address, 16)
        for at, section, address in ((0, 0, 0), (1, 3, ADDRESS), (7, 3, ADDRESS + place))
    )
    data = bytearray(0x400)
    data[:6], data[18:20] = HEAD, struct.pack("<H", machine)
    data[40:48], data[58:62] = struct.pack("<Q", 0x300), struct.pack("<HH", 64, 4)
    data[0x80 : 0x80 + len(table)], data[0x100 : 0x100 + len(names)] = table, names
    data[CODE : CODE + 32] = b"\x55" * 32
    sections = (
        (0,) * 10,
        (0, 11, 2, 0, 0x80, len(table), 2, 1, 8, 24),
        (0, 3, 2, 0, 0x100, len(names), 0, 0, 1, 0),
        (0, kind, flags, ADDRESS, CODE, 32, 0, 0, 16, 0),
    )
    for number, section in enumerate(sections):
        data[0x300 + number * 64 : 0x340 + number * 64] = struct.pack("<IIQQQQIIQQ", *section)
    return bytes(data)


class NoGlowTest(unittest.TestCase):
    """The library before and after."""

    def test_only_the_first_byte_of_the_function_changes(self) -> None:
        before = library()
        with tempfile.TemporaryDirectory() as folder:
            real, link = Path(folder) / "libplank.so.1.0.0", Path(folder) / "libplank.so.1"
            real.write_bytes(before)
            link.symlink_to(real.name)
            with unittest.mock.patch("sys.argv", ["noglow.py", str(link)]):
                noglow.main()
            after = real.read_bytes()
            self.assertTrue(link.is_symlink())
        changed = [at for at in range(len(before)) if before[at] != after[at]]
        self.assertEqual((changed, after[CODE + 16]), ([CODE + 16], 0xC3))

    def test_another_library_stops_the_build(self) -> None:
        for data in (library(b"plank_draw_something"), library(machine=183), b"text" * 40):
            with self.assertRaises(SystemExit):
                noglow.offset(data)

    def test_symbol_that_is_not_code_stops_the_build(self) -> None:
        for name, wrong in {
            "a variable": library(info=0x11),
            "a section without code": library(flags=2),
            "a section without bytes in the file": library(kind=8),
            "after the section": library(place=32),
            "before the section": library(place=-16),
        }.items():
            with self.subTest(name), self.assertRaises(SystemExit):
                noglow.offset(wrong)


if __name__ == "__main__":
    unittest.main()

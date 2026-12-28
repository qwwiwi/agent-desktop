#!/usr/bin/env python3
"""Switch off the glow that Plank paints under the program in use.

Its theme has no switch for it, and on our light dock the glow is a grey box. The library calls
the function inside itself, so nothing outside can replace it: its first byte becomes `ret`.
A library without this function, or for another processor, stops the build. So does a symbol of
this name that is not code.
"""

import struct
import sys
from pathlib import Path

NAME = b"plank_dock_theme_draw_active_glow"
ELF64_X86 = (b"\x7fELF\x02\x01", 62)
DYNSYM = 11
PROGBITS, EXECUTABLE, FUNCTION = 1, 4, 2
RET = b"\xc3"


def code(data: bytes, sections: list[tuple[int, ...]], kind: int, section: int, address: int) -> int:
    """Return the place of the symbol in the file, or stop the build if no code is there."""
    if kind == FUNCTION and section < len(sections):
        _, content, flags, start, begin, length, *_ = sections[section]
        place = address - start + begin
        if content == PROGBITS and flags & EXECUTABLE and begin <= place < min(begin + length, len(data)):
            return place
    raise SystemExit("noglow: the symbol of Plank is not a function inside a section with code")


def offset(data: bytes) -> int:
    """Return where the code of the function begins in the file."""
    if (data[:6], struct.unpack_from("<H", data, 18)[0]) != ELF64_X86:
        raise SystemExit("noglow: not a library for x86_64")
    start, size, count = *struct.unpack_from("<Q", data, 40), *struct.unpack_from("<HH", data, 58)
    sections = [struct.unpack_from("<IIQQQQIIQQ", data, start + i * size) for i in range(count)]
    for _, kind, _, _, table, length, link, _, _, entry in sections:
        if kind != DYNSYM:
            continue
        names = sections[link][4]
        for place in range(table, table + length, entry):
            name, info, _, section, address, _ = struct.unpack_from("<IBBHQQ", data, place)
            if section and data.startswith(NAME + b"\0", names + name):
                return code(data, sections, info & 15, section, address)
    raise SystemExit("noglow: Plank has no such function, look at the dock again")


def main() -> None:
    """Change the library given as the only argument."""
    path = Path(sys.argv[1]).resolve()
    data = bytearray(path.read_bytes())
    place = offset(bytes(data))
    data[place : place + 1] = RET
    draft = path.with_name(path.name + ".new")
    draft.write_bytes(data)
    draft.chmod(0o644)
    draft.replace(path)


if __name__ == "__main__":
    main()

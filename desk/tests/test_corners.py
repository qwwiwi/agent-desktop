"""Round lower corners: the pictures of the frame and the shape of the window fit each other."""

import importlib.util
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from types import ModuleType

IMAGE = Path(__file__).parent.parent
PROGRAM = IMAGE / "rootfs/usr/local/lib/desk/desk_corners.py"
FULL = "_NET_WM_STATE_FULLSCREEN"
MAXIMISED = ("_NET_WM_STATE_MAXIMIZED_VERT", "_NET_WM_STATE_MAXIMIZED_HORZ")


def load(path: Path) -> ModuleType:
    """Import a program by its path."""
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[path.stem] = module
    spec.loader.exec_module(module)
    return module


corners = load(PROGRAM)
drawing = load(IMAGE / "assets/make_corners.py")


def png(rows: list[list[tuple[int, int, int, int]]], kind: int = 0) -> bytes:
    """Write an RGBA picture; every row has the filter of this kind (0 or 1)."""
    packed = bytearray()
    for row in rows:
        line = [value for pixel in row for value in pixel]
        if kind == 1:
            line = [(value - (line[index - 4] if index >= 4 else 0)) & 255 for index, value in enumerate(line)]
        packed += bytes([kind, *line])
    parts = [
        (b"IHDR", struct.pack(">IIBBBBB", len(rows[0]), len(rows), 8, 6, 0, 0, 0)),
        (b"IDAT", zlib.compress(bytes(packed))),
        (b"IEND", b""),
    ]
    body = b"".join(
        struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data)) for name, data in parts
    )
    return b"\x89PNG\r\n\x1a\n" + body


class PictureTest(unittest.TestCase):
    """What make_corners.py draws at build time."""

    CURVE = [5, 3, 2, 1, 1]

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.theme = Path(folder.name)
        for state in ("active", "inactive"):
            (self.theme / f"bottom-{state}.xpm").write_text(
                '/* XPM */\nstatic char *b[] = {\n"1 1 1 1",\n"x c #a0a0a0 s active_border",\n"x"};\n'
            )
            (self.theme / f"bottom-left-{state}.png").write_bytes(b"the square one")

    def upper(self, kind: int = 0) -> None:
        """Give the theme an upper corner with CURVE."""
        clear, solid = (0, 0, 0, 0), (250, 251, 252, 255)
        rows = [[clear] * outside + [solid] * (8 - outside) for outside in [*self.CURVE, 0, 0, 0]]
        (self.theme / "top-left-active.png").write_bytes(png(rows, kind))

    def draw(self) -> subprocess.CompletedProcess[str]:
        """Run the script."""
        script = IMAGE / "assets/make_corners.py"
        return subprocess.run([sys.executable, str(script), str(self.theme)], capture_output=True, text=True, check=False)

    def test_lower_corner_is_the_upper_one_upside_down(self) -> None:
        for kind in (0, 1):
            with self.subTest(kind):
                self.upper(kind)
                done = self.draw()
                self.assertEqual(done.returncode, 0, done.stderr)
                left = (self.theme / "bottom-left-active.xpm").read_text()
                rows = [row for row in left.split('"')[1::2] if set(row) <= set("abc")]
                self.assertEqual(rows, ["bccccc", "abcccc", "abcccc", "aabccc", "aaabbc", "aaaaab"])
                self.assertIn('"b c #a0a0a0 s active_border"', left)
                self.assertFalse((self.theme / "bottom-left-active.png").exists())
                right = (self.theme / "bottom-right-inactive.xpm").read_text()
                self.assertIn('"baaaaa"', right)

    def test_line_of_a_png_border_keeps_its_colour(self) -> None:
        (self.theme / "bottom-active.png").write_bytes(png([[(1, 2, 3, 255)]]))
        self.upper()
        self.draw()
        self.assertIn('"b c #010203"', (self.theme / "bottom-left-active.xpm").read_text())

    def test_unreadable_upper_corner_gives_a_usual_circle(self) -> None:
        done = self.draw()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("a circle of 12 px instead", done.stderr)
        self.assertEqual(drawing.circle(12), sorted(drawing.circle(12), reverse=True))

    def test_theme_with_another_lower_border_stops_the_build(self) -> None:
        self.upper()
        (self.theme / "bottom-active.png").write_bytes(png([[(1, 2, 3, 255)]] * 2))
        self.assertIn("2 px high", self.draw().stderr)
        for kind in ("png", "xpm"):
            (self.theme / f"bottom-active.{kind}").unlink()
        self.assertNotEqual(self.draw().returncode, 0)

    def test_build_draws_them_before_the_frame_of_a_phone_is_copied(self) -> None:
        build = (IMAGE / "build/themes.sh").read_text(encoding="utf-8")
        self.assertLess(build.index('/make_corners.py" "${theme}/xfwm4"'), build.index('cp -r "${theme}/xfwm4"'))


class OutlineTest(unittest.TestCase):
    """The shape of a window."""

    def curve(self, outside: list[int]) -> tuple[list[str], list[int]]:
        """Return the drawing of the corner and what the program reads from it."""
        rows = drawing.corner(outside)
        text = "static char * desk_corner[] = {" + ",".join(f'"{row}"' for row in rows)
        return rows, corners.read_curve(text)

    def test_window_and_line_fill_the_curve_without_a_gap(self) -> None:
        width, height = 80, 60
        for outside in (drawing.circle(12), [5, 3, 2, 1, 1], [9, 6, 4, 3, 2, 2, 1, 1, 1]):
            with self.subTest(outside):
                rows, curve = self.curve(outside)
                parts = corners.outline(corners.Look(width, height, (1, 1, 28, 1), frozenset(), False), curve)
                # Counted from the left edge of the frame and from the lower end of the title.
                window = {(x + 1 + i, y + j) for x, y, wide, high in parts for i in range(wide) for j in range(high)}
                top = height + 1 - len(rows)
                drawn = {(x, top + y) for y, row in enumerate(rows) for x, c in enumerate(row) if c == "b"}
                self.assertFalse(window & drawn)
                for up, clear in enumerate([*outside, *[0] * (len(rows) - len(outside))]):
                    for x in range(len(rows)):
                        place = (x, height - up)
                        self.assertEqual(place in window or place in drawn, x >= clear, place)
                self.assertTrue(all((width + 1 - x, y) in window for x, y in window))

    def test_square_windows(self) -> None:
        _, curve = self.curve(drawing.circle(12))
        frame = (1, 1, 28, 1)
        for look in (
            corners.Look(800, 600, frame, frozenset(MAXIMISED), False),
            corners.Look(800, 600, frame, frozenset(MAXIMISED[:1]), False),
            corners.Look(800, 600, (0, 0, 0, 0), frozenset({FULL}), False),
            corners.Look(800, 600, (0, 0, 0, 0), frozenset(), False),
            corners.Look(40, 30, frame, frozenset(), False),
        ):
            with self.subTest(look):
                self.assertEqual(corners.outline(look, curve), [])
        self.assertEqual(corners.outline(corners.Look(800, 600, frame, frozenset(), False), []), [])

    def test_corner_of_another_theme_is_not_read(self) -> None:
        self.assertEqual(corners.read_curve('static char *x[] = {"2 2 2 1","a c None","b c #fff","ab","ab"};'), [])


class FakeScreen:
    """Windows without an X server."""

    root = 0

    def __init__(self) -> None:
        """One usual window."""
        self.looks = {1: self.window()}
        self.cuts: list[tuple[int, bool]] = []

    def window(self, width: int = 800, states: tuple[str, ...] = (), top: int = 28, shaped: bool = False) -> object:
        """Return a window."""
        frame = (1, 1, top, 1) if top else (0, 0, 0, 0)
        return corners.Look(width, 600, frame, frozenset(states), shaped)

    def windows(self) -> list[int]:
        """Return all windows."""
        return list(self.looks)

    def look(self, window: int) -> object:
        """Return a window, None if it has gone."""
        return self.looks.get(window)

    def listen(self, window: int) -> None:
        """Nothing to do."""

    def cut(self, window: int, parts: list[tuple[int, int, int, int]]) -> None:
        """Write the change down."""
        self.cuts.append((window, bool(parts)))


class ProgramTest(unittest.TestCase):
    """What the program does with the windows."""

    def setUp(self) -> None:
        self.screen = FakeScreen()
        curve = [len(row.rstrip("c")) for row in drawing.corner(drawing.circle(12))]
        self.program = corners.Corners(self.screen, lambda: curve)
        self.program.refresh()

    def change(self, look: object, name: str = "size") -> list[tuple[int, bool]]:
        """Change the window and return the new cuts."""
        self.screen.cuts.clear()
        self.screen.looks[1] = look
        self.program.handle({(1, name)})
        return self.screen.cuts

    def test_window_is_cut_once_for_each_size(self) -> None:
        self.assertEqual(self.screen.cuts, [(1, True)])
        self.assertEqual(self.change(self.screen.window(shaped=True)), [])
        self.assertEqual(self.change(self.screen.window(width=900, shaped=True)), [(1, True)])

    def test_maximised_window_is_square_and_round_again_after_it(self) -> None:
        big = self.screen.window(states=MAXIMISED, shaped=True)
        self.assertEqual(self.change(big, "_NET_WM_STATE"), [(1, False)])
        self.assertEqual(self.change(self.screen.window(), "_NET_WM_STATE"), [(1, True)])

    def test_window_with_a_shape_of_its_own_is_left_alone(self) -> None:
        self.screen.cuts.clear()
        self.screen.looks[2] = self.screen.window(shaped=True)
        self.program.handle({(0, "_NET_CLIENT_LIST")})
        self.program.handle({(2, "size")})
        self.assertEqual(self.screen.cuts, [])

    def test_lost_frame_does_not_make_an_endless_loop(self) -> None:
        cuts = 0
        for _ in range(10):
            cuts += len(self.change(self.screen.window(top=0, shaped=True), "_NET_FRAME_EXTENTS"))
            cuts += len(self.change(self.screen.window(), "_NET_FRAME_EXTENTS"))
        self.assertLess(cuts, 7)
        self.assertEqual(self.program.cuts[1], [])

    def test_check_names_the_square_windows(self) -> None:
        self.assertEqual(self.program.square(), ["0x1"])
        self.screen.looks[1] = self.screen.window(shaped=True)
        # Not an empty answer: that is what a program that has failed gives.
        self.assertEqual(self.program.square(), ["all round"])
        self.screen.looks[1] = self.screen.window(top=0)
        self.assertEqual(self.program.square(), ["no window to be round"])

    def test_session_starts_it(self) -> None:
        session = (IMAGE / "rootfs/usr/local/bin/desk-session").read_text(encoding="utf-8")
        self.assertIn("\n/usr/bin/python3 /usr/local/lib/desk/desk_corners.py &\n", session)


if __name__ == "__main__":
    unittest.main()

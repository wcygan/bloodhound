"""Pixel grids for the Bloodhound logo, exported by build.py."""

BLACK, RED, BONE = "#0e0e0e", "#dc1f3a", "#f1ede4"

_HALF = [
    ".....####", "...######", "..#######", ".########", "###...###", "##....###",
    "##...####", ".########", "..#######", "....#####", "....#####", "....####.",
    "....###..", "....#####", "....#.#.#", "....#....", "....#....",
]
SKULL = [row + row[::-1] for row in _HALF]

# (column, first row, last row) of each blood drip.
DRIPS = [(4, 17, 20), (13, 17, 18), (6, 15, 17), (9, 15, 16), (11, 15, 19), (1, 8, 10), (16, 8, 9)]


def _with_drips():
    rows = [list(r) for r in SKULL + ["." * 18] * 4]
    for col, first, last in DRIPS:
        for r in range(first, last + 1):
            rows[r][col] = "#"
    return ["".join(r) for r in rows]


MARK = _with_drips()

# Simplified 12-column skull for 16-32 px icons, where the drips would blur.
_ICON_HALF = ["..####", ".#####", "##..##", "#...##", ".#####", "..####", "..###.", "..####", "..#.#.", "..#..."]
ICON = [row + row[::-1] for row in _ICON_HALF]

_UP, _PAIR, _BOWL, _BLANK = "##....", "##..##", "#####.", "......"
_GLYPHS = {
    "b": [_UP] * 3 + [_BOWL] + [_PAIR] * 5 + [_BOWL],
    "l": ["##"] * 10,
    "o": [_BLANK] * 3 + [".####."] + [_PAIR] * 5 + [".####."],
    "d": ["....##"] * 3 + [".#####"] + [_PAIR] * 5 + [".#####"],
    "h": [_UP] * 3 + [_BOWL] + [_PAIR] * 6,
    "u": [_BLANK] * 3 + [_PAIR] * 6 + [".#####"],
    "n": [_BLANK] * 3 + [_BOWL] + [_PAIR] * 6,
}
WORDMARK = [".".join(_GLYPHS[ch][r] for ch in "bloodhound") for r in range(10)]


def cells(grid):
    return [(r, c) for r, row in enumerate(grid) for c, ch in enumerate(row) if ch == "#"]

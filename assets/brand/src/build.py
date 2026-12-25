"""Export the Bloodhound logo files. Needs rsvg-convert. Run: python3 build.py"""
import pathlib
import subprocess

from grid import BLACK, BONE, ICON, MARK, RED, WORDMARK, cells

OUT = pathlib.Path(__file__).resolve().parent.parent


def outline(grid, x, y, u):
    """Trace the grid into closed outlines, so no seams show between pixels."""
    on = set(cells(grid))
    nxt = {}
    for r, c in on:
        for near, a, b in (((r - 1, c), (c, r), (c + 1, r)), ((r, c + 1), (c + 1, r), (c + 1, r + 1)),
                           ((r + 1, c), (c + 1, r + 1), (c, r + 1)), ((r, c - 1), (c, r + 1), (c, r))):
            if near not in on:
                nxt.setdefault(a, []).append(b)
    d = ""
    while nxt:
        start = p = next(iter(nxt))
        pts = []
        while True:
            q = nxt[p].pop()
            if not nxt[p]:
                del nxt[p]
            pts.append(p)
            p = q
            if p == start:
                break
        pts = [b for a, b, c in zip(pts[-1:] + pts, pts, pts[1:] + pts[:1])
               if (b[0] - a[0]) * (c[1] - b[1]) != (b[1] - a[1]) * (c[0] - b[0])]
        d += "M" + "L".join(f"{x + px * u:g} {y + py * u:g}" for px, py in pts) + "Z"
    return d


def svg(name, w, h, layers, bg=None, png=()):
    body = f'<rect width="{w}" height="{h}" fill="{bg}"/>' if bg else ""
    body += "".join(f'<path fill="{f}" fill-rule="evenodd" d="{outline(g, x, y, u)}"/>' for g, x, y, u, f in layers)
    path = OUT / f"{name}.svg"
    path.write_text(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" '
                    f'role="img" aria-label="Bloodhound">{body}</svg>\n')
    for width in png:
        suffix = f"-{width}" if len(png) > 1 else ""
        subprocess.run(["rsvg-convert", "-w", str(width), path, "-o", OUT / f"{name}{suffix}.png"], check=True)


svg("mark", 18, 21, [(MARK, 0, 0, 1, RED)])
svg("mark-bone", 18, 21, [(MARK, 0, 0, 1, BONE)])
svg("mark-black", 18, 21, [(MARK, 0, 0, 1, BLACK)])
svg("app-icon", 32, 32, [(MARK, 7, 5.5, 1, RED)], BLACK, png=(512,))
svg("favicon", 16, 16, [(ICON, 2, 3, 1, RED)], BLACK, png=(16, 32, 64))
svg("wordmark", 65, 10, [(WORDMARK, 0, 0, 1, BONE)])
lock = lambda ink: [(MARK, 6, 6, 2, RED), (WORDMARK, 52, 14, 2, ink)]
svg("logo", 188, 54, lock(BONE), BLACK, png=(1504,))
svg("logo-on-dark", 188, 54, lock(BONE))
svg("logo-on-light", 188, 54, lock(BLACK))

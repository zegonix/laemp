"""PNG render of a placed board: courtyards filled per block colour, block ids labelled, switching loops in red.
Drawn directly with PyMuPDF (no kicad-cli needed). The bottom view mirrors X and shows the B-side parts."""
import sys

sys.dont_write_bytecode = True

from pathlib import Path  # noqa: E402

import fitz  # noqa: E402
import pcbnew as pn  # noqa: E402

import geom  # noqa: E402
import gatectx  # noqa: E402
from checks import loops as gate_loops  # noqa: E402

MARGIN_MM = 2.0
MAX_PX = 1800
MAX_SCALE = 14.0
PALETTE = [(0.89, 0.26, 0.20), (0.18, 0.55, 0.34), (0.20, 0.40, 0.80), (0.95, 0.62, 0.07), (0.55, 0.27, 0.68),
           (0.09, 0.64, 0.72), (0.80, 0.37, 0.58), (0.50, 0.55, 0.10), (0.40, 0.40, 0.40), (0.62, 0.36, 0.16)]
GREY = (0.7, 0.7, 0.7)


def block_colours(c):
    return {b.id: PALETTE[i % len(PALETTE)] for i, b in enumerate(c.blocks)}


def _outline_points(ps):
    out = []
    for i in range(ps.OutlineCount()):
        ch = ps.Outline(i)
        out.append([(pn.ToMM(ch.CPoint(k).x), pn.ToMM(ch.CPoint(k).y)) for k in range(ch.PointCount())])
    return out


def render(board, c, out_png, side):
    """Write a PNG of `board`. side is "top" (F-side parts) or "bottom" (B-side parts, X mirrored)."""
    if side not in ("top", "bottom"):
        raise ValueError("side must be 'top' or 'bottom'")
    board = Path(board)
    g = gatectx.GateCtx(board)
    b = g.board
    back = side == "bottom"
    colours = block_colours(c)
    block_of = {}
    for blk in c.blocks:
        for r in [blk.anchor] + list(blk.members):
            block_of.setdefault(r, blk.id)

    outline = pn.SHAPE_POLY_SET()
    have_outline = b.GetBoardPolygonOutlines(outline, True) and outline.OutlineCount() > 0
    fps = [f for f in b.GetFootprints()]
    polys = {f.GetReference(): _outline_points(geom.courtyard(f)) for f in fps}
    pts = [p for o in (_outline_points(outline) if have_outline else []) for p in o]
    if not pts:
        pts = [p for f in fps for o in polys[f.GetReference()] for p in o]
    if not pts:
        pts = [(0.0, 0.0), (10.0, 10.0)]
    x0, x1 = min(p[0] for p in pts), max(p[0] for p in pts)
    y0, y1 = min(p[1] for p in pts), max(p[1] for p in pts)
    w, h = x1 - x0 + 2 * MARGIN_MM, y1 - y0 + 2 * MARGIN_MM
    s = min(MAX_SCALE, MAX_PX / max(w, h))

    def tx(p):
        x = (x1 - p[0]) if back else (p[0] - x0)
        return ((x + MARGIN_MM) * s, (p[1] - y0 + MARGIN_MM) * s)

    doc = fitz.open()
    page = doc.new_page(width=w * s, height=h * s)
    sh = page.new_shape()
    sh.draw_rect(fitz.Rect(0, 0, w * s, h * s))
    sh.finish(color=None, fill=(1, 1, 1))
    for o in (_outline_points(outline) if have_outline else []):
        sh.draw_polyline([tx(p) for p in o] + [tx(o[0])])
        sh.finish(color=(0.1, 0.1, 0.1), fill=(0.97, 0.99, 0.97), width=1.5, closePath=True)
    sh.commit()

    extents = {}
    for f in fps:
        ref = f.GetReference()
        if (f.GetLayer() == pn.B_Cu) != back:
            continue
        col = colours.get(block_of.get(ref), GREY)
        sh = page.new_shape()
        for o in polys[ref]:
            sh.draw_polyline([tx(p) for p in o] + [tx(o[0])])
            sh.finish(color=col, fill=col, fill_opacity=0.35, width=0.8, closePath=True)
        sh.commit()
        flat = [tx(p) for o in polys[ref] for p in o]
        if flat:
            cx = sum(p[0] for p in flat) / len(flat)
            cy = sum(p[1] for p in flat) / len(flat)
            page.insert_text((cx - 2.2 * len(ref), cy + 2), ref, fontsize=max(4.0, 0.8 * s), color=(0.25, 0.25, 0.25))
            bid = block_of.get(ref)
            if bid:
                e = extents.setdefault(bid, [min(p[0] for p in flat), min(p[1] for p in flat),
                                             max(p[0] for p in flat), max(p[1] for p in flat)])
                e[:] = [min(e[0], min(p[0] for p in flat)), min(e[1], min(p[1] for p in flat)),
                        max(e[2], max(p[0] for p in flat)), max(e[3], max(p[1] for p in flat))]
    for bid, e in extents.items():
        sh = page.new_shape()
        sh.draw_rect(fitz.Rect(*e))
        sh.finish(color=colours[bid], fill=None, width=1.2, dashes="[4 3] 0")
        sh.commit()
        page.insert_text((e[0] + 2, e[1] - 3), bid, fontsize=max(8.0, 1.6 * s), color=colours[bid])

    for lp in c.loops:
        on_side = [f for f in fps if f.GetReference() in {r for r, _n in lp.pads} and (f.GetLayer() == pn.B_Cu) == back]
        if not on_side:
            continue
        poly = gate_loops.loop_polygon(g, lp, routed=False)
        if len(poly) < 3:
            continue
        sh = page.new_shape()
        sh.draw_polyline([tx(p) for p in poly] + [tx(poly[0])])
        sh.finish(color=(1, 0, 0), fill=None, width=1.6, closePath=True)
        sh.commit()
    out_png = Path(out_png)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    page.get_pixmap(dpi=72, alpha=False).save(str(out_png))
    doc.close()

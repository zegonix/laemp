"""Render one copper layer of a board to PNG: tracks coloured by net class, pads, vias, board edge, and optional
red boxes around fixes. Needs PyMuPDF (KiCad's Python usually has it as `fitz`).
Usage: render_copper.py board.kicad_pcb out.png --layer F.Cu|B.Cu [--fixes fixes.json ...] [--scale 8]
       [--window x0,y0,x1,y1]"""
import sys; sys.dont_write_bytecode = True
import argparse, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pcbnew as pn
from rc_common import P, U
try:
    import pymupdf as fitz
except ImportError:
    import fitz

PALETTE = [(0.85, 0.33, 0.10), (0.00, 0.45, 0.74), (0.47, 0.67, 0.19), (0.49, 0.18, 0.56), (0.93, 0.69, 0.13),
           (0.30, 0.75, 0.93), (0.64, 0.08, 0.18)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("board"); ap.add_argument("out"); ap.add_argument("--layer", default="F.Cu")
    ap.add_argument("--fixes", nargs="*", default=[]); ap.add_argument("--scale", type=float, default=8.0)
    ap.add_argument("--window")
    a = ap.parse_args()
    b = pn.LoadBoard(a.board); L = b.GetLayerID(a.layer)
    e = b.GetBoardEdgesBoundingBox()
    x0, y0, x1, y1 = U(e.GetLeft()), U(e.GetTop()), U(e.GetRight()), U(e.GetBottom())
    if a.window:
        x0, y0, x1, y1 = map(float, a.window.split(","))
    s = a.scale
    doc = fitz.open(); page = doc.new_page(width=(x1 - x0) * s, height=(y1 - y0) * s)
    T = lambda x, y: fitz.Point((x - x0) * s, (y - y0) * s)
    page.draw_rect(page.rect, color=None, fill=(1, 1, 1))
    names = sorted({t.GetNetClassName() for t in b.Tracks()})
    col = {n: PALETTE[i % len(PALETTE)] for i, n in enumerate(names)}
    for z in b.Zones():
        if z.GetIsRuleArea() or not z.IsOnLayer(L):
            continue
        fp = z.GetFilledPolysList(L)
        for i in range(fp.OutlineCount()):
            ch = fp.Outline(i); pts = [T(*P(ch.CPoint(k))) for k in range(ch.PointCount())]
            if len(pts) > 2:
                page.draw_polyline(pts + [pts[0]], color=None, fill=(0.93, 0.93, 0.93), closePath=True)
    for f in b.GetFootprints():
        for p in f.Pads():
            if not p.IsOnLayer(L):
                continue
            poly = p.GetEffectivePolygon(L, pn.ERROR_INSIDE)
            for i in range(poly.OutlineCount()):
                ch = poly.Outline(i); pts = [T(*P(ch.CPoint(k))) for k in range(ch.PointCount())]
                if len(pts) > 2:
                    page.draw_polyline(pts + [pts[0]], color=None, fill=(0.62, 0.62, 0.62), closePath=True)
    for t in b.Tracks():
        if t.GetClass() == "PCB_TRACK" and t.GetLayer() == L:
            page.draw_line(T(*P(t.GetStart())), T(*P(t.GetEnd())), color=col[t.GetNetClassName()],
                           width=max(0.5, U(t.GetWidth()) * s), lineCap=1)
    for t in b.Tracks():
        if t.GetClass() == "PCB_VIA":
            c = T(*P(t.GetPosition()))
            page.draw_circle(c, U(t.GetWidth(L)) / 2 * s, color=None, fill=(0.25, 0.25, 0.25))
            page.draw_circle(c, U(t.GetDrillValue()) / 2 * s, color=None, fill=(1, 1, 1))
    page.draw_rect(fitz.Rect(T(U(e.GetLeft()), U(e.GetTop())), T(U(e.GetRight()), U(e.GetBottom()))), color=(0.8, 0.7, 0), width=1)
    for fj in a.fixes:
        d = json.load(open(fj, encoding="utf-8"))
        for fx in d.get("fixes", []):
            if fx["layer"] and fx["layer"] != a.layer:
                continue
            bx = fx["bbox"]
            page.draw_rect(fitz.Rect(T(bx[0] - 0.4, bx[1] - 0.4), T(bx[2] + 0.4, bx[3] + 0.4)), color=(0.9, 0, 0), width=1)
    y = 4
    for n in names:
        page.insert_text(fitz.Point(6, y + 10), n, fontsize=10, color=col[n]); y += 12
    page.get_pixmap(dpi=72).save(a.out)
    print("ok", a.out)


if __name__ == "__main__":
    main()

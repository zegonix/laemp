"""Thermal vias under heat pads and GND stitching vias. Problems that do not stop the run (a HeatCopper naming a part or
pad the board lacks) are appended to the module-level list `notes`, cleared at the start of add_thermal_vias; the reasons
add_stitching places nothing go to `stitch_notes`, cleared at the start of add_stitching."""
import math
import sys

sys.dont_write_bytecode = True

import pcbnew as pn  # noqa: E402
import pours  # noqa: E402
from rc_common import MM, U, V  # noqa: E402

notes = []
stitch_notes = []

THERMAL_MAX_PITCH_MM = 1.2        # a thermal grid is not spread wider than this
DEFAULT_VIA = (0.6, 0.3)          # pad, drill
STITCH_MIN_SPACING_MM = 0.25      # edge-to-edge spacing kept to an existing same-net via


def _new_via(board, net_item, pos, dia, drill):
    v = pn.PCB_VIA(board)
    v.SetViaType(pn.VIATYPE_THROUGH)
    v.SetPosition(pos)
    v.SetWidth(MM(dia))
    v.SetDrill(MM(drill))
    v.SetNet(net_item)
    board.Add(v)
    return v


def _factors(n):
    """(cols, rows) with cols*rows >= n, most square first, then fewest spare cells."""
    out = [(a, b) for a in range(1, n + 1) for b in range(a, n + 1) if a * b >= n and (a - 1) * b < n and a * (b - 1) < n]
    return sorted(out, key=lambda ab: (ab[1] - ab[0], ab[0] * ab[1]))


def _thermal_points(region, want, pitch_min):
    """Up to `want` points inside `region` (SHAPE_POLY_SET of allowed via centres), spaced >= pitch_min: the squarest
    grid that holds them, else a dense lattice filled greedily from the centre out."""
    bb = region.BBox()
    x0, y0, x1, y1 = U(bb.GetLeft()), U(bb.GetTop()), U(bb.GetRight()), U(bb.GetBottom())
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    for cols, rows in _factors(want):
        for c, r in ((cols, rows), (rows, cols)):
            px = min(THERMAL_MAX_PITCH_MM, (x1 - x0) / (c - 1)) if c > 1 else 0.0
            py = min(THERMAL_MAX_PITCH_MM, (y1 - y0) / (r - 1)) if r > 1 else 0.0
            if (c > 1 and px < pitch_min - 1e-9) or (r > 1 and py < pitch_min - 1e-9):
                continue
            pts = [(cx + (i - (c - 1) / 2.0) * px, cy + (j - (r - 1) / 2.0) * py) for i in range(c) for j in range(r)]
            if all(region.Contains(V(*p)) for p in pts):
                return sorted(pts, key=lambda p: math.hypot(p[0] - cx, p[1] - cy))[:want]
    nx, ny = int((x1 - x0) / pitch_min) + 1, int((y1 - y0) / pitch_min) + 1
    cand = [(cx + (i - (nx - 1) / 2.0) * pitch_min, cy + (j - (ny - 1) / 2.0) * pitch_min)
            for i in range(nx) for j in range(ny)]
    cand = sorted((p for p in cand if region.Contains(V(*p))), key=lambda p: math.hypot(p[0] - cx, p[1] - cy))
    return cand[:want]


def _find_pad(board, ref, num):
    for fp in board.GetFootprints():
        if fp.GetReference() == ref:
            return fp.FindPadByNumber(str(num))
    return None


def add_thermal_vias(board, c):
    """For each HeatCopper a grid of `vias` through vias inside the pad, on the pad's net. The grid is the squarest one
    whose via pads lie inside the pad outline with via-pad-to-via-pad spacing >= the net class clearance; when `vias`
    do not fit, as many as fit are placed. Returns the number placed (the caller reports any shortfall)."""
    del notes[:]
    rules = pours.Rules(board)
    placed = 0
    for h in c.heat:
        pad = _find_pad(board, h.ref, h.pad)
        if pad is None:
            notes.append("heat copper %s.%s: pad not on the board" % (h.ref, h.pad))
            continue
        net = pad.GetNetname()
        dia, drill = rules.via(net) if net else DEFAULT_VIA
        pitch_min = dia + rules.clearance(net)
        layer = pad.GetLayer() if pad.GetLayer() in (pn.F_Cu, pn.B_Cu) else pn.F_Cu
        region = pn.SHAPE_POLY_SET(pad.GetEffectivePolygon(layer, pn.ERROR_INSIDE))
        region.Deflate(MM(dia / 2.0), pn.CORNER_STRATEGY_ROUND_ALL_CORNERS, MM(0.01))      # via pad stays in the pad
        if region.OutlineCount() == 0:
            notes.append("heat copper %s.%s: pad is smaller than a via pad (%.2f mm)" % (h.ref, h.pad, dia))
            continue
        pts = _thermal_points(region, h.vias, pitch_min)
        for p in pts:
            _new_via(board, pad.GetNet(), V(*p), dia, drill)
        placed += len(pts)
        if len(pts) < h.vias:
            notes.append("heat copper %s.%s: only %d of %d vias fit" % (h.ref, h.pad, len(pts), h.vias))
    return placed


# ---- stitching ---------------------------------------------------------------------------------------------------
def _net_fill_per_layer(board, net, cu, shrink_mm):
    """{layer: filled copper of `net`, shrunk by the via pad radius} (an empty set when the layer has no fill)."""
    out = {}
    for lid in cu:
        ps = pn.SHAPE_POLY_SET()
        for z in board.Zones():
            if not z.GetIsRuleArea() and z.GetNetname() == net and z.IsOnLayer(lid) and z.HasFilledPolysForLayer(lid):
                ps.BooleanAdd(z.GetFilledPolysList(lid))
        if ps.OutlineCount():
            ps.Deflate(MM(shrink_mm), pn.CORNER_STRATEGY_ROUND_ALL_CORNERS, MM(0.01))
        out[lid] = ps
    return out


def add_stitching(board, net="GND", pitch_mm=4.0):
    """GND (or `net`) vias on a pitch_mm grid wherever a fill of the net exists on every copper layer at that point,
    no foreign copper or hole is within the net class clearance, and no keepout forbids vias. Returns the count."""
    del stitch_notes[:]
    item = board.FindNet(net)
    if item is None:
        stitch_notes.append("net %s not on this board: no stitching vias" % net)
        return 0
    rules = pours.Rules(board)
    dia, drill = rules.via(net)
    r, clr = dia / 2.0, rules.clearance(net)
    cu = list(board.GetEnabledLayers().CuStack())
    fills = _net_fill_per_layer(board, net, cu, r)
    missing = [board.GetLayerName(l) for l in cu if fills[l].OutlineCount() == 0]
    if missing:
        stitch_notes.append("no filled %s zone on %s: no stitching vias" % (net, ", ".join(missing)))
        return 0
    area = pours.board_area(board, rules.edge_mm + r)
    if area.OutlineCount() == 0:
        stitch_notes.append("the board has no closed Edge.Cuts outline: no stitching vias")
        return 0
    kos = []
    for z in board.Zones():
        if z.GetIsRuleArea() and z.GetDoNotAllowVias():
            o = pn.SHAPE_POLY_SET(z.Outline())
            o.Inflate(MM(r + clr), pn.CORNER_STRATEGY_ROUND_ALL_CORNERS, MM(0.02))
            kos.append(o)
    all_pads = [p for f in board.GetFootprints() for p in f.Pads()]      # own-net pads too: no reliance on thermal gaps
    tracks = list(board.Tracks())
    same_vias = [t for t in tracks if t.GetClass() == "PCB_VIA" and t.GetNetname() == net]
    foreign_trk = [t for t in tracks if t.GetNetname() != net]
    bb = area.BBox()
    x0, y0, x1, y1 = U(bb.GetLeft()), U(bb.GetTop()), U(bb.GetRight()), U(bb.GetBottom())
    placed = 0
    y = y0
    while y <= y1:
        x = x0
        while x <= x1:
            q = V(x, y)
            ok = area.Contains(q) and all(f.Contains(q) for f in fills.values()) and not any(o.Contains(q) for o in kos)
            if ok:
                reach = MM(r + clr)
                ok = not any(p.HitTest(q, reach) for p in all_pads) and not any(t.HitTest(q, reach) for t in foreign_trk)
            if ok:
                ok = all(math.hypot(U(v.GetPosition().x) - x, U(v.GetPosition().y) - y)
                         >= dia + STITCH_MIN_SPACING_MM for v in same_vias)
            if ok:
                same_vias.append(_new_via(board, item, q, dia, drill))
                placed += 1
            x += pitch_mm
        y += pitch_mm
    return placed

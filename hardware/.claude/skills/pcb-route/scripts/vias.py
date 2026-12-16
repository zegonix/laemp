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


# ---- pads cut off from their plane -------------------------------------------------------------------------------
PLANE_VIA_MAX_MM = 3.0            # how far from the pad centre a via to the plane may sit
PLANE_VIA_STEP_MM = 0.1


def _uuids(items):
    return {i.m_Uuid.AsString() for i in items}


def _seg_clear(a, b, w, items, layer, clr):
    """True when the segment a-b (mm) of width w on `layer` keeps `clr` from every item (pads, tracks, vias)."""
    n = max(2, int(math.hypot(b[0] - a[0], b[1] - a[1]) / 0.05) + 1)
    for k in range(n + 1):
        q = V(a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n)
        for it in items:
            if it.IsOnLayer(layer) and it.HitTest(q, MM(w / 2.0 + clr)):
                return False
    return True


def plane_via_spot(board, pad, rules, net, near, kos_via, kos_trk, area, own_vias, avoid_fill, width=None, forbid=None):
    """(via centre mm, stub width mm) next to `pad` for a through via on its net, or None. The via keeps the net
    clearance from every other net's pad, track and via (all layers) and from the board edge, touches no pad, stays out
    of keepouts; the straight stub from the pad centre keeps clearance on the pad's layer. avoid_fill: also stay out of
    other nets' zone fills on the outer layers (first choice: a via there would cut that pour). width: the stub's width
    (the net's trunk or the pad's branch width, ruling R28), else the class width; never wider than the pad. forbid:
    areas the via centre must stay out of (the way out of the IC's other pins, critical.plane_leg)."""
    dia, drill = rules.via(net)
    r, clr = dia / 2.0, rules.clearance(net)
    layer = pad.GetLayer() if pad.GetLayer() in (pn.F_Cu, pn.B_Cu) else pn.F_Cu
    sz = pad.GetSize()
    w = max(rules.min_track_mm, min(width or rules.track_width(net), U(min(sz.x, sz.y))))
    c = (U(pad.GetPosition().x), U(pad.GetPosition().y))
    foreign = [it for it in near if it.GetNetname() != net]
    pads_all = [it for it in near if it.GetClass() == "PAD"]
    cands = []
    rad = PLANE_VIA_STEP_MM * 3
    while rad <= PLANE_VIA_MAX_MM + 1e-9:
        n = max(8, int(2 * math.pi * rad / PLANE_VIA_STEP_MM))
        cands += [(c[0] + rad * math.cos(2 * math.pi * k / n), c[1] + rad * math.sin(2 * math.pi * k / n)) for k in range(n)]
        rad += PLANE_VIA_STEP_MM
    for q in cands:
        v = V(*q)
        if not area.Contains(v) or any(o.Contains(v) for o in kos_via) or any(o.Contains(v) for o in forbid or ()):
            continue
        if any(p.HitTest(v, MM(r + (clr if p.GetNetname() != net else 0.05))) for p in pads_all):
            continue
        if any(it.GetClass() != "PAD" and it.HitTest(v, MM(r + clr)) for it in foreign):
            continue
        if any(math.hypot(U(o.GetPosition().x) - q[0], U(o.GetPosition().y) - q[1]) < dia + STITCH_MIN_SPACING_MM
               for o in own_vias):
            continue
        if avoid_fill and any(f.Contains(v) for f in avoid_fill):
            continue
        if any(o.Contains(v) for o in kos_trk.get(layer, [])):
            continue
        if not _seg_clear(c, q, w, foreign, layer, clr):
            continue
        return q, w
    return None


def connect_to_planes(board, plane_layers, widths=None):
    """Join every pad of a net that has a zone on a plane layer (a `no_tracks` layer, e.g. the In1 GND plane) but is
    not connected to that plane, after the zones are filled: one locked through via next to one pad of each cut-off
    group, with a locked straight stub from the pad (laemp route3: 51 of 73 GND pads sat in B.Cu/F.Cu fill islands
    without a via). Up to three rounds (a new via can change the fills). Returns (vias placed, ["REF.PAD" still cut
    off]). widths {net: trunk width}: the stubs' width (ruling R28: pour-net tracks at least 0.5 mm)."""
    planes = set(plane_layers)
    rules = pours.Rules(board)
    area_cache = {}
    placed, left = 0, []
    for _round in range(3):
        pours.refill(board)
        board.BuildConnectivity()
        con = board.GetConnectivity()
        plane_zones = [z for z in board.Zones() if not z.GetIsRuleArea() and any(
            board.GetLayerName(l) in planes for l in z.GetLayerSet().CuStack())]
        nets = sorted({z.GetNetname() for z in plane_zones if z.GetNetname()})
        all_items = [p for f in board.GetFootprints() for p in f.Pads()] + list(board.Tracks())
        kos_via, kos_trk = [], {}
        for z in board.Zones():
            if not z.GetIsRuleArea():
                continue
            o = pn.SHAPE_POLY_SET(z.Outline())
            if z.GetDoNotAllowVias():
                kos_via.append(o)
            if z.GetDoNotAllowTracks():
                for l in (pn.F_Cu, pn.B_Cu):
                    if z.IsOnLayer(l):
                        kos_trk.setdefault(l, []).append(o)
        new, left = 0, []
        for net in nets:
            joined = set()
            for z in plane_zones:
                if z.GetNetname() == net:
                    joined |= _uuids(con.GetConnectedItems(z)) | {z.m_Uuid.AsString()}
            pads = [p for f in board.GetFootprints() for p in f.Pads() if p.GetNetname() == net]
            done = set()
            dia = rules.via(net)[0]
            if dia not in area_cache:
                area_cache[dia] = pours.board_area(board, rules.edge_mm + dia / 2.0)
            fills = []
            for z in board.Zones():
                if not z.GetIsRuleArea() and z.GetNetname() != net:
                    for l in (pn.F_Cu, pn.B_Cu):
                        if z.IsOnLayer(l) and z.HasFilledPolysForLayer(l):
                            fills.append(z.GetFilledPolysList(l))
            for p in pads:
                u = p.m_Uuid.AsString()
                if u in joined or u in done:
                    continue
                group = _uuids(con.GetConnectedItems(p)) | {u}
                done |= group
                pc = p.GetPosition()
                reach = MM(PLANE_VIA_MAX_MM + 2.0)
                box = pn.BOX2I(pn.VECTOR2I(pc.x - reach, pc.y - reach), pn.VECTOR2I(2 * reach, 2 * reach))
                near = [it for it in all_items if it.GetBoundingBox().Intersects(box)]   # by extent: long tracks too
                own_vias = [t for t in board.Tracks() if t.GetClass() == "PCB_VIA" and t.GetNetname() == net]
                spot = None
                for avoid in (fills, None):
                    spot = plane_via_spot(board, p, rules, net, near, kos_via, kos_trk, area_cache[dia], own_vias,
                                          avoid, (widths or {}).get(net))
                    if spot:
                        break
                if spot is None:
                    left.append("%s.%s" % (p.GetParentFootprint().GetReference(), p.GetNumber()))
                    continue
                q, w = spot
                d, drill = rules.via(net)
                via = _new_via(board, p.GetNet(), V(*q), d, drill)
                via.SetLocked(True)
                t = pn.PCB_TRACK(board)
                t.SetStart(p.GetPosition())
                t.SetEnd(V(*q))
                t.SetWidth(MM(w))
                t.SetLayer(p.GetLayer() if p.GetLayer() in (pn.F_Cu, pn.B_Cu) else pn.F_Cu)
                t.SetNet(p.GetNet())
                t.SetLocked(True)
                board.Add(t)
                all_items += [via, t]
                new += 1
        placed += new
        if not new:
            break
    pours.refill(board)
    return placed, left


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

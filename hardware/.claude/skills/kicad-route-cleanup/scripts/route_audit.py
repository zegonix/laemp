"""Measure routing quality of a KiCad board (read-only).
Usage: route_audit.py board.kicad_pcb [--json out.json] [--neck 1.2] [--top 15]

Reports, per chain of track segments (pad/via/junction to pad/via/junction):
  mixed-width chains (ignoring short necks at pads), track under its net-class width, sharp (>90 deg) corners,
  off-45 segments, tiny and mergeable segments, dangling ends, single-layer and hop vias, detours."""
import sys; sys.dont_write_bytecode = True
import argparse, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rc_common import Ctx, P, U, dist, plen, turn_deg, is_45, dogleg_candidates, pad_min_dim


def is_neck(ch, i, neck):
    """Segment i of chain ch is an allowed neck: it touches a pad terminal that is narrower than the class width,
    and it is no longer than `neck` mm."""
    s = ch.segs[i]
    if dist(ch.pts[i], ch.pts[i + 1]) > neck:
        return False
    for end, idx in ((0, 0), (1, len(ch.segs) - 1)):
        if i == idx and ch.term[end][0] == "pad":
            return True
    return False


def _narrow_end(ch, i, wide):
    """Segment i is an end segment of ch at a pad terminal whose smaller dimension is below `wide` (mm)."""
    for end, idx in ((0, 0), (1, len(ch.segs) - 1)):
        if i == idx and ch.term[end][0] == "pad" and pad_min_dim(ch.term[end][1], ch.layer) < wide - 1e-3:
            return True
    return False


def audit(path, neck=1.2):
    ctx = Ctx(path); g = ctx.build_graph(); chains = g.chains()
    m = {"board": os.path.abspath(path), "chains": len(chains), "segments": len(g.tracks), "vias": len(ctx.vias()),
         "track_length_mm": round(sum(U(t.GetLength()) for t in g.tracks), 1)}
    mixed, under, sharp, off45, tiny, merge, free, detour = [], [], [], [], [], [], [], []
    for ch in chains:
        cw = ctx.class_width(ch.segs[0])
        ws = ch.widths()
        body = [w for i, w in enumerate(ws) if not is_neck(ch, i, neck)]
        if not body:
            # every segment is a short end segment at a pad (a neck plus a short body into a big pad, pcb-route R24):
            # only a segment at a pad narrower than the chain's widest track is a neck there
            body = [w for i, w in enumerate(ws) if not _narrow_end(ch, i, max(ws))] or [max(ws)]
        if len({round(w, 3) for w in body}) > 1:
            mixed.append({"net": ch.net, "layer": ctx.b.GetLayerName(ch.layer), "widths": sorted({round(w, 3) for w in ws}),
                          "length": round(ch.length(), 2), "at": [round(v, 2) for v in ch.pts[len(ch.pts) // 2]]})
        for i, s in enumerate(ch.segs):
            L = dist(ch.pts[i], ch.pts[i + 1])
            if ws[i] < cw - 1e-3 and not is_neck(ch, i, neck):
                under.append({"net": ch.net, "class": ch.netclass, "width": round(ws[i], 3), "class_width": cw,
                              "length": round(L, 2), "at": [round(v, 2) for v in ch.pts[i]]})
            if not is_45(ch.pts[i], ch.pts[i + 1]) and L > 0.3:
                off45.append({"net": ch.net, "length": round(L, 2), "at": [round(v, 2) for v in ch.pts[i]]})
            if L < 0.1:
                tiny.append({"net": ch.net, "length": round(L, 3), "at": [round(v, 2) for v in ch.pts[i]]})
        for j in range(1, len(ch.pts) - 1):
            td = turn_deg(ch.pts[j - 1], ch.pts[j], ch.pts[j + 1])
            if td > 90.5:
                sharp.append({"net": ch.net, "turn_deg": round(td, 1), "at": [round(v, 2) for v in ch.pts[j]]})
            if td < 0.5 and abs(ws[j - 1] - ws[j]) < 1e-4:
                merge.append({"net": ch.net, "at": [round(v, 2) for v in ch.pts[j]]})
        for end in (0, 1):
            if ch.term[end][0] == "free":
                free.append({"net": ch.net, "at": [round(v, 2) for v in ch.pts[0 if end == 0 else -1]]})
        best = min(plen(c) for c in dogleg_candidates(ch.pts[0], ch.pts[-1]))
        extra = ch.length() - best
        if extra > 2.0 and ch.length() > 1.3 * best:
            detour.append({"net": ch.net, "layer": ctx.b.GetLayerName(ch.layer), "length": round(ch.length(), 2),
                           "direct": round(best, 2), "extra": round(extra, 2), "at": [round(v, 2) for v in ch.pts[0]]})
    # vias
    single, hops = [], []
    for v in ctx.vias():
        net, pos = v.GetNetname(), P(v.GetPosition())
        if net in ctx.zone_nets:
            continue
        r = U(v.GetWidth(ctx.b.GetLayerID("F.Cu"))) / 2 + 1e-3
        layers = {t.GetLayer() for t in g.tracks if t.GetNetname() == net and
                  (dist(P(t.GetStart()), pos) <= r or dist(P(t.GetEnd()), pos) <= r)}
        for p in ctx.pads:                                 # a via in a pad also connects the pad's layers
            if p.GetNetname() == net and p.HitTest(v.GetPosition(), 0):
                layers |= {l for l in (ctx.b.GetLayerID("F.Cu"), ctx.b.GetLayerID("B.Cu")) if p.IsOnLayer(l)}
        if len(layers) <= 1:
            single.append({"net": net, "at": [round(x, 2) for x in pos], "layers": len(layers)})
    for ch in chains:
        if ch.term[0][0] == "via" and ch.term[1][0] == "via" and ch.term[0][1] is not ch.term[1][1] \
                and ch.length() < 6.0 and ch.net not in ctx.zone_nets:
            hops.append({"net": ch.net, "layer": ctx.b.GetLayerName(ch.layer), "length": round(ch.length(), 2),
                         "at": [round(v, 2) for v in ch.pts[0]]})
    m.update({
        "mixed_width_chains": len(mixed), "under_class_mm": round(sum(x["length"] for x in under), 1),
        "sharp_corners": len(sharp), "off45_segments": len(off45), "tiny_segments": len(tiny),
        "mergeable_joints": len(merge), "dangling_ends": len(free), "single_layer_vias": len(single),
        "via_hops": len(hops), "detours": len(detour), "detour_extra_mm": round(sum(x["extra"] for x in detour), 1),
        "details": {"mixed": mixed, "under": under, "sharp": sharp, "off45": off45, "tiny": tiny, "merge": merge,
                    "free": free, "single_vias": single, "hops": hops, "detours": detour}})
    return m


SUMMARY_KEYS = ["chains", "segments", "vias", "track_length_mm", "mixed_width_chains", "under_class_mm",
                "sharp_corners", "off45_segments", "tiny_segments", "mergeable_joints", "dangling_ends",
                "single_layer_vias", "via_hops", "detours", "detour_extra_mm"]


def summary(m):
    return "\n".join(f"  {k:20s} {m[k]}" for k in SUMMARY_KEYS)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("board"); ap.add_argument("--json"); ap.add_argument("--neck", type=float, default=1.2)
    ap.add_argument("--top", type=int, default=10)
    a = ap.parse_args()
    m = audit(a.board, a.neck)
    print(summary(m))
    for name in ("mixed", "under", "sharp", "detours", "hops", "free"):
        items = m["details"][name]
        if name in ("under", "detours"):
            items = sorted(items, key=lambda x: -x.get("length", x.get("extra", 0)))
        if items:
            print(f"-- {name} (top {min(a.top, len(items))} of {len(items)})")
            for x in items[:a.top]:
                print("   ", json.dumps(x))
    if a.json:
        json.dump(m, open(a.json, "w", encoding="utf-8"), indent=1)

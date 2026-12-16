"""Width per branch on routed copper (ruling R28): every run of the board snapped to one width.

A run (rc_common chain: copper between a pad, a junction or a via) of a trunk gets the net's trunk width; a run ending on
a fine-pitch pad (a branch) gets the widest width that fits up to that pad's width, never narrower than it already is
at its narrowest (narrowing is always clearance-safe). Freerouting necks traces down at small pins and leaves its
class default elsewhere; the clean-up may leave mixed widths: this pass makes every run uniform. A run that cannot reach
its width without a clearance violation is listed, never forced. Locked copper (the script stages' runs, already one
width per run) is not touched."""
import sys
from pathlib import Path

sys.dont_write_bytecode = True

import branchwidth as bw  # noqa: E402  (layout-gate/scripts on sys.path, ruling R1)
import netroute  # noqa: E402
import rc_common  # noqa: E402
from rc_common import MM, U  # noqa: E402

STEPS = (1.0, 0.875, 0.75, 0.625, 0.5)


def _targets(kind, lo, hi, ws):
    if kind == "trunk":
        return [hi]
    floor = min(ws)
    out = [round(hi * s, 3) for s in STEPS if hi * s >= floor - 1e-6]
    return list(dict.fromkeys(out + [round(min(floor, hi), 3)]))


def snap(board_path, c):
    """Snap every unlocked run of the board file to its width per branch; saves the board in place (its .kicad_pro
    kept). Returns snap_ctx's result."""
    board_path = Path(board_path)
    pro = board_path.with_suffix(".kicad_pro")
    keep = pro.read_bytes() if pro.is_file() else None
    ctx = rc_common.Ctx(str(board_path))
    res = snap_ctx(ctx, c)
    ctx.save(str(board_path))
    if keep is not None:
        pro.write_bytes(keep)
    return res


def same_pad(ch):
    """True for copper wholly inside one pad (both ends on the same pad): no run of its own."""
    a, b = ch.term
    return a[0] == "pad" and b[0] == "pad" and a[1].m_Uuid.AsString() == b[1].m_Uuid.AsString()


def snap_ctx(ctx, c, own=False):
    """Snap the runs of a loaded rc_common.Ctx in memory. own=True: the script stages' own copper (locked as it is
    laid) is snapped too, at the end of each stage, so a leg that leaves a fine-pitch pad along an earlier leg and
    branches off it gets the trunk width past the junction (width only, no geometry changes). Returns {"snapped": runs
    changed, "left": [(net, layer, (x, y), widths, wanted)], "branches": [(net, pad, width, amps or None, how, need)]
    for every branch run, so the user can check the assumed currents}."""
    g = netroute.view(ctx)
    snapped, left, branches = 0, [], {}
    for ch in ctx.build_graph().chains():
        ends = [ch.term[k][1] for k in (0, 1) if ch.term[k][0] == "pad"]
        kind, lo, hi, pad = bw.run_limits(c, ch.net, g.class_width(ch.net), ends, ch.layer)
        ws = ch.widths()
        if same_pad(ch):
            continue
        if not own and any(s.IsLocked() for s in ch.segs):
            chosen = min(ws)
        else:
            ok_now = (max(ws) - min(ws) <= 1e-4 and
                      (abs(ws[0] - hi) <= bw.EPS_MM if kind == "trunk" else ws[0] <= hi + bw.EPS_MM))
            chosen = ws[0] if ok_now else None
            if not ok_now:
                for W in _targets(kind, lo, hi, ws):
                    undo, ok = [], True
                    for s in ch.segs:
                        old = U(s.GetWidth())
                        if abs(old - W) <= 1e-4:
                            continue
                        s.SetWidth(MM(W))
                        undo.append((s, old))
                        if W > old + 1e-4 and not ctx.track_clear(s):
                            ok = False
                            break
                    if ok:
                        chosen = W
                        snapped += 1
                        break
                    for s, old in reversed(undo):
                        s.SetWidth(MM(old))
                if chosen is None:
                    mid = ch.pts[len(ch.pts) // 2]
                    left.append((ch.net, ctx.b.GetLayerName(ch.layer), (round(mid[0], 2), round(mid[1], 2)),
                                 sorted({round(w, 3) for w in ws}), round(hi, 3)))
        if kind == "branch":
            amps, how = bw.branch_current(c, ch.net)
            k = (ch.net, bw.pad_name(pad))
            w = round(chosen if chosen is not None else min(ws), 3)
            branches[k] = (ch.net, bw.pad_name(pad), min(w, branches[k][2]) if k in branches else w, amps, how, round(lo, 3))
    return {"snapped": snapped, "left": left, "branches": sorted(branches.values())}


def branch_md(branches):
    """route.md lines: every branch width and the current it assumed."""
    if not branches:
        return ["- no branch runs (every run is at its trunk width)"]
    out = ["| net | pad | branch width mm | current assumed | needs mm |", "|---|---|---|---|---|"]
    for net, pad, w, amps, how, need in branches:
        cur = "%.3g A (%s)" % (amps, how) if amps is not None else how
        flag = " **finding: the pad takes less**" if need and w < need - bw.EPS_MM else ""
        out.append("| %s | %s | %.3f | %s | %.3f%s |" % (net, pad, w, cur, need, flag))
    return out

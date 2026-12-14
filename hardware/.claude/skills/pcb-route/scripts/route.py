"""pcb-route CLI: route a placed KiCad board from scratch on a scratch copy.

Usage: route.py <placed board> --constraints c.yaml --work DIR [--waivers w.yaml] [--passes 30] [--keep "refs"]
                [--freerouting-timeout 900]
Stages: critical loops -> pours (+refill) -> power (not poured nets) -> sensitive signals -> thermal/stitching vias ->
Freerouting -> post-clean -> run_cleanup.py -> refill -> layout-gate (stage routed).
Writes DIR/proj/<board name>.kicad_pcb (the routed board, inside its project copy so net classes load) and DIR/route.md.
The input project is never written. Exit 0 gate passed, 1 gate failed, 2 error (ToolMissing, stale constraints, ...)."""
import sys

sys.dont_write_bytecode = True
import argparse  # noqa: E402
import traceback  # noqa: E402
import re  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
from pathlib import Path  # noqa: E402

_SKILLS = Path(__file__).resolve().parents[2]
for _p in (_SKILLS / "pcb-route" / "scripts", _SKILLS / "layout-gate" / "scripts",
           _SKILLS / "kicad-route-cleanup" / "scripts", _SKILLS / "_pcbkit"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import critical  # noqa: E402
import freeroute  # noqa: E402
import gate  # noqa: E402
import gatectx  # noqa: E402
import netroute  # noqa: E402
import pcbnew as pn  # noqa: E402
import power  # noqa: E402
import pours  # noqa: E402
import rc_common  # noqa: E402
import signals  # noqa: E402
import vias  # noqa: E402
from pcbkit import config, drc, safewrite  # noqa: E402
from pcbkit import constraints as cons  # noqa: E402
from routelog import RouteLog  # noqa: E402

NOISE = re.compile(r"memory leak|image handler")
CLEANUP_TIMEOUT_S = 1800
FREEROUTING_ATTEMPTS = 3


def plane_layers(c, ctx):
    """Inner copper layers that carry a whole-board pour (a PourRule without feeds_blocks). Derived from the rules and
    the board's own stackup: a 2-layer board has none."""
    cu = [ctx.b.GetLayerName(l) for l in netroute.copper_layers(ctx) if l not in (pn.F_Cu, pn.B_Cu)]
    out = []
    for p in c.pours:
        if not p.feeds_blocks:
            out += [l for l in p.layers if l in cu and l not in out]
    return out


def split_refs(text):
    return [r for r in re.split(r"[\s,]+", text or "") if r]


def _save(board, path):
    board.Save(str(path))                                   # BOARD.Save leaves the .kicad_pro alone


def _refill_file(path):
    pro = Path(path).with_suffix(".kicad_pro")
    keep = pro.read_bytes() if pro.is_file() else None
    b = pn.LoadBoard(str(path))
    pours.refill(b)
    pn.SaveBoard(str(path), b)
    if keep is not None:
        pro.write_bytes(keep)


def locked_snapshot(board_path):
    """Hashable description of every locked track and via plus every footprint position of a board file: what the
    clean-up must not change."""
    b = pn.LoadBoard(str(board_path))
    out = []
    for t in b.Tracks():
        if not t.IsLocked():
            continue
        if t.GetClass() == "PCB_VIA":
            p = t.GetPosition()
            out.append(("via", t.GetNetname(), p.x, p.y, t.GetWidth(pn.F_Cu), t.GetDrill()))
        else:
            s, e = t.GetStart(), t.GetEnd()
            out.append(("track", t.GetNetname(), t.GetLayerName(), s.x, s.y, e.x, e.y, t.GetWidth()))
    for f in b.GetFootprints():
        p = f.GetPosition()
        out.append(("part", f.GetReference(), p.x, p.y, f.GetOrientation().AsDegrees(), f.GetLayer()))
    return out


def _unrouted_nets(board_path, tmp):
    report = drc.run_drc(board_path, Path(tmp) / "unrouted.json", parity=False)
    nets = set()
    for u in report.get("unconnected_items", []):
        for it in u.get("items") or []:
            nets.update(re.findall(r"\[([^\]]+)\]", it.get("description", "")))
    return sorted(nets), len(report.get("unconnected_items", []))


def run_cleanup(board, work, keep_refs):
    """run_cleanup.py as a subprocess on the project board. Returns (ok, message, accepted board or None)."""
    script = _SKILLS / "kicad-route-cleanup" / "scripts" / "run_cleanup.py"
    cmd = [sys.executable, "-I", "-W", "ignore", "-B", str(script), str(board), "--work", str(work),
           "--kicad-cli", str(config.kicad_cli())]
    if keep_refs:
        cmd += ["--pass-args", "--keep " + ",".join(keep_refs)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=CLEANUP_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return False, "run_cleanup.py timed out after %d s" % CLEANUP_TIMEOUT_S, None
    out = "\n".join(l for l in (proc.stdout + proc.stderr).splitlines() if not NOISE.search(l))
    accepted = Path(work) / "accepted.kicad_pcb"
    if proc.returncode != 0 or not accepted.is_file():
        return False, "run_cleanup.py failed (exit %s): %s" % (proc.returncode, out[-600:]), None
    return True, out, accepted


# ---- report ------------------------------------------------------------------------------------------------------
def _log_md(title, log, notes=()):
    L = ["## " + title, ""]
    L.append("- routed: %s" % (", ".join(log.routed) if log.routed else "none"))
    L += ["- failed: %s: %s" % (n, r) for n, r in log.failed] or ["- failed: none"]
    L += ["- skipped: %s: %s" % (n, r) for n, r in log.skipped]
    L += ["- note: %s" % n for n in notes]
    return L + [""]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("board")
    ap.add_argument("--constraints", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--waivers")
    ap.add_argument("--passes", type=int, default=30, help="Freerouting passes")
    ap.add_argument("--keep", default="", help="extra part references the clean-up must never move")
    ap.add_argument("--freerouting-timeout", type=int, default=freeroute.DEFAULT_TIMEOUT_S)
    a = ap.parse_args(argv)
    work = Path(a.work)
    md = []                                                 # filled by _run; written whatever happens
    try:
        return _run(a, work, md)
    except config.ToolMissing as e:
        print("error: %s" % e, file=sys.stderr)
        md += ["## Run failed", "", "- %s" % e, ""]
        return 2
    except gate.StaleConstraints as e:
        print("error: %s" % e, file=sys.stderr)
        md += ["## Run failed", "", "- %s" % e, ""]
        return 2
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        print("route error: %s" % e, file=sys.stderr)
        md += ["## Run failed", "", "- %s: %s" % (type(e).__name__, e), ""]
        return 2
    finally:
        if md and work.is_dir():
            (work / "route.md").write_text("\n".join(md) + "\n", encoding="utf-8")


def _run(a, work, md):
    board = Path(a.board)
    if not board.is_file():
        raise FileNotFoundError("board not found: %s" % board)
    c = cons.load_constraints(a.constraints)
    waivers = drc.load_waivers(a.waivers) if a.waivers else []
    g0 = gatectx.GateCtx(board)
    errs = cons.validate(c, g0.refs(), g0.nets())
    if errs:
        raise gate.StaleConstraints(errs)
    config.freerouting_exe()                                # fail before routing when Freerouting is missing
    work.mkdir(parents=True, exist_ok=True)
    proj_board = safewrite.scratch_copy(board, work)        # DIR/proj/<name>.kicad_pcb
    ctx = rc_common.Ctx(str(proj_board))
    netroute.view(ctx)
    planes = plane_layers(c, ctx)
    # no part moves after the placement checkpoint: every footprint is kept in place by the clean-up
    keep_refs = list(dict.fromkeys([f.GetReference() for f in ctx.fps] + split_refs(a.keep)))
    md += ["# Route report", "", "- Board: `%s`" % board, "- Constraints: `%s`" % a.constraints,
          "- Routed board: `%s`" % proj_board,
          "- Plane layers (whole-board pours): %s" % (", ".join(planes) or "none"), ""]

    # stage 1: switching loops
    md += _log_md("Stage 1: switching loops", critical.route_loops(ctx, c))
    # stage 2: pours
    pours.make_pours(ctx.b, c)
    lines = ["- zone %s: %d corridor widening(s)" % (n, w) for n, w in sorted(pours.widenings.items())]
    lines += ["- note: %s" % n for n in pours.notes]
    md += ["## Stage 2: pours", ""] + (lines or ["- no pours"]) + [""]
    pours.refill(ctx.b)
    # stage 3: power tracks (poured nets are skipped inside route_power)
    md += _log_md("Stage 3: power tracks", power.route_power(ctx, c, skip_nets=set()))
    # stage 4: sensitive signals
    md += _log_md("Stage 4: sensitive signals", signals.route_sensitive(ctx, c))
    # stage 5: vias (locked: they are intentional, Freerouting and the clean-ups must keep them)
    before = {t.m_Uuid.AsString() for t in ctx.b.Tracks()}
    n_th = vias.add_thermal_vias(ctx.b, c)
    n_st = vias.add_stitching(ctx.b)
    for t in ctx.b.Tracks():
        if t.m_Uuid.AsString() not in before:
            t.SetLocked(True)
    md += ["## Stage 5: vias", "", "- thermal vias placed: %d" % n_th, "- stitching vias placed: %d" % n_st]
    md += ["- note: %s" % n for n in list(vias.notes) + list(vias.stitch_notes)] + [""]
    pours.refill(ctx.b)
    ctx.save(str(proj_board))

    # stage 6: Freerouting
    fr, counts = None, []
    for attempt in range(1, FREEROUTING_ATTEMPTS + 1):      # Freerouting is not deterministic: a run that leaves
        fr = freeroute.run(ctx.b, work / ("freerouting-%d" % attempt), planes, passes=a.passes,   # links open is
                           timeout=a.freerouting_timeout)   # repeated on its own result (the new wiring is unlocked)
        counts.append(fr["unrouted"])
        if not fr["unrouted"]:
            break
    _save(ctx.b, proj_board)
    md += ["## Stage 6: Freerouting", "", "- unrouted connections after each run: %s" % ", ".join(map(str, counts)),
           "- log tail:", "", "```", "\n".join(fr["log"].splitlines()[-8:]), "```", ""]
    # stage 7: post-clean
    pc = freeroute.post_clean(proj_board, c, planes)
    md += ["## Post-clean", ""] + ["- %s: %s" % (k, pc[k]) for k in (
        "plane_tracks_removed", "pour_items_removed", "restored_nets", "dangling_removed", "dangling_left", "rounds")] + [""]
    # stage 8: route clean-up (its failure is recorded, the run goes on to the gate)
    before_locked = locked_snapshot(proj_board)
    ok, msg, accepted = run_cleanup(proj_board, work / "cleanup", keep_refs)
    md += ["## Route clean-up", "", "- parts kept in place: all %d footprints" % len(ctx.fps)]
    changed = sorted(set(before_locked) ^ set(locked_snapshot(accepted))) if ok else []
    if ok and changed:
        md += ["- cleanup changed locked copper: %s; cleanup result discarded"
               % "; ".join(str(x) for x in changed[:10]) + (" ..." if len(changed) > 10 else "")]
        ok = False
        msg = None
    elif ok:
        shutil.copy2(accepted, proj_board)
        md += ["- accepted board copied back; its own report: `%s`" % (work / "cleanup" / "report.md")]
    if not ok and msg is not None:
        md += ["- **clean-up failed, the board is the post-clean result**: %s" % msg]
    md.append("")
    _refill_file(proj_board)

    with tempfile.TemporaryDirectory(prefix="route-final-") as tmp:
        nets, n_links = _unrouted_nets(proj_board, tmp)
    md += ["## Unrouted nets", ""] + (["- %s" % n for n in nets] + ["(%d connection(s) open)" % n_links]
                                      if nets else ["- none"]) + [""]
    # gate
    results = gate.run_gate(proj_board, c, waivers, "routed")
    md += ["## Gate (stage routed)", ""] + gate.render_md(proj_board, "routed", results, c).splitlines()[2:]
    for r in results:
        print("%-12s %-7s value=%s limit=%s" % (r.name, "ok" if r.passed else "FAIL", gate._fmt(r.value), gate._fmt(r.limit)))
    print("routed board: %s\nreport: %s" % (proj_board, work / "route.md"))
    return 0 if all(r.passed for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())

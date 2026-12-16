"""pcb-route CLI: route a placed KiCad board from scratch on a scratch copy.

Usage: route.py <placed board> --constraints c.yaml --work DIR [--waivers w.yaml] [--passes 30] [--keep "refs"]
                [--freerouting-timeout 900]
Stages: critical loops -> pours (+refill) -> power (not poured nets) -> sensitive signals -> thermal/stitching vias ->
Freerouting -> post-clean -> run_cleanup.py -> refill -> layout-gate (stage routed).
Writes DIR/proj/<board name>.kicad_pcb (the routed board, inside its project copy so net classes load), DIR/route.md
and DIR/source.json (the project board and its sha256: carried from pcb-place's source.json when the input is its
placed board, else the input board hashed at the start). DIR must not be the input board's own work folder.
The input project is never written. Exit 0 gate passed, 1 gate failed, 2 error (ToolMissing, stale constraints,
--work equal to the input's folder, ...)."""
import sys

sys.dont_write_bytecode = True
import argparse  # noqa: E402
import json  # noqa: E402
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
import widthsnap  # noqa: E402
from pcbkit import config, drc, safewrite  # noqa: E402
from pcbkit import constraints as cons  # noqa: E402
from routelog import RouteLog  # noqa: E402

NOISE = re.compile(r"memory leak|image handler")
CLEANUP_TIMEOUT_S = 1800
FREEROUTING_ATTEMPTS = 3


def plane_layers(c, ctx):
    """The plane layers: exactly the board's copper layers named by a `no_tracks` layer rule. A whole-board pour on a
    layer that may carry tracks (e.g. a GND fill on an inner signal layer) does not make it a plane."""
    cu = [ctx.b.GetLayerName(l) for l in netroute.copper_layers(ctx)]
    named = {lr.layer for lr in c.layers if lr.no_tracks}
    return [l for l in cu if l in named]


def net_layers(ctx, c, planes):
    """({net: [layer names]} for the nets whose allowed layers (layer rules, layers_allowed) are fewer than every
    non-plane copper layer, notes). Freerouting gets them as restricted classes."""
    signal = [ctx.b.GetLayerName(l) for l in netroute.copper_layers(ctx)
              if ctx.b.GetLayerName(l) not in planes]
    out, notes = {}, []
    for net in sorted({p.GetNetname() for p in ctx.pads if p.GetNetname()}):
        allowed = [l for l in netroute.net_layer_names(ctx, c, net) if l in signal]
        if not allowed:
            notes.append("%s: no copper layer allowed by the layer rules, Freerouting gets it unrestricted" % net)
        elif set(allowed) != set(signal):
            out[net] = allowed
    return out, notes


def _source_record(board):
    """The project board this run descends from: pcb-place's DIR/source.json when the input is its placed board
    (DIR/proj/<name>.kicad_pcb), else the input board itself, hashed now."""
    board = Path(board).resolve()
    rec = board.parent.parent / "source.json"
    if board.parent.name == "proj" and rec.is_file():
        try:
            d = json.loads(rec.read_text(encoding="utf-8"))
            if d.get("board") and d.get("sha256"):
                return {"board": d["board"], "sha256": d["sha256"], "via": str(rec)}
        except (OSError, ValueError):
            pass
    return {"board": str(board), "sha256": safewrite.file_hash(board)}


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
    # --neck 0: width per branch, no necks (ruling R28): the clean-up keeps every run at one width
    cmd += ["--pass-args", ("--keep " + ",".join(keep_refs) + " " if keep_refs else "") + "--neck 0"]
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
    L += ["- note: %s" % n for n in list(log.notes) + list(notes)]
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
    except SameWorkFolder as e:
        print("error: %s" % e, file=sys.stderr)
        return 2
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        print("route error: %s" % e, file=sys.stderr)
        md += ["## Run failed", "", "- %s: %s" % (type(e).__name__, e), ""]
        return 2
    finally:
        if md and work.is_dir():
            (work / "route.md").write_text("\n".join(md) + "\n", encoding="utf-8")


class SameWorkFolder(Exception):
    """--work is the folder the input board already lives in."""


def _run(a, work, md):
    board = Path(a.board)
    if not board.is_file():
        raise FileNotFoundError("board not found: %s" % board)
    if (work / "proj").resolve() == board.resolve().parent:
        raise SameWorkFolder("--work %s is the folder the input board already lives in (%s); give a new folder, "
                             "e.g. %s-route" % (work, board, work))
    c = cons.load_constraints(a.constraints)
    waivers = drc.load_waivers(a.waivers) if a.waivers else []
    g0 = gatectx.GateCtx(board)
    errs = cons.validate(c, g0.refs(), g0.nets(), cons.pad_table(g0.rc.fps))
    if errs:
        raise gate.StaleConstraints(errs)
    config.freerouting_exe()                                # fail before routing when Freerouting is missing
    source = _source_record(board)                          # before anything is copied
    work.mkdir(parents=True, exist_ok=True)
    proj_board = safewrite.scratch_copy(board, work)        # DIR/proj/<name>.kicad_pcb
    (work / "source.json").write_text(json.dumps({"board": source["board"], "sha256": source["sha256"]}, indent=2),
                                      encoding="utf-8")
    ctx = rc_common.Ctx(str(proj_board))
    netroute.view(ctx)
    planes = plane_layers(c, ctx)
    restrict, restrict_notes = net_layers(ctx, c, planes)
    # no part moves after the placement checkpoint: every footprint is kept in place by the clean-up
    keep_refs = list(dict.fromkeys([f.GetReference() for f in ctx.fps] + split_refs(a.keep)))
    md += ["# Route report", "", "- Board: `%s`" % board, "- Constraints: `%s`" % a.constraints,
          "- Routed board: `%s`" % proj_board,
          "- Source board: `%s`, sha256 `%s`%s (pass this hash to apply_candidate)"
          % (source["board"], source["sha256"], " (from %s)" % source["via"] if source.get("via") else ""),
          "- Plane layers (`no_tracks` layer rules): %s" % (", ".join(planes) or "none"),
          "- Freerouting layer restrictions: %s" % (", ".join("%s: %s" % (n, "/".join(l)) for n, l in
                                                             sorted(restrict.items())) or "none")]
    md += ["- note: %s" % n for n in restrict_notes] + [""]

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

    # stage 6: Freerouting. It is not deterministic: a run that leaves links open is repeated on the best result so
    # far (its new wiring is unlocked); the run with the fewest open links is kept, not the last one
    counts, best, fb, runs, stopped = [], None, ctx.b, [], None
    # every net at its trunk width in the DSN (ruling R28): GND and the pours at least 0.5 mm, never the class default
    g_view = netroute.view(ctx)
    trunks = {}
    for net in sorted(g_view.nets()):
        tw = netroute.trunk_width(ctx, c, net)
        if abs(tw - g_view.class_width(net)) > 1e-6:
            trunks[net] = tw
    for attempt in range(1, FREEROUTING_ATTEMPTS + 1):
        adir = work / ("freerouting-%d" % attempt)
        try:
            fr = freeroute.run(fb, adir, planes, passes=a.passes, timeout=a.freerouting_timeout, net_layers=restrict,
                           net_widths=trunks)
        except freeroute.FreeroutingStopped as e:
            # nothing to import from this run (Freerouting writes its session only at the end): keep the best earlier
            # run, or go on with the stages' copper; another run would most likely stop the same way
            stopped = (attempt, str(e))
            break
        counts.append(fr["unrouted"])
        runs.append((attempt, fr.get("progress") or {}))
        apath = adir / proj_board.name                      # each run's board, with the project file so classes load
        _save(fb, apath)
        shutil.copy2(proj_board.with_suffix(".kicad_pro"), apath.with_suffix(".kicad_pro"))
        if best is None or fr["unrouted"] < best[0]:
            best = (fr["unrouted"], attempt, apath, fr)
        if not fr["unrouted"]:
            break
        if fr["unrouted"] > best[0] and attempt < FREEROUTING_ATTEMPTS:
            fb = pn.LoadBoard(str(best[2]))                 # this run made it worse: retry from the best board
    md += ["## Stage 6: Freerouting", ""]
    for k, pg in runs:
        last, top = pg.get("last"), pg.get("best")
        md.append("- run %d: imported the session written after pass %s (%s); best pass %s; stopped: %s"
                  % (k, last[0] if last else "?",
                     "%d unrouted" % pg["final_unrouted"] if pg.get("final_unrouted") is not None else "count not logged",
                     "#%d with %d unrouted" % top if top else "?", pg.get("stop") or "finished (all routed or log silent)"))
    if stopped:
        md.append("- run %d imported nothing: %s" % stopped)
    if best is not None:
        shutil.copy2(best[2], proj_board)
        md += ["- unrouted connections after each run: %s" % ", ".join(map(str, counts)),
               "- kept run %d (fewest unrouted connections: %d)" % (best[1], best[0]),
               "- log tail:", "", "```", "\n".join(best[3]["log"].splitlines()[-8:]), "```", ""]
    else:
        md += ["- **no Freerouting result**: the board goes on with the copper of stages 1-5 only", ""]
    # stage 7: post-clean
    pc = freeroute.post_clean(proj_board, c, planes)
    md += ["## Post-clean", ""] + ["- %s: %s" % (k, pc[k]) for k in (
        "plane_tracks_removed", "pour_items_removed", "restored_nets", "dangling_removed", "dangling_left", "rounds")] + [""]
    # stage 7b: pads of plane nets still cut off from their plane (fill islands without a via) get a locked via
    jb = pn.LoadBoard(str(proj_board))
    n_join, cut = vias.connect_to_planes(jb, planes, trunks)
    freeroute._save_keep_project(jb, proj_board)
    md += ["## Plane joins", "", "- vias placed next to pads cut off from their plane: %d" % n_join]
    md += ["- **still cut off** (no room for a via within %g mm): %s" % (vias.PLANE_VIA_MAX_MM, ", ".join(cut))
           if cut else "- every pad of a plane net reaches its plane"] + [""]
    # stage 7c: width per branch on Freerouting's copper (ruling R28): every run at one width before the clean-up
    sn = widthsnap.snap(proj_board, c)
    md += ["## Width per branch", "", "- runs snapped after Freerouting: %d" % sn["snapped"]]
    md += ["- **could not reach its width** (clearance): %s %s at %s widths %s, wants %s" % x for x in sn["left"]]
    md.append("")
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
    sn = widthsnap.snap(proj_board, c)                       # the clean-up's copper too, then the branch table
    md += ["## Branch widths (width per branch; the currents assumed)", "",
           "- runs snapped after the clean-up: %d" % sn["snapped"]]
    md += ["- **could not reach its width** (clearance): %s %s at %s widths %s, wants %s" % x for x in sn["left"]]
    md += [""] + widthsnap.branch_md(sn["branches"]) + [""]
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

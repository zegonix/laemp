"""layout-gate CLI: score a KiCad board against constraints.yaml.

Usage: gate.py <board> --constraints c.yaml [--waivers w.yaml] [--stage routed] [--json out.json] [--md out.md]
       [--no-drc]
Exit 0 pass, 1 fail, 2 error, 3 incomplete (only skipped checks, i.e. --no-drc, remain unpassed)."""
import sys

sys.dont_write_bytecode = True
import argparse  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import tempfile  # noqa: E402
from pathlib import Path  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gatectx  # noqa: E402
from checks import courtyards, layers, loops, pours, proximity, routing, widths  # noqa: E402
from pcbkit import constraints as cons  # noqa: E402
from pcbkit import drc, safewrite  # noqa: E402
from pcbkit.results import CheckResult  # noqa: E402

NOISE = re.compile(r"memory leak|image handler")

def _loops_placement(g, c):
    return loops.check_loops(g, c, routed=False)


def _loops_routed(g, c):
    return loops.check_loops(g, c, routed=True)


CHECKS = {
    "placement": [_loops_placement, proximity.check_proximity, courtyards.check_courtyards, courtyards.check_outline],
    "routed": [widths.check_min_width, widths.check_mixed, routing.check_routing, layers.check_layers,
               _loops_routed, proximity.check_proximity, pours.check_pours, courtyards.check_courtyards,
               courtyards.check_outline],
}
DRC_STAGES = {"routed"}


def check_drc(board, waivers):
    """Absolute DRC gate on a scratch copy (refill + schematic parity). The input board is never written."""
    with tempfile.TemporaryDirectory(prefix="layout-gate-") as work:
        scratch = safewrite.scratch_copy(board, work)
        report = drc.run_drc(scratch, Path(work) / "drc.json", parity=True, refill=True)
    return drc.absolute_gate(report, waivers)


class StaleConstraints(Exception):
    """constraints.yaml names parts or nets the board does not have (or is otherwise invalid)."""

    def __init__(self, errors):
        self.errors = list(errors)
        super().__init__("constraints do not match the board (stale or invalid): " + "; ".join(self.errors))


def is_skipped(r):
    return "DRC skipped" in r.notes


def run_gate(board, c, waivers, stage, skip_drc=False):
    """Run every check of `stage`. Raises StaleConstraints before any check when the rules do not match the
    board. A skipped DRC is returned as a failed (passed=False) result noted "DRC skipped"."""
    if stage not in CHECKS:
        raise ValueError("unknown stage %r (expected one of %s)" % (stage, sorted(CHECKS)))
    board = Path(board)
    g = gatectx.GateCtx(board)
    errs = cons.validate(c, g.refs(), g.nets(), cons.pad_table(g.rc.fps))
    if errs:
        raise StaleConstraints(errs)
    results = [chk(g, c) for chk in CHECKS[stage]]
    if stage in DRC_STAGES:
        if skip_drc:
            results.append(CheckResult("drc", False, None, None, [], ["DRC skipped"]))
        else:
            results.append(check_drc(board, waivers))
    return results


def _fmt(v):
    if v is None:
        return "-"
    return ("%g" % round(v, 3)) if isinstance(v, float) else str(v)


def render_md(board, stage, results, c):
    L = ["# Layout gate report", "", "- Board: `%s`" % board, "- Stage: %s" % stage, ""]
    if any(is_skipped(r) for r in results):
        L += ["**DRC skipped** (--no-drc): the gate is incomplete and is not passed.", ""]
    if not results:
        L += ["No checks registered for stage %s." % stage, ""]
    L += ["| check | value | limit | pass |", "|---|---|---|---|"]
    for r in results:
        skipped = is_skipped(r)
        L.append("| %s | %s | %s | %s |" % (r.name, _fmt(r.value), _fmt(r.limit),
                                           "skipped" if skipped else ("yes" if r.passed else "NO")))
    L.append("")
    for r in results:
        if r.notes:
            L += ["Notes for %s:" % r.name] + ["- %s" % n for n in r.notes] + [""]
    for r in results:
        if r.passed or is_skipped(r):
            continue
        L += ["## %s: worst offenders (%d of %d)" % (r.name, min(10, len(r.offenders)), len(r.offenders)), ""]
        for o in r.offenders[:10]:
            at = "(%.2f, %.2f) mm" % (o.x, o.y) if o.x is not None and o.y is not None else "(no position)"
            L.append("- %s at %s%s" % (o.what, at, (": " + o.detail) if o.detail else ""))
        L.append("")
    L += ["## TBD currents", ""]
    L += ["- %s: current unknown, checked at net-class width" % n for n in c.tbd] or ["- none"]
    L.append("")
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("board")
    ap.add_argument("--constraints", required=True)
    ap.add_argument("--waivers")
    ap.add_argument("--stage", default="routed", choices=sorted(CHECKS))
    ap.add_argument("--json")
    ap.add_argument("--md")
    ap.add_argument("--no-drc", action="store_true", help="skip only the (slow) DRC check; noted in the report")
    a = ap.parse_args(argv)
    try:
        board = Path(a.board)
        if not board.is_file():
            raise FileNotFoundError("board not found: %s" % board)
        c = cons.load_constraints(a.constraints)
        waivers = drc.load_waivers(a.waivers) if a.waivers else []
        results = run_gate(board, c, waivers, a.stage, skip_drc=a.no_drc)
    except StaleConstraints as e:
        print("constraints do not match the board (stale or invalid):", file=sys.stderr)
        for m in e.errors:
            print("  " + m, file=sys.stderr)
        return 2
    except Exception as e:  # noqa: BLE001
        print("gate error: %s" % e, file=sys.stderr)
        return 2
    passed = all(r.passed for r in results)
    skipped = [r.name for r in results if is_skipped(r)]
    failed_real = [r for r in results if not r.passed and not is_skipped(r)]
    if not results:
        print("no checks registered for stage %s" % a.stage)
    for r in results:
        print("%-12s %-7s value=%s limit=%s" % (r.name, "skipped" if is_skipped(r) else ("ok" if r.passed else "FAIL"),
                                                _fmt(r.value), _fmt(r.limit)))
    if skipped:
        print("DRC skipped: gate incomplete")
    if a.json:
        Path(a.json).write_text(json.dumps({"board": str(board), "stage": a.stage, "passed": passed,
                                            "skipped": skipped, "tbd_currents": c.tbd, "checks": [r.to_dict() for r in results]},
                                           indent=1), encoding="utf-8")
    if a.md:
        Path(a.md).write_text(render_md(board, a.stage, results, c), encoding="utf-8")
    if failed_real:
        return 1
    return 3 if skipped else 0


if __name__ == "__main__":
    sys.exit(main())



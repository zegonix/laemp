"""Run the route clean-up passes on a scratch copy of a KiCad project and DRC-gate every pass.
Usage (KiCad's Python):
  python.exe -I run_cleanup.py <project>/<name>.kicad_pcb --work <scratch dir> [--passes ...] [pass options]

The original project is never written. The work folder gets:
  proj/            a copy of the project; proj/<name>.kicad_pcb is the candidate being tested
  accepted.kicad_pcb, the best board so far (copy this back to the project once you have checked it)
  step_<n>_<pass>.fixes.json / .drc.json, audit_before.json / audit_after.json, report.md, report.json
A pass is accepted only if DRC (zones refilled, schematic parity) shows no rise in any (severity, type) count,
in unconnected items or in parity issues. If a pass raises something, it is retried with the offending spots
excluded (up to --retries times) and otherwise rejected as a whole."""
import sys; sys.dont_write_bytecode = True
import argparse, datetime, glob, json, os, shutil, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import drc_gate

DEFAULT_PASSES = "tidy,vias,nudge,straighten,reroute,angles,tidy,unify,tidy"


def find_cli(arg):
    if arg:
        return arg
    cand = os.path.join(os.path.dirname(sys.executable), "kicad-cli.exe" if os.name == "nt" else "kicad-cli")
    return cand if os.path.exists(cand) else "kicad-cli"


def copy_project(board, dst):
    src = os.path.dirname(os.path.abspath(board)); name = os.path.splitext(os.path.basename(board))[0]
    os.makedirs(dst, exist_ok=True)
    for pat in (f"{name}.kicad_pcb", "*.kicad_pro", "*.kicad_sch", "*.kicad_sym", "*.kicad_dru", "*-lib-table"):
        for f in glob.glob(os.path.join(src, pat)):
            if os.path.basename(f).startswith("~"):
                continue
            shutil.copy2(f, dst)
    for d in glob.glob(os.path.join(src, "*.pretty")):
        if os.path.isdir(d):
            shutil.copytree(d, os.path.join(dst, os.path.basename(d)), dirs_exist_ok=True)
    return os.path.join(dst, f"{name}.kicad_pcb")


def run_drc(cli, board, out_json):
    sch = os.path.splitext(board)[0] + ".kicad_sch"
    cmd = [cli, "pcb", "drc", "--refill-zones", "--save-board", "--format", "json", "--severity-all", "-o", out_json]
    if os.path.exists(sch):
        cmd.insert(3, "--schematic-parity")
    r = subprocess.run(cmd + [board], capture_output=True, text=True)
    if not os.path.exists(out_json):
        raise RuntimeError(f"DRC failed: {r.stdout}\n{r.stderr}")
    return drc_gate.load(out_json)


def py(script, *args):
    r = subprocess.run([sys.executable, "-I", "-W", "ignore", os.path.join(HERE, script)] + [str(a) for a in args],
                       capture_output=True, text=True)
    out = "\n".join(l for l in (r.stdout + r.stderr).splitlines() if "memory leak" not in l and "image handler" not in l)
    if r.returncode != 0:
        raise RuntimeError(f"{script} failed:\n{out}")
    return out.strip()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("board")
    ap.add_argument("--work", help="scratch folder (default: a new folder in the system temp dir)")
    ap.add_argument("--passes", default=DEFAULT_PASSES)
    ap.add_argument("--retries", type=int, default=3)
    ap.add_argument("--kicad-cli")
    ap.add_argument("--no-nudge", action="store_true", help="never move parts")
    ap.add_argument("--pass-args", default="", help="extra options for route_fix.py, e.g. \"--keep D*,U1 --max-move 0.5\"")
    a = ap.parse_args()
    cli = find_cli(a.kicad_cli)
    work = a.work or os.path.join(tempfile.gettempdir(), "route-cleanup-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S"))
    os.makedirs(work, exist_ok=True)
    cand = copy_project(a.board, os.path.join(work, "proj"))
    accepted = os.path.join(work, "accepted.kicad_pcb")
    base_drc_json = os.path.join(work, "step_0_baseline.drc.json")
    before = run_drc(cli, cand, base_drc_json)
    shutil.copy2(cand, accepted)
    print("baseline DRC:", drc_gate.summary_line(before))
    py("route_audit.py", cand, "--json", os.path.join(work, "audit_before.json"))
    extra = a.pass_args.split() if a.pass_args else []
    passes = [p for p in a.passes.split(",") if p and not (a.no_nudge and p == "nudge")]
    steps, cur = [], before
    for n, name in enumerate(passes, 1):
        avoid_file = os.path.join(work, f"step_{n}_{name}.avoid.json"); avoid = []
        result = {"step": n, "pass": name, "status": "rejected", "attempts": 0}
        for attempt in range(a.retries + 1):
            shutil.copy2(accepted, cand)
            json.dump(avoid, open(avoid_file, "w"))
            fx_json = os.path.join(work, f"step_{n}_{name}.fixes.json")
            msg = py("route_fix.py", cand, "--pass", name, "--fixes", fx_json, "--avoid", avoid_file, *extra)
            fx = json.load(open(fx_json, encoding="utf-8"))
            result.update({"attempts": attempt + 1, "applied": fx["applied"], "blocked": fx["blocked"], "message": msg})
            if fx["applied"] == 0:
                result["status"] = "nothing to do"; break
            after = run_drc(cli, cand, os.path.join(work, f"step_{n}_{name}.drc.json"))
            gate = drc_gate.compare(cur, after)
            result["gate"] = {k: v for k, v in gate.items() if k != "new_points"}
            if gate["ok"]:
                shutil.copy2(cand, accepted); cur = after
                result["status"] = "accepted"; result["fixes"] = fx["fixes"]; break
            if not gate["new_points"]:
                break                                         # nothing to localise: give up on this pass
            avoid += gate["new_points"]
        print(f"step {n} {name}: {result['status']} ({result.get('applied', 0)} fixes, {result['attempts']} attempt(s))")
        steps.append(result)
    shutil.copy2(accepted, cand)
    final = run_drc(cli, cand, os.path.join(work, "final.drc.json"))
    shutil.copy2(cand, accepted)                              # keep the refilled zones
    py("route_audit.py", cand, "--json", os.path.join(work, "audit_after.json"))
    write_report(work, a.board, before, final, steps)
    print("final DRC:", drc_gate.summary_line(final))
    print("accepted board:", accepted)
    print("same board inside its project copy (use this one for audits/renders, it has the net classes):", cand)
    print("report:", os.path.join(work, "report.md"))


def write_report(work, board, before, final, steps):
    ab = json.load(open(os.path.join(work, "audit_before.json"), encoding="utf-8"))
    aa = json.load(open(os.path.join(work, "audit_after.json"), encoding="utf-8"))
    sys.path.insert(0, HERE)
    from route_audit import SUMMARY_KEYS
    L = [f"# Route clean-up report", "", f"- Board: `{board}`", f"- Work folder: `{work}`",
         f"- Accepted board: `{os.path.join(work, 'accepted.kicad_pcb')}` (identical copy with its project: "
         f"`{os.path.join(work, 'proj', os.path.basename(board))}`; audit and render that one so net classes load)", "",
         "## DRC", "", "| | Before | After |", "|---|---|---|",
         f"| Summary | {drc_gate.summary_line(before)} | {drc_gate.summary_line(final)} |", "",
         "## Routing metrics", "", "| Metric | Before | After |", "|---|---|---|"]
    L += [f"| {k} | {ab[k]} | {aa[k]} |" for k in SUMMARY_KEYS]
    L += ["", "## Passes", "", "| Step | Pass | Status | Fixes | Attempts | Gate |", "|---|---|---|---|---|---|"]
    for s in steps:
        gate = s.get("gate", {})
        g = "ok" if gate.get("ok") else (", ".join(f"{k} {v[0]}->{v[1]}" for k, v in gate.get("rose", {}).items())
                                         or (f"unconnected {gate['unconnected']}" if gate else "-"))
        L.append(f"| {s['step']} | {s['pass']} | {s['status']} | {s.get('applied', 0)} | {s['attempts']} | {g} |")
    moves = [f for s in steps if s["status"] == "accepted" for f in s.get("fixes", []) if f["kind"] == "move-part"]
    if moves:
        L += ["", "## Parts moved", ""] + [f"- {m['detail']}" for m in moves]
    blocked = {}
    for s in steps:
        if s["pass"] == "unify":
            for b in s.get("blocked", []):
                blocked[(b["net"], tuple(b["at"]))] = b
    if blocked:
        L += ["", "## Traces left mixed or below class width (need manual routing)", "",
              "| Net | Layer | Widths | Where (mm) | Why |", "|---|---|---|---|---|"]
        L += [f"| {b['net']} | {b['layer']} | {b['widths']} | {b['at']} | {b['why']} |" for b in blocked.values()]
    L += ["", "## Remaining items to look at", ""]
    for name, title in (("detours", "Detours"), ("hops", "Via hops"), ("sharp", "Sharp corners"), ("free", "Dangling ends")):
        items = aa["details"].get(name, [])
        if items:
            L.append(f"- {title}: " + "; ".join(f"{x['net']} at {x['at']}" for x in items[:12]) + (" ..." if len(items) > 12 else ""))
    open(os.path.join(work, "report.md"), "w", encoding="utf-8").write("\n".join(L) + "\n")
    json.dump({"before": drc_gate.summary_line(before), "after": drc_gate.summary_line(final), "steps": steps,
               "audit_before": {k: ab[k] for k in SUMMARY_KEYS}, "audit_after": {k: aa[k] for k in SUMMARY_KEYS}},
              open(os.path.join(work, "report.json"), "w", encoding="utf-8"), indent=1)


if __name__ == "__main__":
    main()

"""Compare two kicad-cli DRC JSON reports. A candidate passes only if no (severity, type) count rises and the
unconnected and schematic-parity counts do not rise.
Usage: drc_gate.py before.json after.json   (exit code 0 = pass, 1 = fail)"""
import json, sys
from collections import Counter


def load(path):
    d = json.load(open(path, encoding="utf-8"))
    return {"violations": d.get("violations", []), "unconnected": d.get("unconnected_items", []),
            "parity": d.get("schematic_parity", [])}


def counts(d):
    return Counter((v.get("severity"), v.get("type")) for v in d["violations"])


def positions(v):
    return [(round(i["pos"]["x"] / 0.05) * 0.05, round(i["pos"]["y"] / 0.05) * 0.05) for i in v.get("items", []) if "pos" in i]


def compare(before, after):
    cb, ca = counts(before), counts(after)
    rose = {f"{k[0]}:{k[1]}": [cb.get(k, 0), n] for k, n in ca.items() if n > cb.get(k, 0)}
    unc = [len(before["unconnected"]), len(after["unconnected"])]
    par = [len(before["parity"]), len(after["parity"])]
    old = {(v.get("type"), p) for v in before["violations"] + before["unconnected"] for p in positions(v)}
    rose_types = {k.split(":", 1)[1] for k in rose}
    pts = []
    for v in after["violations"] + (after["unconnected"] if unc[1] > unc[0] else []):
        if v in after["unconnected"] or v.get("type") in rose_types:
            for p in positions(v):
                if (v.get("type"), p) not in old:
                    pts.append([round(p[0], 3), round(p[1], 3)])
    ok = not rose and unc[1] <= unc[0] and par[1] <= par[0]
    return {"ok": ok, "rose": rose, "unconnected": unc, "parity": par, "new_points": pts,
            "errors": sum(n for k, n in ca.items() if k[0] == "error"),
            "warnings": sum(n for k, n in ca.items() if k[0] == "warning")}


def summary_line(d):
    c = counts(d)
    err = sum(n for k, n in c.items() if k[0] == "error")
    warn = sum(n for k, n in c.items() if k[0] == "warning")
    return f"{err} errors, {warn} warnings, {len(d['unconnected'])} unconnected, {len(d['parity'])} parity"


if __name__ == "__main__":
    r = compare(load(sys.argv[1]), load(sys.argv[2]))
    print(json.dumps({k: v for k, v in r.items() if k != "new_points"}, indent=1), f"\nnew points: {len(r['new_points'])}")
    sys.exit(0 if r["ok"] else 1)

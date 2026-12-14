"""kicad-cli DRC wrapper and the absolute (waiver-only) gate."""
import json
import re
import subprocess
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import yaml

from . import config
from .results import CheckResult, Offender

sys.dont_write_bytecode = True

NOISE = re.compile(r"memory leak|image handler")
# the spec requires 0 of these whatever waivers.yaml says
NEVER_WAIVED = {"unconnected", "parity", "unconnected_items", "schematic_parity"}


@dataclass
class Waiver:
    type: str
    count: int
    ref: Optional[str]
    note: str


def run_drc(board, out_json, parity=True, refill=False, timeout=600):
    cmd = [str(config.kicad_cli()), "pcb", "drc"]
    if parity:
        cmd.append("--schematic-parity")
    if refill:
        cmd += ["--refill-zones", "--save-board"]
    cmd += ["--format", "json", "--severity-all", "-o", str(out_json), str(board)]
    out_json = Path(out_json)
    out_json.unlink(missing_ok=True)   # never judge a board by a stale report
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        out_json.unlink(missing_ok=True)
        raise RuntimeError("kicad-cli DRC timed out after %s s" % timeout)
    if not out_json.is_file():
        msg = "\n".join(l for l in (proc.stdout + proc.stderr).splitlines() if not NOISE.search(l))
        raise RuntimeError("kicad-cli DRC failed (exit %s), no report written: %s" % (proc.returncode, msg))
    with open(out_json, encoding="utf-8") as f:
        return json.load(f)


def load_waivers(path):
    path = Path(path)
    if not path.is_file():
        return []
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    items = data.get("waivers", data) if isinstance(data, dict) else data
    return [Waiver(str(w["type"]), int(w.get("count", 1)), w.get("ref"), str(w.get("note", ""))) for w in items or []]


def _pos(item):
    items = item.get("items") or []
    p = items[0].get("pos") if items else None
    return (p.get("x"), p.get("y")) if p else (None, None)


def _desc(item):
    d = item.get("description", "")
    ents = [i.get("description", "") for i in item.get("items") or []]
    return "; ".join(x for x in [d] + ents if x)


def absolute_gate(report, waivers):
    """Pass only when every violation / unconnected / parity item is covered by a waiver count."""
    groups = defaultdict(list)
    for v in report.get("violations", []):
        groups[v.get("type", "unknown")].append(v)
    groups["unconnected"] += report.get("unconnected_items", [])
    groups["parity"] += report.get("schematic_parity", [])
    allowed = Counter()
    notes = []
    for w in waivers:
        if w.type in NEVER_WAIVED:
            notes.append("waiver for %s ignored: the gate requires 0 unconnected and 0 parity items" % w.type)
            continue
        allowed[w.type] += w.count
    offenders = []
    for typ, items in groups.items():
        extra = items[allowed[typ]:] if allowed[typ] else items
        for it in extra:
            x, y = _pos(it)
            offenders.append(Offender(typ, x, y, _desc(it)))
        if allowed[typ] and len(items) < allowed[typ]:
            notes.append("waiver for %s allows %d, only %d present" % (typ, allowed[typ], len(items)))
    total_waived = sum(min(allowed[t], len(i)) for t, i in groups.items())
    if total_waived:
        notes.append("%d item(s) waived" % total_waived)
    return CheckResult("drc", not offenders, len(offenders), 0, offenders, notes)
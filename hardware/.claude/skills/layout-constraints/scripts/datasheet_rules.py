"""Merge agent-written datasheet rules (datasheet_rules.yaml) into a Constraints object."""
import sys
from pathlib import Path

import yaml

sys.dont_write_bytecode = True

from pcbkit.constraints import HeatCopper, KeepApart, KeepNear, Source

KINDS = ("keep_near", "keep_apart", "loop_target", "heat_copper")


def _entries(path):
    path = Path(path)
    if not path.is_file():
        return []
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    except yaml.YAMLError as ex:
        raise ValueError("datasheet_rules.yaml: cannot parse YAML (%s)" % str(ex).replace("\n", " "))
    if isinstance(data, dict):
        data = data.get("rules") or []
    if not isinstance(data, list):
        raise ValueError("datasheet_rules.yaml must be a list of rules")
    return data


def _replace(items, keep, new):
    """Drop the heuristic rules the datasheet rule conflicts with; user/datasheet rules stay beside it."""
    kept = []
    for old in items:
        if keep(old):
            kept.append(old)
        elif old.source and old.source.kind != "heuristic":
            kept.append(old)
    return kept + [new]


def apply(c, path, refs=None, pad_ok=None):
    """Merge rules from path. Returns (applied descriptions, error strings).

    refs: refs on the board (None skips the check); pad_ok(ref, pad) -> bool (None skips the check).
    Rules with a bad ref/pad, a missing source or missing value are skipped and reported.
    """
    applied, errors = [], []

    def bad_ref(i, r):
        if r is None or (refs is not None and r not in refs):
            errors.append("datasheet rule %d: unknown part '%s' (not on the board)" % (i, r))
            return True
        return False

    def bad_pad(i, r, p):
        if p is None or (pad_ok is not None and not pad_ok(r, str(p))):
            errors.append("datasheet rule %d: %s has no pad %s on the board" % (i, r, p))
            return True
        return False

    for i, e in enumerate(_entries(path), 1):
        if not isinstance(e, dict) or e.get("kind") not in KINDS:
            errors.append("datasheet rule %d: kind must be one of %s" % (i, ", ".join(KINDS)))
            continue
        kind, text = e["kind"], str(e.get("source") or "").strip()
        if not text:
            errors.append("datasheet rule %d (%s): no source (expected '<MPN> datasheet p.<n>')" % (i, kind))
            continue
        src = Source("datasheet", text)
        try:
            if kind == "keep_near":
                ref, to_ref, pad = e.get("ref"), e.get("to_ref"), e.get("to_pad")
                if bad_ref(i, ref) | bad_ref(i, to_ref) or bad_pad(i, to_ref, pad):
                    continue
                new = KeepNear(ref, to_ref, str(pad), float(e["max_mm"]), src)
                c.keep_near = _replace(c.keep_near, lambda o: (o.ref, o.to_ref) != (ref, to_ref), new)
            elif kind == "keep_apart":
                a, b = e.get("a"), e.get("b")
                refs_in = [x for x in (a, b) if not str(x).startswith("net:")]
                if any(bad_ref(i, x) for x in refs_in):
                    continue
                new = KeepApart(a, b, float(e["min_mm"]), src)
                c.keep_apart = _replace(c.keep_apart, lambda o: {o.a, o.b} != {a, b}, new)
            elif kind == "loop_target":
                target = e.get("block") or e.get("loop")
                loop = next((lp for lp in c.loops if target in (lp.id, lp.block)), None)
                if loop is None:
                    errors.append("datasheet rule %d: no switching loop for '%s'" % (i, target))
                    continue
                if "max_area_mm2" not in e and "max_sw_len_mm" not in e:
                    errors.append("datasheet rule %d: loop_target needs max_area_mm2 or max_sw_len_mm" % i)
                    continue
                if "max_area_mm2" in e:
                    loop.max_area_mm2 = float(e["max_area_mm2"])
                if "max_sw_len_mm" in e:
                    loop.max_sw_len_mm = float(e["max_sw_len_mm"])
                loop.source = src
            else:
                ref, pad = e.get("ref"), e.get("pad")
                if bad_ref(i, ref) or bad_pad(i, ref, pad):
                    continue
                new = HeatCopper(ref, str(pad), float(e["min_area_mm2"]), int(e.get("vias", 0)), src)
                c.heat = [h for h in c.heat if (h.ref, h.pad) != (ref, str(pad))] + [new]
        except (KeyError, TypeError, ValueError) as ex:
            errors.append("datasheet rule %d (%s): missing or bad value (%s)" % (i, kind, ex))
            continue
        applied.append("%s: %s" % (kind, text))
    return applied, errors


def merge(c, path, refs=None, pad_ok=None):
    """Apply the rules in path to c; return the list of errors."""
    return apply(c, path, refs, pad_ok)[1]

import sys
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import List, Optional, Tuple

import yaml

sys.dont_write_bytecode = True

SOURCE_KINDS = {"datasheet", "standard", "heuristic", "user"}


@dataclass
class Source:
    kind: str
    ref: str


@dataclass
class Block:
    id: str
    kind: str
    anchor: str
    members: List[str]
    side: Optional[str]
    source: Optional[Source]


@dataclass
class Loop:
    id: str
    block: str
    pads: List[Tuple[str, str]]
    max_area_mm2: float
    sw_net: Optional[str]
    max_sw_len_mm: float
    source: Optional[Source]


@dataclass
class NetRule:
    net: str
    current_a: Optional[float]
    min_width_mm: float
    layers_allowed: Optional[List[str]]
    pour: bool
    source: Optional[Source]


@dataclass
class KeepNear:
    """`ref` within `max_mm` of a pad of `to_ref`. `to_pads` (optional) is a target pad set, e.g. every VIN pad of a
    regulator: the distance is then measured to the nearest of them, and `to_pad` is its first entry (kept so a rule
    always names one pad). Without `to_pads` the target is `to_pad` alone."""
    ref: str
    to_ref: str
    to_pad: str
    max_mm: float
    source: Optional[Source]
    to_pads: Optional[List[str]] = None

    def target_pads(self):
        """Pad numbers (str) the distance is measured to: `to_pads` when given, else [`to_pad`]."""
        return [str(p) for p in self.to_pads] if self.to_pads else [str(self.to_pad)]

    def target_label(self):
        """'U1.10' or, for a pad set, 'U1.9/10/11/12'."""
        return "%s.%s" % (self.to_ref, "/".join(self.target_pads()))


@dataclass
class KeepApart:
    a: str
    b: str
    min_mm: float
    source: Optional[Source]


@dataclass
class LayerRule:
    layer: str
    no_tracks: bool
    forbidden_netclasses: List[str]
    source: Optional[Source]


@dataclass
class PourRule:
    net: str
    layers: List[str]
    min_neck_mm: float
    feeds_blocks: List[str]
    one_piece: bool
    priority: int
    source: Optional[Source]
    # the layers that must be one piece (e.g. only the solid In1.Cu plane); None: `one_piece` holds for every layer.
    # On the other layers the fill may be pieces, as long as every piece with a pad reaches a one-piece layer.
    one_piece_layers: Optional[List[str]] = None

    def one_piece_on(self, layer):
        """True when the fill on `layer` must be one piece."""
        if self.one_piece_layers is not None:
            return layer in self.one_piece_layers
        return bool(self.one_piece)


@dataclass
class HeatCopper:
    ref: str
    pad: str
    min_area_mm2: float
    vias: int
    source: Optional[Source]


@dataclass
class Constraints:
    board: str
    flow: List[str] = field(default_factory=list)
    blocks: List[Block] = field(default_factory=list)
    loops: List[Loop] = field(default_factory=list)
    nets: List[NetRule] = field(default_factory=list)
    keep_near: List[KeepNear] = field(default_factory=list)
    keep_apart: List[KeepApart] = field(default_factory=list)
    layers: List[LayerRule] = field(default_factory=list)
    pours: List[PourRule] = field(default_factory=list)
    heat: List[HeatCopper] = field(default_factory=list)
    fixed: List[str] = field(default_factory=list)
    # anchors of switching regulators for which no loop rule exists: the gate's loops check fails on each of them
    loops_unknown: List[str] = field(default_factory=list)

    @property
    def tbd(self):
        return [n.net for n in self.nets if n.current_a is None]


_PLAIN_LISTS = ("flow", "fixed", "loops_unknown")

# section name in the file -> rule dataclass
_SECTIONS = {
    "blocks": Block, "loops": Loop, "nets": NetRule, "keep_near": KeepNear,
    "keep_apart": KeepApart, "layers": LayerRule, "pours": PourRule, "heat": HeatCopper,
}


def _plain(value):
    """Convert to YAML-safe builtins (tuples -> lists)."""
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


def save_constraints(c, path):
    data = _plain(asdict(c))
    for k in data.get("keep_near") or []:
        if k.get("to_pads") is None:
            k.pop("to_pads", None)                  # single-pad rules keep their old shape in the file
    for p in data.get("pours") or []:
        if p.get("one_piece_layers") is None:
            p.pop("one_piece_layers", None)         # so do pours without per-layer one-piece rules
    Path(path).write_text(
        yaml.safe_dump(data, sort_keys=False, default_flow_style=False, allow_unicode=True),
        encoding="utf-8")


def _build(cls, d):
    kwargs = {}
    for f in fields(cls):
        v = d.get(f.name)
        if f.name == "source":
            v = Source(**v) if isinstance(v, dict) else None
        elif f.name == "pads" and isinstance(v, list):
            v = [tuple(p) if isinstance(p, list) else p for p in v]
        kwargs[f.name] = v
    return cls(**kwargs)


def load_constraints(path):
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    kwargs = {"board": data.get("board", "")}
    for name in _PLAIN_LISTS:
        kwargs[name] = list(data.get(name) or [])
    for name, cls in _SECTIONS.items():
        kwargs[name] = [_build(cls, d) for d in (data.get(name) or [])]
    return Constraints(**kwargs)


_NULLABLE = {"current_a", "layers_allowed", "side", "sw_net", "to_pads", "one_piece_layers"}
_LIST_FIELDS = {"members", "pads", "feeds_blocks", "layers", "forbidden_netclasses", "to_pads", "one_piece_layers"}


def _lst(v):
    return v if isinstance(v, (list, tuple)) else []


def validate(c, board_refs, board_nets, board_pads=None):
    """Return error strings; empty list means valid. Never raises on a loaded file.

    board_pads: optional {ref: set of pad numbers}; when given, the pads named by loops, keep_near.to_pad / to_pads and
    heat.pad
    must exist on the board (a stale pad is named as REF.PAD)."""
    errs = []

    for section in _SECTIONS:
        for i, rule in enumerate(getattr(c, section) or []):
            for f in fields(rule):
                if f.name == "source":
                    continue
                v = getattr(rule, f.name)
                if v is None and f.name not in _NULLABLE:
                    errs.append(f"missing field {section}[{i}].{f.name}")
                elif (f.name in _LIST_FIELDS and v is not None
                      and not isinstance(v, (list, tuple))):
                    errs.append(f"field {section}[{i}].{f.name} must be a list")
    for name in _PLAIN_LISTS:
        v = getattr(c, name)
        if v is not None and not isinstance(v, list):
            errs.append(f"field {name} must be a list")

    def src(where, rule):
        s = rule.source
        if s is None:
            errs.append(f"{where}: rule has no source")
        elif s.kind not in SOURCE_KINDS:
            errs.append(f"{where}: source kind '{s.kind}' is not one of "
                        f"{sorted(SOURCE_KINDS)}")

    def ref(where, r):
        if r is None:
            return
        if r not in board_refs:
            errs.append(f"{where}: unknown part '{r}' (not on the board)")

    def net(where, n):
        if n is None:
            return
        if n not in board_nets:
            errs.append(f"{where}: unknown net '{n}' (not on the board)")

    def pad(where, r, num):
        if board_pads is None or r is None or num is None or r not in board_refs:
            return                                  # unknown refs are reported by ref()
        if str(num) not in board_pads.get(r, ()):
            errs.append(f"{where}: stale pad {r}.{num} (the part has no such pad on the board)")

    def side(where, s):
        if s is None:
            return
        if isinstance(s, str) and s.startswith("net:"):
            net(where, s[4:])
        else:
            ref(where, s)

    for b in c.blocks:
        w = f"block {b.id}"
        src(w, b)
        ref(w + " anchor", b.anchor)
        for m in _lst(b.members):
            ref(w + " member", m)
    for lp in c.loops:
        w = f"loop {lp.id}"
        src(w, lp)
        for j, p in enumerate(_lst(lp.pads)):
            if (not isinstance(p, (list, tuple)) or len(p) != 2
                    or not all(isinstance(x, str) for x in p)):
                errs.append(f"{w}: malformed pad entry pads[{j}] {p!r} "
                            "(expected [ref, pad_number])")
                continue
            ref(w + " pad", p[0])
            pad(w, p[0], p[1])
        if lp.sw_net:
            net(w + " sw_net", lp.sw_net)
    for n in c.nets:
        w = f"net rule {n.net}"
        src(w, n)
        net(w, n.net)
    for k in c.keep_near:
        w = f"keep_near {k.ref}->{k.to_ref}"
        src(w, k)
        ref(w, k.ref)
        ref(w, k.to_ref)
        pad(w, k.to_ref, k.to_pad)
        for p in _lst(k.to_pads):
            if str(p) != str(k.to_pad):
                pad(w, k.to_ref, p)
    for k in c.keep_apart:
        w = f"keep_apart {k.a} / {k.b}"
        src(w, k)
        side(w, k.a)
        side(w, k.b)
    for lr in c.layers:
        src(f"layer rule {lr.layer}", lr)
    for p in c.pours:
        w = f"pour {p.net}"
        src(w, p)
        net(w, p.net)
        for ly in _lst(getattr(p, "one_piece_layers", None)):
            if ly not in _lst(p.layers):
                errs.append(f"{w}: one_piece_layers names {ly}, not one of its layers {list(_lst(p.layers))}")
    for h in c.heat:
        w = f"heat {h.ref}"
        src(w, h)
        ref(w, h.ref)
        pad(w, h.ref, h.pad)
    for r in _lst(c.fixed):
        ref("fixed", r)
    for r in _lst(c.loops_unknown):
        ref("loops_unknown", r)
    return errs


def pad_table(footprints):
    """{ref: set of pad numbers} of pcbnew footprints, the `board_pads` argument of validate()."""
    out = {}
    for f in footprints:
        out.setdefault(f.GetReference(), set()).update(str(p.GetNumber()) for p in f.Pads())
    return out


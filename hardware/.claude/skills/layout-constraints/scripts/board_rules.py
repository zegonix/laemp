"""Reader for the user-authored <project>/layout/board_rules.yaml."""
import sys
from pathlib import Path

import yaml

sys.dont_write_bytecode = True

from pcbkit.constraints import LayerRule, PourRule, Source

SOURCE = Source("user", "board_rules.yaml")
DEFAULT_NECK_MM = 1.0


def _section(data, name, kind):
    v = data.get(name)
    if v is None:
        return {} if kind is dict else []
    if not isinstance(v, kind):
        raise ValueError("board_rules.yaml: '%s' must be a %s" % (name, "mapping" if kind is dict else "list"))
    return v


def _items(data, name):
    out = _section(data, name, list)
    for i, d in enumerate(out):
        if not isinstance(d, dict):
            raise ValueError("board_rules.yaml: %s[%d] must be a mapping" % (name, i))
    return out


def _need(d, name, key):
    if d.get(key) is None:
        raise ValueError("board_rules.yaml: %s entry %r has no '%s'" % (name, d, key))
    return d[key]


def load(path):
    """Dict with currents {net: amps|None}, layers [LayerRule], pours [PourRule], sides {block: side},
    sensitive [ref], fixed [ref]. A missing file gives the empty result."""
    path = Path(path)
    data = {}
    if path.is_file():
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as ex:
            raise ValueError("board_rules.yaml: cannot parse YAML (%s)" % str(ex).replace("\n", " "))
        if not isinstance(data, dict):
            raise ValueError("board_rules.yaml must be a mapping")
    currents = {}
    for net, v in _section(data, "currents", dict).items():
        if v is None or (isinstance(v, str) and v.strip().upper() == "TBD"):
            currents[str(net)] = None
        else:
            try:
                currents[str(net)] = float(v)
            except (TypeError, ValueError):
                raise ValueError("board_rules.yaml: currents['%s'] must be a number or TBD, got %r" % (net, v))
    try:
        layers = [LayerRule(layer=_need(d, "layers", "layer"), no_tracks=bool(d.get("no_tracks", False)),
                            forbidden_netclasses=list(d.get("forbidden_netclasses") or []), source=SOURCE)
                  for d in _items(data, "layers")]
        pours = [PourRule(net=_need(d, "pours", "net"), layers=list(_need(d, "pours", "layers")),
                          min_neck_mm=float(d.get("min_neck_mm", DEFAULT_NECK_MM)),
                          feeds_blocks=list(d.get("feeds_blocks") or []),
                          one_piece=bool(d.get("one_piece", True)), priority=int(d.get("priority", 0)),
                          source=SOURCE)
                 for d in _items(data, "pours")]
    except (TypeError, ValueError) as ex:
        if str(ex).startswith("board_rules.yaml"):
            raise
        raise ValueError("board_rules.yaml: bad value in layers/pours (%s)" % ex)
    return {"currents": currents, "layers": layers, "pours": pours,
            "sides": {str(k): v for k, v in _section(data, "sides", dict).items()},
            "sensitive": list(_section(data, "sensitive", list)),
            "fixed": list(_section(data, "fixed", list))}

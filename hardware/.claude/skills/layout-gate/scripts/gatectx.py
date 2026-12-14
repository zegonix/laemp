"""Gate context: one loaded board plus lookups shared by all checks."""
import fnmatch
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
_SKILLS = Path(__file__).resolve().parents[2]
for _p in (_SKILLS / "_pcbkit", _SKILLS / "kicad-route-cleanup" / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import pcbnew as pn  # noqa: E402
import rc_common  # noqa: E402
import route_audit  # noqa: E402

FALLBACK_EDGE_CLEARANCE_MM = 0.5


class GateCtx:
    def __init__(self, board_path, neck=1.2):
        self.path = Path(board_path)
        self.neck = neck
        self.rc = rc_common.Ctx(str(self.path))
        self.board = self.rc.b
        self._audit = None
        self._chains = None
        self._ncmap = None

    @classmethod
    def from_board(cls, board, board_path, rc=None, neck=1.2):
        """A context over an already loaded board (no second load). `rc` is the rc_common.Ctx the board came from, if
        any; without it the lookups that read rc (refs, pad, pads_of_net, tracks_of_net, class_width, audit, chains)
        are unavailable, while netclass_of (reads the .kicad_pro next to board_path) and layer_id work."""
        g = cls.__new__(cls)
        g.path = Path(board_path)
        g.neck = neck
        g.rc = rc
        g.board = board
        g._audit = None
        g._chains = None
        g._ncmap = None
        return g

    # ---- lookups -----------------------------------------------------------------------------
    def refs(self):
        return {f.GetReference() for f in self.rc.fps}

    def nets(self):
        return {n.GetNetname() for n in self.board.GetNetInfo().NetsByNetcode().values() if n.GetNetname()}

    def pad(self, ref, num):
        for f in self.rc.fps:
            if f.GetReference() == ref:
                p = f.FindPadByNumber(str(num))
                if p is not None:
                    return p
        raise KeyError("pad %s.%s not on the board" % (ref, num))

    def pads_of_net(self, net):
        return [p for p in self.rc.pads if p.GetNetname() == net]

    def tracks_of_net(self, net):
        return [t for t in self.rc.tracks() if t.GetNetname() == net]

    def netclass_of(self, net):
        """Net class name of a net from the .kicad_pro (explicit assignment, then pattern, else Default).
        Needed because LoadBoard under -I does not apply project net classes."""
        if self._ncmap is None:
            self._ncmap = ({}, [])
            pro = self.path.with_suffix(".kicad_pro")
            if pro.is_file():
                ns = json.loads(pro.read_text(encoding="utf-8")).get("net_settings", {})
                for k, v in (ns.get("netclass_assignments") or {}).items():
                    self._ncmap[0][k] = v[0] if isinstance(v, list) and v else v
                self._ncmap[1].extend((p["pattern"], p["netclass"]) for p in ns.get("netclass_patterns") or [])
        exact, pats = self._ncmap
        if net in exact:
            return exact[net]
        for pat, cls in pats:
            if fnmatch.fnmatchcase(net, pat):
                return cls
        return "Default"

    def class_width(self, net):
        cl = self.rc.classes.get(self.netclass_of(net), self.rc.classes["Default"])
        return float(cl.get("track_width") or 0.2)

    def edge_clearance_mm(self):
        """Copper-to-edge clearance: the project's rule (.kicad_pro), else the board's design settings, else 0.5 mm."""
        pro = self.path.with_suffix(".kicad_pro")
        if pro.is_file():
            try:
                v = json.loads(pro.read_text(encoding="utf-8"))["board"]["design_settings"]["rules"][
                    "min_copper_edge_clearance"]
                if v and float(v) > 0:
                    return float(v)
            except (KeyError, ValueError, TypeError):
                pass
        v = pn.ToMM(self.board.GetDesignSettings().m_CopperEdgeClearance)
        return v if v > 0 else FALLBACK_EDGE_CLEARANCE_MM

    def board_area(self):
        """Edge.Cuts interior deflated by the copper-to-edge clearance, or None when there is no closed outline."""
        area = pn.SHAPE_POLY_SET()
        if not self.board.GetBoardPolygonOutlines(area, True) or area.OutlineCount() == 0:
            return None
        area.Deflate(int(round(pn.FromMM(self.edge_clearance_mm()))), pn.CORNER_STRATEGY_CHAMFER_ALL_CORNERS,
                     int(round(pn.FromMM(0.01))))
        return area

    def layer_id(self, name):
        """Layer id, or -1 when the board has no such (enabled) layer."""
        lid = self.board.GetLayerID(name)
        if lid < 0 or not self.board.IsLayerEnabled(lid):
            return -1
        return lid

    # ---- cached analyses (reuse kicad-route-cleanup) -----------------------------------------
    def audit(self):
        if self._audit is None:
            self._audit = route_audit.audit(str(self.path), self.neck)
        return self._audit

    def chains(self):
        if self._chains is None:
            self._chains = self.rc.build_graph().chains()
        return self._chains

    def is_neck(self, chain, i):
        return route_audit.is_neck(chain, i, self.neck)


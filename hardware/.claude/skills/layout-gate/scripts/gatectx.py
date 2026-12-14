"""Gate context: one loaded board plus lookups shared by all checks."""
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


class GateCtx:
    def __init__(self, board_path, neck=1.2):
        self.path = Path(board_path)
        self.neck = neck
        self.rc = rc_common.Ctx(str(self.path))
        self.board = self.rc.b
        self._audit = None
        self._chains = None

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


import _paths  # noqa: F401  (must be first)
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import pcbnew

from pcbkit import testing

ROUTE_FIX = Path(__file__).resolve().parents[1] / "scripts" / "route_fix.py"


def _board(tmp):
    b = testing.make_board(tmp, size=(50.0, 50.0))
    testing.add_fp(b, "R1", "Resistor_SMD", "R_0603_1608Metric", (10.825, 25), nets={1: "A", 2: "N1"})
    testing.add_fp(b, "R2", "Resistor_SMD", "R_0603_1608Metric", (40.825, 25), nets={1: "A", 2: "N2"})
    return b


def _lock_all(board):
    def go(b):
        for t in b.Tracks():
            t.SetLocked(True)
    testing._edit(board, go)


def _add_via(board, net, pos):
    def go(b):
        v = pcbnew.PCB_VIA(b)
        v.SetViaType(pcbnew.VIATYPE_THROUGH)
        v.SetPosition(pcbnew.VECTOR2I(int(pcbnew.FromMM(pos[0])), int(pcbnew.FromMM(pos[1]))))
        v.SetWidth(pcbnew.FromMM(0.6))
        v.SetDrill(pcbnew.FromMM(0.3))
        v.SetNet(b.FindNet(net))
        b.Add(v)
    testing._edit(board, go)


def snapshot(board):
    b = pcbnew.LoadBoard(str(board))
    out = []
    for t in b.Tracks():
        if t.GetClass() == "PCB_VIA":
            out.append(("via", t.GetNetname(), t.GetPosition().x, t.GetPosition().y, t.GetWidth(pcbnew.F_Cu), t.IsLocked()))
        else:
            out.append(("trk", t.GetNetname(), t.GetLayerName(), t.GetStart().x, t.GetStart().y, t.GetEnd().x,
                        t.GetEnd().y, t.GetWidth(), t.IsLocked()))
    return sorted(out)


def run_pass(board, name):
    p = subprocess.run([sys.executable, "-I", "-W", "ignore", "-B", str(ROUTE_FIX), str(board), "--pass", name],
                       capture_output=True, text=True)
    assert p.returncode == 0, p.stdout + p.stderr


class LockedCopperTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)

    def _mixed_width(self):
        b = _board(self.tmp)
        testing.add_track(b, "A", [(10, 25), (25, 25)], 0.1)
        testing.add_track(b, "A", [(25, 25), (40, 25)], 0.4)
        return b

    def test_reroute_changes_unlocked_mixed_widths(self):
        b = self._mixed_width()
        before = snapshot(b)
        run_pass(b, "reroute")
        self.assertNotEqual(snapshot(b), before, "sanity: reroute must change the unlocked mixed-width trace")

    def test_locked_mixed_width_trace_is_untouched(self):
        b = self._mixed_width()
        _lock_all(b)
        before = snapshot(b)
        for name in ("unify", "reroute", "tidy", "straighten", "angles"):
            run_pass(b, name)
            self.assertEqual(snapshot(b), before, name)

    def test_locked_stub_survives_tidy_and_unlocked_does_not(self):
        b = _board(self.tmp)
        testing.add_track(b, "A", [(10, 25), (10, 30)], 0.25)
        n = len(snapshot(b))
        run_pass(b, "tidy")
        self.assertLess(len(snapshot(b)), n, "sanity: tidy removes an unlocked dangling stub")
        b = _board(self.tmp / "l")
        testing.add_track(b, "A", [(10, 25), (10, 30)], 0.25)
        _lock_all(b)
        before = snapshot(b)
        run_pass(b, "tidy")
        self.assertEqual(snapshot(b), before)

    def test_locked_via_survives_pass_vias(self):
        def build(sub):
            b = _board(self.tmp / sub)
            testing.add_track(b, "A", [(10, 25), (20, 25)], 0.25)
            testing.add_track(b, "A", [(20, 25), (40, 25)], 0.25)
            _add_via(b, "A", (20, 25))
            return b
        b = build("u")
        run_pass(b, "vias")
        self.assertFalse(any(s[0] == "via" for s in snapshot(b)), "sanity: an unlocked single-layer via is removed")
        b = build("l")
        _lock_all(b)
        before = snapshot(b)
        self.assertTrue(any(s[0] == "via" for s in before))
        for name in ("vias", "tidy", "straighten", "angles", "unify", "reroute"):
            run_pass(b, name)
            self.assertEqual(snapshot(b), before, name)


class SwigRemoveHazardTests(unittest.TestCase):
    def test_ctx_save_deletes_without_corrupting_swig_types(self):
        """Ctx.save drops the recorded removals; BOARD.Remove + garbage collection would corrupt pcbnew's SWIG types
        for the whole process (testing.swig_probe)."""
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        b = _board(Path(t.name))
        for i in range(10):
            testing.add_track(b, "A", [(10 + 3 * i, 30), (11 + 3 * i, 30)], 0.25)
        out = b.with_name("out.kicad_pcb")
        body = ("import rc_common\nctx = rc_common.Ctx(board_path)\nfor t in ctx.tracks():\n    ctx.remove(t)\n"
                "ctx.save(%r)\nctx.save(%r)\nassert not list(pn.LoadBoard(%r).Tracks())\n" % (str(out), str(out), str(out)))
        self.assertEqual(testing.swig_probe(b, body, [_paths._SKILLS / "kicad-route-cleanup" / "scripts",
                                                      _paths._SKILLS / "_pcbkit"]), (2, 0, "BOARD"))


if __name__ == "__main__":
    unittest.main()

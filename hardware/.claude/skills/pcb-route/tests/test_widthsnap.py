import _paths  # noqa: F401
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
import _fx  # noqa: E402
import gatectx  # noqa: E402
import pcbnew  # noqa: E402
import widthsnap  # noqa: E402
from checks import widths  # noqa: E402
from pcbkit import testing  # noqa: E402
from pcbkit.constraints import PourRule  # noqa: E402

CAP = ("Capacitor_SMD", "C_1206_3216Metric")


def pos(board, ref, num):
    b = pcbnew.LoadBoard(str(board))
    p = next(f for f in b.GetFootprints() if f.GetReference() == ref).FindPadByNumber(num).GetPosition()
    return pcbnew.ToMM(p.x), pcbnew.ToMM(p.y)


class SnapTests(unittest.TestCase):                                      # ruling R28: width per branch
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.board, _ = testing.boost_fixture(Path(t.name))
        testing.add_fp(self.board, "C8", *CAP, (12, 8), nets={"1": "GND", "2": "VOUT"})
        testing.add_fp(self.board, "C9", *CAP, (22, 8), nets={"1": "VOUT", "2": "GND"})
        self.c = _fx.cons(nets=[_fx.NetRule("VOUT", None, 0.8, None, False, _fx.SRC)],
                          pours=[PourRule("GND", ["F.Cu"], 1.0, [], False, 0, _fx.SRC)])

    def widths_of(self, net):
        b = pcbnew.LoadBoard(str(self.board))
        return sorted({round(pcbnew.ToMM(t.GetWidth()), 3) for t in b.Tracks()
                       if t.GetClass() == "PCB_TRACK" and t.GetNetname() == net})

    def test_runs_get_one_width_per_branch(self):
        a, b = pos(self.board, "C8", "1"), pos(self.board, "C9", "2")
        testing.add_track(self.board, "GND", [a, (a[0], a[1] - 3), (b[0], b[1] - 3), b], 0.2)   # Freerouting default
        p, q = pos(self.board, "U2", "8"), pos(self.board, "C9", "1")
        k = (p[0] + 1.3, p[1])
        testing.add_track(self.board, "VOUT", [p, k], 0.3)                  # a neck at the SOIC pad (0.6 mm wide)
        testing.add_track(self.board, "VOUT", [k, (q[0], k[1]), q], 0.8)
        g0 = gatectx.GateCtx(self.board)
        self.assertFalse(widths.check_min_width(g0, self.c).passed)
        self.assertFalse(widths.check_mixed(g0, self.c).passed)
        res = widthsnap.snap(self.board, self.c)
        self.assertEqual(res["left"], [])
        self.assertEqual(self.widths_of("GND"), [0.5])                      # the pour net's trunk
        self.assertEqual(self.widths_of("VOUT"), [0.6])                     # one run, the SOIC pad's width
        g = gatectx.GateCtx(self.board)
        self.assertTrue(widths.check_min_width(g, self.c).passed, widths.check_min_width(g, self.c).offenders)
        self.assertTrue(widths.check_mixed(g, self.c).passed)
        self.assertEqual([(n, p) for n, p, *_ in res["branches"]], [("VOUT", "U2.8")])

    def test_locked_runs_are_not_touched(self):
        a, b = pos(self.board, "C8", "1"), pos(self.board, "C9", "2")
        testing.add_track(self.board, "GND", [a, (a[0], a[1] + 4), (b[0], b[1] + 4), b], 0.2)

        def lock(bd):
            for t in bd.Tracks():
                t.SetLocked(True)
        testing._edit(self.board, lock)
        widthsnap.snap(self.board, self.c)
        self.assertEqual(self.widths_of("GND"), [0.2])


if __name__ == "__main__":
    unittest.main()

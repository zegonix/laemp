import _paths  # noqa: F401
import tempfile
import unittest
from pathlib import Path

from pcbkit import drc, testing


class AbsoluteGateTests(unittest.TestCase):
    def test_absolute_gate_passes_only_waived_items(self):
        report = {"violations": [{"type": "items_not_allowed"}] * 2, "unconnected_items": [], "schematic_parity": []}
        r = drc.absolute_gate(report, [drc.Waiver("items_not_allowed", 2, None, "A1 keepout")])
        self.assertTrue(r.passed)

    def test_absolute_gate_fails_on_unconnected_and_extra_items(self):
        report = {"violations": [{"type": "clearance"}], "unconnected_items": [{}], "schematic_parity": []}
        r = drc.absolute_gate(report, [])
        self.assertFalse(r.passed)
        self.assertEqual({o.what for o in r.offenders}, {"clearance", "unconnected"})

    def test_waiver_count_is_a_cap(self):
        report = {"violations": [{"type": "clearance", "items": [{"pos": {"x": 1.5, "y": 2.5}}]}] * 3,
                  "unconnected_items": [], "schematic_parity": []}
        r = drc.absolute_gate(report, [drc.Waiver("clearance", 2, None, "x")])
        self.assertFalse(r.passed)
        self.assertEqual(len(r.offenders), 1)
        self.assertEqual((r.offenders[0].x, r.offenders[0].y), (1.5, 2.5))

    def test_waivers_never_cover_unconnected_or_parity(self):                # final review minor: spec requires 0
        report = {"violations": [], "unconnected_items": [{}], "schematic_parity": [{}, {}]}
        r = drc.absolute_gate(report, [drc.Waiver("unconnected", 5, None, "x"), drc.Waiver("parity", 5, None, "y")])
        self.assertFalse(r.passed)
        self.assertEqual(sorted(o.what for o in r.offenders), ["parity", "parity", "unconnected"])
        self.assertTrue(any("ignored" in n and "unconnected" in n for n in r.notes), r.notes)
        self.assertTrue(any("ignored" in n and "parity" in n for n in r.notes), r.notes)
        self.assertFalse(any("waived" in n for n in r.notes), r.notes)

    def test_load_waivers(self):
        p = Path(tempfile.mkdtemp()) / "waivers.yaml"
        p.write_text("waivers:\n  - {type: items_not_allowed, count: 2, ref: A1, note: keepout}\n")
        w = drc.load_waivers(p)
        self.assertEqual(w, [drc.Waiver("items_not_allowed", 2, "A1", "keepout")])
        self.assertEqual(drc.load_waivers(p.with_name("none.yaml")), [])


class RunDrcTests(unittest.TestCase):
    def test_failed_run_does_not_return_stale_report(self):
        tmp = Path(tempfile.mkdtemp())
        out = tmp / "drc.json"
        out.write_text('{"violations": [], "unconnected_items": [], "schematic_parity": []}')
        with self.assertRaises(RuntimeError):
            drc.run_drc(tmp / "missing.kicad_pcb", out, parity=False)
        self.assertFalse(out.exists())

    def test_run_drc_on_fixture_returns_report_keys(self):
        tmp = Path(tempfile.mkdtemp())
        board = testing.make_board(tmp)
        rep = drc.run_drc(board, tmp / "drc.json", parity=False)
        for k in ("violations", "unconnected_items", "schematic_parity"):
            self.assertIn(k, rep)


if __name__ == "__main__":
    unittest.main()
import _paths  # noqa: F401
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
import _fx  # noqa: E402
import gate  # noqa: E402
from pcbkit import config, constraints, drc, safewrite, testing  # noqa: E402

GATE = Path(gate.__file__)


def quiet_main(argv):
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return gate.main(argv)


class CliTests(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.tmp = Path(self._t.name)
        self.board, _ = testing.boost_fixture(self.tmp)
        a = _fx.pad_pos(self.board, "C2", "1")
        testing.add_track(self.board, "VOUT", [a, (a[0] + 3, a[1]), (a[0] + 3, a[1] + 3)], 0.4)
        self.cfile = self.tmp / "c.yaml"
        constraints.save_constraints(
            _fx.cons([_fx.net_rule("VOUT", 0.36, 0.5), _fx.net_rule("SIG_A", None, 0.2)]), self.cfile)
        self.md = self.tmp / "r.md"

    def test_cli_exit_codes_and_report(self):
        js = self.tmp / "r.json"
        before = safewrite.file_hash(self.board)
        rc = quiet_main([str(self.board), "--constraints", str(self.cfile), "--stage", "routed", "--no-drc",
                        "--md", str(self.md), "--json", str(js)])
        self.assertEqual(rc, 1)
        text = self.md.read_text()
        self.assertIn("| width |", text)
        self.assertIn("Stage: routed", text)
        self.assertIn("DRC skipped", text)
        self.assertIn("## width: worst offenders", text)
        self.assertIn("## TBD currents", text)
        self.assertIn("SIG_A", text)
        self.assertFalse(json.loads(js.read_text())["passed"])
        self.assertEqual(json.loads(js.read_text())["skipped"], ["drc"])
        self.assertEqual(safewrite.file_hash(self.board), before)   # gate never writes the board

    def test_cli_pass_exit_0_on_placement_stage(self):
        rc = quiet_main([str(self.board), "--constraints", str(self.cfile), "--stage", "placement"])
        self.assertEqual(rc, 0)

    def test_cli_no_drc_clean_board_exits_3_not_pass(self):
        constraints.save_constraints(_fx.cons([_fx.net_rule("VOUT", 0.36, 0.3)]), self.cfile)
        # its own board: the VOUT run at its trunk width (max of the 0.5 mm class and the 0.3 mm rule, ruling R28)
        board, _ = testing.boost_fixture(self.tmp / "clean")
        a = _fx.pad_pos(board, "C2", "1")
        testing.add_track(board, "VOUT", [a, (a[0] + 3, a[1]), (a[0] + 3, a[1] + 3)], 0.5)
        js = self.tmp / "r.json"
        rc = quiet_main([str(board), "--constraints", str(self.cfile), "--no-drc", "--json", str(js),
                         "--md", str(self.md)])
        self.assertEqual(rc, 3)
        data = json.loads(js.read_text())
        self.assertFalse(data["passed"])
        self.assertEqual(data["skipped"], ["drc"])
        self.assertIn("| drc | - | - | skipped |", self.md.read_text())

    def test_run_gate_stale_part_ref_raises(self):
        c = _fx.cons()
        c.fixed = ["U99"]
        with self.assertRaises(gate.StaleConstraints) as cm:
            gate.run_gate(self.board, c, [], "placement")
        self.assertTrue(any("U99" in e for e in cm.exception.errors))

    def test_stage_registries(self):
        names = lambda st: [r.name for r in gate.run_gate(self.board, constraints.load_constraints(self.cfile), [], st,
                                                          skip_drc=True)]
        self.assertEqual(names("placement"), ["loops", "proximity", "courtyards", "outline"])
        self.assertEqual(names("routed"), ["width", "mixed_width", "routing", "layers", "loops", "proximity",
                                           "pours", "courtyards", "outline", "drc"])

    def test_empty_stage_reports_no_checks_registered(self):
        buf = io.StringIO()
        saved = gate.CHECKS["placement"]
        gate.CHECKS["placement"] = []
        self.addCleanup(gate.CHECKS.__setitem__, "placement", saved)
        with contextlib.redirect_stdout(buf):
            rc = gate.main([str(self.board), "--constraints", str(self.cfile), "--stage", "placement"])
        self.assertEqual(rc, 0)
        self.assertIn("no checks registered for stage placement", buf.getvalue())

    def test_cli_stale_constraints_exit_2(self):
        c = _fx.cons([_fx.net_rule("NO_SUCH_NET", 1.0, 0.5)])
        constraints.save_constraints(c, self.cfile)
        rc = quiet_main([str(self.board), "--constraints", str(self.cfile), "--no-drc"])
        self.assertEqual(rc, 2)

    def test_cli_script_runs_standalone(self):
        proc = subprocess.run([str(config.kicad_python()), "-I", "-W", "ignore", str(GATE), str(self.board),
                               "--constraints", str(self.cfile), "--no-drc"], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("width", proc.stdout)

    def test_drc_check_runs_through_run_gate(self):
        c = constraints.load_constraints(self.cfile)
        res = gate.run_gate(self.board, c, [], "routed")
        d = [r for r in res if r.name == "drc"][0]
        self.assertNotIn("DRC skipped", d.notes)
        self.assertIsInstance(d.value, int)
        # every DRC violation can be waived away; unconnected and parity items never (spec: 0 of each)
        types = {o.what: 0 for o in d.offenders}
        for o in d.offenders:
            types[o.what] += 1
        w = [drc.Waiver(t, n, None, "test") for t, n in types.items()]
        res2 = gate.run_gate(self.board, c, w, "routed")
        d2 = [r for r in res2 if r.name == "drc"][0]
        self.assertTrue({o.what for o in d2.offenders} <= {"unconnected", "parity"}, d2.offenders)
        self.assertEqual(d2.passed, not (types.get("unconnected") or types.get("parity")))
        if types.get("unconnected"):
            self.assertTrue(any("ignored" in n for n in d2.notes))


if __name__ == "__main__":
    unittest.main()



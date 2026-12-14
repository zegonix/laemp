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
        self.assertEqual(safewrite.file_hash(self.board), before)   # gate never writes the board

    def test_cli_pass_exit_0_on_placement_stage(self):
        rc = quiet_main([str(self.board), "--constraints", str(self.cfile), "--stage", "placement"])
        self.assertEqual(rc, 0)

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
        # every item the unwaived gate reports can be waived away
        types = {o.what: 0 for o in d.offenders}
        for o in d.offenders:
            types[o.what] += 1
        w = [drc.Waiver(t, n, None, "test") for t, n in types.items()]
        res2 = gate.run_gate(self.board, c, w, "routed")
        self.assertTrue([r for r in res2 if r.name == "drc"][0].passed)


if __name__ == "__main__":
    unittest.main()


import _paths  # noqa: F401
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
import _fx  # noqa: E402
import pcbnew as pn  # noqa: E402
import rc_common  # noqa: E402
import shutil  # noqa: E402
import route  # noqa: E402
from pcbkit import config, drc, testing  # noqa: E402
from pcbkit.constraints import LayerRule, PourRule, save_constraints  # noqa: E402

ROUTE = Path(__file__).resolve().parents[1] / "scripts" / "route.py"


def write_constraints(path, pours=None):
    c = _fx.cons(blocks=[_fx.boost_block()], loops=[_fx.boost_loop()],
                 nets=[_fx.NetRule("VIN", 1.0, 0.4, None, False, _fx.SRC),
                       _fx.NetRule("VOUT", 1.0, 0.4, None, False, _fx.SRC)],
                 pours=pours or [])
    save_constraints(c, path)
    return path


def run_route(board, cfile, work, env=None, extra=()):
    e = dict(os.environ)
    e.update(env or {})
    cmd = [str(config.kicad_python()), "-I", "-W", "ignore", "-B", str(ROUTE), str(board),
           "--constraints", str(cfile), "--work", str(work)] + list(extra)
    p = subprocess.run(cmd, capture_output=True, text=True, env=e, timeout=1500)
    out = "\n".join(l for l in (p.stdout + p.stderr).splitlines() if "memory leak" not in l and "image handler" not in l)
    return p.returncode, out


def positions(board):
    b = pn.LoadBoard(str(board))
    return {f.GetReference(): (f.GetPosition().x, f.GetPosition().y, f.GetOrientation().AsDegrees()) for f in b.GetFootprints()}


def drc_unconnected(board):
    with tempfile.TemporaryDirectory() as t:
        return len(drc.run_drc(board, Path(t) / "d.json", parity=False).get("unconnected_items", []))


class RouteCliTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)

    def test_missing_freerouting_exits_2(self):
        board, _ = testing.boost_fixture(self.tmp)
        cfile = write_constraints(self.tmp / "c.yaml")
        before = board.read_bytes()
        rc, out = run_route(board, cfile, self.tmp / "work", env={"PCBKIT_FREEROUTING": r"C:\nope.exe"})
        self.assertEqual(rc, 2)
        self.assertIn("freerouting", out.lower())
        self.assertEqual(board.read_bytes(), before)                           # the input project is never written

    def test_stale_constraints_exit_2_before_any_routing(self):
        board, _ = testing.boost_fixture(self.tmp)
        c = _fx.cons(blocks=[_fx.boost_block()],
                     nets=[_fx.NetRule("NO_SUCH_NET", 1.0, 0.4, None, False, _fx.SRC)])
        cfile = self.tmp / "c.yaml"
        save_constraints(c, cfile)
        rc, out = run_route(board, cfile, self.tmp / "work")
        self.assertEqual(rc, 2)
        self.assertIn("NO_SUCH_NET", out)
        self.assertFalse((self.tmp / "work" / "route.md").exists())

    def test_plane_layers_are_exactly_the_no_tracks_layers(self):      # final review I2 ruling
        board4, _ = testing.boost_fixture(self.tmp / "a", layers=4)
        board2, _ = testing.boost_fixture(self.tmp / "b", layers=2)
        pours = [PourRule("GND", ["In1.Cu", "In2.Cu"], 0.3, [], False, 0, _fx.SRC),
                 PourRule("VOUT", ["In2.Cu", "F.Cu"], 0.3, ["B1"], False, 1, _fx.SRC),
                 PourRule("VIN", ["B.Cu"], 0.3, [], False, 0, _fx.SRC)]
        c = _fx.cons(pours=pours)
        self.assertEqual(route.plane_layers(c, rc_common.Ctx(str(board4))), [])      # pours alone make no plane
        c = _fx.cons(pours=pours, layers=[LayerRule("In1.Cu", True, [], _fx.SRC),
                                          LayerRule("In2.Cu", False, ["Power"], _fx.SRC)])
        self.assertEqual(route.plane_layers(c, rc_common.Ctx(str(board4))), ["In1.Cu"])
        self.assertEqual(route.plane_layers(c, rc_common.Ctx(str(board2))), [])

    def test_net_layers_for_freerouting(self):                         # final review I2
        board4, _ = testing.boost_fixture(self.tmp / "a", layers=4)
        ctx = rc_common.Ctx(str(board4))
        c = _fx.cons(layers=[LayerRule("In1.Cu", True, [], _fx.SRC), LayerRule("In2.Cu", False, ["Power"], _fx.SRC)],
                     nets=[_fx.NetRule("FB", None, 0.2, ["F.Cu"], False, _fx.SRC)])
        restrict, notes = route.net_layers(ctx, c, route.plane_layers(c, ctx))
        self.assertEqual(notes, [])
        for net in ("VIN", "VOUT", "GND", "SW"):                         # the fixture's Power class
            self.assertEqual(restrict[net], ["F.Cu", "B.Cu"], net)
        self.assertEqual(restrict["FB"], ["F.Cu"])
        self.assertNotIn("SIG_A", restrict)                              # In1 is a plane: F, In2, B is everything

    def test_work_folder_of_the_input_board_exits_2(self):            # final review minor
        board, _ = testing.boost_fixture(self.tmp / "placed")           # <tmp>/placed/proj/proj.kicad_pcb
        cfile = write_constraints(self.tmp / "c.yaml")
        rc, out = run_route(board, cfile, self.tmp / "placed")
        self.assertEqual(rc, 2, out)
        self.assertIn("is the folder the input board already lives in", out)
        self.assertNotIn("SameFileError", out)

    def test_best_freerouting_run_is_kept_and_source_is_carried(self):  # final review I5 + minor
        board, _ = testing.boost_fixture(self.tmp / "placed")           # a pcb-place work folder
        (self.tmp / "placed" / "source.json").write_text(
            json.dumps({"board": r"C:\proj\x.kicad_pcb", "sha256": "ab" * 32}), encoding="utf-8")
        cfile = write_constraints(self.tmp / "c.yaml")
        work = self.tmp / "work"
        counts = iter([5, 7, 2])
        seen = []

        def fake_run(b, fwork, planes, passes=30, timeout=0, net_layers=None, net_widths=None):
            k = len(seen) + 1
            markers = sorted(round(pn.ToMM(t.GetStart().y)) for t in b.Tracks() if t.GetNetname() == "SIG_A")
            seen.append(markers)
            t = pn.PCB_TRACK(b)                                       # a locked marker: post-clean keeps it
            t.SetStart(rc_common.V(1.0, float(k)))
            t.SetEnd(rc_common.V(2.0, float(k)))
            t.SetWidth(pn.FromMM(0.2))
            t.SetLayer(pn.F_Cu)
            t.SetNet(b.FindNet("SIG_A"))
            t.SetLocked(True)
            b.Add(t)
            Path(fwork).mkdir(parents=True, exist_ok=True)
            return {"unrouted": next(counts), "log": "fake run %d" % k}

        def fake_cleanup(proj_board, cwork, keep_refs):
            return False, "skipped in this test", None

        real_run, real_clean = route.freeroute.run, route.run_cleanup
        route.freeroute.run, route.run_cleanup = fake_run, fake_cleanup
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                rc = route.main([str(board), "--constraints", str(cfile), "--work", str(work)])
        finally:
            route.freeroute.run, route.run_cleanup = real_run, real_clean
        self.assertIn(rc, (0, 1))
        self.assertEqual(seen, [[], [1], [1]])               # run 3 restarts from run 1 (run 2 made it worse)
        final = pn.LoadBoard(str(work / "proj" / board.name))
        marks = sorted(round(pn.ToMM(t.GetStart().y)) for t in final.Tracks() if t.GetNetname() == "SIG_A")
        self.assertEqual(marks, [1, 3])                       # the kept board is run 3's, built on run 1's
        report = (work / "route.md").read_text(encoding="utf-8")
        self.assertIn("unrouted connections after each run: 5, 7, 2", report)
        self.assertIn("kept run 3", report)
        self.assertIn("ab" * 32, report)
        self.assertEqual(json.loads((work / "source.json").read_text(encoding="utf-8")),
                         {"board": r"C:\proj\x.kicad_pcb", "sha256": "ab" * 32})

    def _route_with(self, fake_run):
        board, _ = testing.boost_fixture(self.tmp / "placed")
        cfile = write_constraints(self.tmp / "c.yaml")
        work = self.tmp / "work"
        real_run, real_clean = route.freeroute.run, route.run_cleanup
        route.freeroute.run = fake_run
        route.run_cleanup = lambda proj_board, cwork, keep_refs: (False, "skipped in this test", None)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                rc = route.main([str(board), "--constraints", str(cfile), "--work", str(work)])
        finally:
            route.freeroute.run, route.run_cleanup = real_run, real_clean
        return rc, (work / "route.md").read_text(encoding="utf-8")

    STOP = "The router's best score (911.50) has not improved since pass #18."

    def test_freerouting_stop_keeps_the_best_earlier_run(self):          # ruling R25
        calls = []

        def fake_run(b, fwork, planes, passes=30, timeout=0, net_layers=None, net_widths=None):
            calls.append(fwork)
            Path(fwork).mkdir(parents=True, exist_ok=True)
            if len(calls) == 1:
                return {"unrouted": 5, "log": "run 1", "progress": {"last": (30, 6), "best": (18, 5),
                                                                    "stop": self.STOP, "final_unrouted": 5}}
            raise route.freeroute.FreeroutingStopped("Freerouting stopped: timed out after 900 s", {})

        rc, md = self._route_with(fake_run)
        self.assertIn(rc, (0, 1))                                          # not 2: the run goes on to the gate
        self.assertEqual(len(calls), 2)
        self.assertIn("- run 1: imported the session written after pass 30 (5 unrouted); best pass #18 with 5 "
                      "unrouted; stopped: " + self.STOP, md)
        self.assertIn("- run 2 imported nothing: Freerouting stopped: timed out after 900 s", md)
        self.assertIn("kept run 1", md)
        self.assertIn("## Gate (stage routed)", md)

    def test_freerouting_stop_on_the_first_run_goes_on_without_it(self):  # ruling R25
        def fake_run(b, fwork, planes, passes=30, timeout=0, net_layers=None, net_widths=None):
            raise route.freeroute.FreeroutingStopped("Freerouting stopped: its fallback strategies started", {})

        rc, md = self._route_with(fake_run)
        self.assertIn(rc, (0, 1))
        self.assertIn("- run 1 imported nothing: Freerouting stopped: its fallback strategies started", md)
        self.assertIn("no Freerouting result", md)
        for head in ("## Post-clean", "## Unrouted nets", "## Gate (stage routed)"):
            self.assertIn(head, md)
        self.assertNotIn("## Run failed", md)

    def test_route_end_to_end_boost(self):
        board, _ = testing.boost_fixture(self.tmp)
        cfile = write_constraints(self.tmp / "c.yaml")
        work = self.tmp / "work"
        before = board.read_bytes()
        rc, out = run_route(board, cfile, work)
        self.assertIn(rc, (0, 1), out)
        report = (work / "route.md").read_text(encoding="utf-8")
        for head in ("Stage 1: switching loops", "Stage 3: power tracks", "Freerouting", "Unrouted nets", "Gate"):
            self.assertIn(head, report)
        routed = work / "proj" / board.name              # ruling R4: the routed board keeps the input board's name
        self.assertTrue(routed.is_file())
        self.assertEqual(drc_unconnected(routed), 0)
        self.assertEqual(board.read_bytes(), before)
        self.assertIn("## Post-clean", report)
        self.assertIn("dangling_left", report)
        self.assertIn("## Route clean-up", report)
        # the clean-up's outcome is recorded: accepted, discarded or failed
        self.assertRegex(report, r"accepted board copied back|cleanup result discarded|clean-up failed")
        # no part moved after the placement checkpoint
        self.assertEqual(positions(routed), positions(board))

    def test_cleanup_that_changes_locked_copper_is_discarded(self):
        board, _ = testing.boost_fixture(self.tmp)
        cfile = write_constraints(self.tmp / "c.yaml")
        work = self.tmp / "work"
        changed = []

        def fake_cleanup(proj_board, cwork, keep_refs):
            self.assertIn("U1", keep_refs)                                    # every footprint is kept in place
            acc = Path(cwork) / "accepted.kicad_pcb"
            acc.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(proj_board, acc)
            b = pn.LoadBoard(str(acc))
            t = next(t for t in b.Tracks() if t.IsLocked() and t.GetClass() == "PCB_TRACK")
            t.SetWidth(t.GetWidth() + pn.FromMM(0.07))
            changed.append((t.GetNetname(), t.GetWidth()))
            pn.SaveBoard(str(acc), b)
            return True, "fake", acc

        real = route.run_cleanup
        route.run_cleanup = fake_cleanup
        try:
            rc = route.main([str(board), "--constraints", str(cfile), "--work", str(work)])
        finally:
            route.run_cleanup = real
        self.assertIn(rc, (0, 1))
        self.assertIn("cleanup changed locked copper", (work / "route.md").read_text(encoding="utf-8"))
        self.assertIn("cleanup result discarded", (work / "route.md").read_text(encoding="utf-8"))
        final = pn.LoadBoard(str(work / "proj" / board.name))
        self.assertFalse(any((t.GetNetname(), t.GetWidth()) in changed for t in final.Tracks()
                             if t.GetClass() == "PCB_TRACK" and t.IsLocked()))

    def test_route_md_survives_a_mid_run_failure(self):
        board, _ = testing.boost_fixture(self.tmp)
        cfile = write_constraints(self.tmp / "c.yaml")
        work = self.tmp / "work"
        real = route.freeroute.run

        def boom(*a, **k):
            raise RuntimeError("freerouting blew up")
        route.freeroute.run = boom
        try:
            with contextlib.redirect_stderr(io.StringIO()):                     # the traceback is expected here
                rc = route.main([str(board), "--constraints", str(cfile), "--work", str(work)])
        finally:
            route.freeroute.run = real
        self.assertEqual(rc, 2)
        report = (work / "route.md").read_text(encoding="utf-8")
        self.assertIn("Stage 1: switching loops", report)
        self.assertIn("freerouting blew up", report)


if __name__ == "__main__":
    unittest.main()

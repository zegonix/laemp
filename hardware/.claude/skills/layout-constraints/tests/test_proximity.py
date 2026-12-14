import _paths  # noqa: F401
import dataclasses
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

import proximity
from blocks import find_blocks, rail_nets
from loops import find_loops
from pcbkit import testing


class ProximityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        _board, path = testing.boost_fixture(cls.tmp.name)
        cls.sch = json.loads(Path(path).read_text(encoding="utf-8"))
        refs = {c["reference"] for c in cls.sch["components"]}
        blocks = find_blocks(cls.sch, refs, rail_nets(cls.sch))
        # the 6-pad fixture U2 is classed "ic"; treat it as the MCU it stands for
        cls.blocks = [dataclasses.replace(b, kind="mcu") if b.id == "U2" else b for b in blocks]
        cls.loops = find_loops(cls.blocks, cls.sch)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_decoupling_and_keep_apart(self):
        near, apart = proximity.rules(self.blocks, self.loops, self.sch)
        self.assertIn(("C3", "U1"), {(k.ref, k.to_ref) for k in near})
        self.assertIn(("net:SW", "U2"), {(k.a, k.b) for k in apart})
        self.assertIn(("L1", "U2"), {(k.a, k.b) for k in apart})

    def test_decoupling_values(self):
        near, _ = proximity.rules(self.blocks, self.loops, self.sch)
        k = next(k for k in near if k.ref == "C3")
        self.assertEqual((k.to_pad, k.max_mm, k.source.kind), ("5", 2.0, "heuristic"))

    def test_feedback_divider_near_fb_pin(self):
        near, _ = proximity.rules(self.blocks, self.loops, self.sch)
        fb = {k.ref: k for k in near if k.max_mm == 3.0}
        self.assertEqual(set(fb), {"R1", "R2"})
        self.assertEqual((fb["R1"].to_ref, fb["R1"].to_pad), ("U1", "3"))

    def test_keep_apart_distance_and_extra_sensitive(self):
        _, apart = proximity.rules(self.blocks, self.loops, self.sch, sensitive=["U1"])
        self.assertTrue(all(k.min_mm == 5.0 for k in apart))
        self.assertIn(("net:SW", "U1"), {(k.a, k.b) for k in apart})


if __name__ == "__main__":
    unittest.main()

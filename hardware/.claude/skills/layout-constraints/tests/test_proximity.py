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

    def test_single_supply_pad_keeps_the_old_shape(self):            # boost fixture: one VIN pad
        near, _ = proximity.rules(self.blocks, self.loops, self.sch)
        k = next(k for k in near if k.ref == "C3")
        self.assertIsNone(k.to_pads)
        self.assertEqual(k.target_pads(), ["5"])

    def test_feedback_divider_near_fb_pin(self):
        near, _ = proximity.rules(self.blocks, self.loops, self.sch)
        fb = {k.ref: k for k in near if k.max_mm == 3.0}
        self.assertEqual(set(fb), {"R1", "R2"})
        self.assertEqual((fb["R1"].to_ref, fb["R1"].to_pad), ("U1", "3"))

    def test_keep_apart_distance_and_extra_sensitive(self):
        _, apart = proximity.rules(self.blocks, self.loops, self.sch, sensitive=["U1"])
        self.assertTrue(all(k.min_mm == 5.0 for k in apart))
        self.assertIn(("net:SW", "U1"), {(k.a, k.b) for k in apart})


def multi_vin_sch(values):
    """A regulator U1 with VIN on pads 10, 11, 12 (+24V, power_in), EN on pad 9 tied to +24V, and caps C1, C13, C24
    between +24V and GND with the given values (laemp's U1 / LMR51450 shape)."""
    pins = {"+24V": [("U1", "9", "EN", "input")] + [("U1", n, "VIN", "power_in") for n in ("10", "11", "12")],
            "GND": [("U1", "13", "PGND", "power_in")]}
    for ref in values:
        pins["+24V"].append((ref, "1", "1", "passive"))
        pins["GND"].append((ref, "2", "2", "passive"))
    return {"components": [{"reference": "U1", "value": "REG", "type": "ic"}] +
                          [{"reference": r, "value": v, "type": "capacitor"} for r, v in values.items()],
            "nets": {n: {"pins": [{"component": r, "pin_number": num, "pin_name": nm, "pin_type": t}
                                  for r, num, nm, t in ps]} for n, ps in pins.items()},
            "findings": []}


class DecouplingTargetsTest(unittest.TestCase):
    """Ruling R21 follow-up: decoupling targets the anchor's supply pad set; bulk caps get 2.0 + half their body."""

    BODIES = {"C1": 2.3, "C13": 2.3, "C24": 7.4}      # courtyard bbox longer sides: 0603, 0603, CP_Elec_6.3x7.7

    def near(self, values, bodies=BODIES):
        from pcbkit.constraints import Block, Source
        blk = Block("U1", "buck", "U1", ["U1"] + list(values), None, Source("heuristic", "test"))
        near, _ = proximity.rules([blk], [], multi_vin_sch(values), bodies=bodies)
        return {k.ref: k for k in near}

    def test_targets_are_all_supply_pads_of_the_rail(self):
        k = self.near({"C1": "2.2uF", "C13": "100nF", "C24": "47uF 50V"})["C1"]
        self.assertEqual((k.to_ref, k.to_pad, k.to_pads), ("U1", "10", ["10", "11", "12"]))   # EN (pad 9) is no supply pin
        self.assertEqual(k.target_label(), "U1.10/11/12")

    def test_hf_cap_keeps_2mm_and_bulk_caps_get_half_their_body(self):
        ks = self.near({"C1": "2.2uF", "C13": "100nF", "C24": "47uF 50V"})
        self.assertEqual(ks["C13"].max_mm, 2.0)                                   # smallest capacitance: HF bypass
        self.assertIn("HF bypass", ks["C13"].source.ref)
        self.assertAlmostEqual(ks["C1"].max_mm, 2.0 + 0.5 * 2.3)
        self.assertAlmostEqual(ks["C24"].max_mm, 2.0 + 0.5 * 7.4)
        self.assertIn("bulk cap: 2 + half its body", ks["C24"].source.ref)
        self.assertEqual({k.source.kind for k in ks.values()}, {"heuristic"})

    def test_unknown_or_equal_values_pick_the_smallest_body_as_hf(self):
        ks = self.near({"C1": "", "C13": "?", "C24": "x"})
        self.assertEqual(ks["C1"].max_mm, 2.0)                 # C1 and C13 tie on body: the first ref wins
        self.assertAlmostEqual(ks["C24"].max_mm, 2.0 + 0.5 * 7.4)
        ks = self.near({"C1": "1uF", "C24": "1uF"})
        self.assertEqual(ks["C1"].max_mm, 2.0)
        self.assertAlmostEqual(ks["C24"].max_mm, 2.0 + 0.5 * 7.4)

    def test_cap_values(self):
        f = proximity.cap_farads
        self.assertAlmostEqual(f("2.2uF"), 2.2e-6)
        self.assertAlmostEqual(f("100nF"), 100e-9)
        self.assertAlmostEqual(f("4u7"), 4.7e-6)
        self.assertAlmostEqual(f("47uF 50V"), 47e-6)
        self.assertAlmostEqual(f("220µF"), 220e-6)
        self.assertIsNone(f("100"))
        self.assertIsNone(f("DNP"))


if __name__ == "__main__":
    unittest.main()

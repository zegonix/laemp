import _paths  # noqa: F401
import copy
import shutil
import tempfile
import unittest
from pathlib import Path

import yaml

from pcbkit.constraints import (
    Block, Constraints, HeatCopper, KeepApart, KeepNear, LayerRule, Loop,
    NetRule, PourRule, Source, load_constraints, save_constraints, validate,
)

ALL_REFS = {"U1", "L1", "C1", "C2", "R1", "R2", "D1", "J1"}
ALL_NETS = {"VIN", "SW", "GND", "FB", "+3V3"}


def sample_constraints():
    s = Source("heuristic", "test")
    return Constraints(
        board="laemp.kicad_pcb",
        flow=["power", "analog"],
        blocks=[Block("buck", "power", "U1", ["U1", "L1", "C1"], "top", s)],
        loops=[Loop("hot", "buck", [("U1", "1"), ("C1", "1"), ("D1", "2")], 30.0, "SW", 5.0, s)],
        nets=[NetRule("VIN", 1.5, 0.525, ["F.Cu"], True, s),
              NetRule("FB", None, 0.2, None, False, s)],
        keep_near=[KeepNear("C2", "U1", "3", 2.0, s)],
        keep_apart=[KeepApart("L1", "net:FB", 5.0, s), KeepApart("L1", "R1", 5.0, s)],
        layers=[LayerRule("In1.Cu", True, ["HV"], s)],
        pours=[PourRule("GND", ["B.Cu"], 1.0, ["buck"], True, 1, s)],
        heat=[HeatCopper("U1", "9", 100.0, 4, s)],
        fixed=["J1"],
    )


class ConstraintTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_roundtrip_preserves_everything(self):
        c = sample_constraints()
        save_constraints(c, self.tmp / "c.yaml")
        self.assertEqual(load_constraints(self.tmp / "c.yaml"), c)

    def test_saved_file_is_human_editable_block_style(self):
        save_constraints(sample_constraints(), self.tmp / "c.yaml")
        text = (self.tmp / "c.yaml").read_text(encoding="utf-8")
        self.assertNotIn("{", text)
        self.assertLess(text.index("board:"), text.index("blocks:"))

    def test_load_accepts_pads_as_lists(self):
        save_constraints(sample_constraints(), self.tmp / "c.yaml")
        data = yaml.safe_load((self.tmp / "c.yaml").read_text(encoding="utf-8"))
        self.assertEqual(data["loops"][0]["pads"][0], ["U1", "1"])
        self.assertIsInstance(load_constraints(self.tmp / "c.yaml").loops[0].pads[0], tuple)

    def test_valid_sample_has_no_errors(self):
        self.assertEqual(validate(sample_constraints(), ALL_REFS, ALL_NETS), [])

    def test_validate_rejects_rule_without_source(self):
        c = sample_constraints(); c.keep_near[0].source = None
        self.assertTrue(any("source" in e for e in validate(c, ALL_REFS, ALL_NETS)))

    def test_validate_rejects_bad_source_kind(self):
        c = sample_constraints(); c.nets[0].source = Source("rumor", "x")
        self.assertTrue(any("rumor" in e for e in validate(c, ALL_REFS, ALL_NETS)))

    def test_validate_names_unknown_ref_and_net(self):
        c = sample_constraints(); c.blocks[0].members.append("R99"); c.nets[0].net = "GHOST"
        errs = validate(c, ALL_REFS, ALL_NETS)
        self.assertTrue(any("R99" in e for e in errs))
        self.assertTrue(any("GHOST" in e for e in errs))

    def test_validate_checks_every_ref_and_net_field(self):
        c = sample_constraints()
        c.blocks[0].anchor = "XA"
        c.loops[0].pads[0] = ("XL", "1")
        c.loops[0].sw_net = "XSW"
        c.keep_near[0].ref = "XK1"
        c.keep_near[0].to_ref = "XK2"
        c.keep_apart[0].b = "net:XFB"
        c.keep_apart[1].a = "XKA"
        c.pours[0].net = "XPOUR"
        c.heat[0].ref = "XH"
        c.fixed = ["XFIX"]
        errs = " | ".join(validate(c, ALL_REFS, ALL_NETS))
        for name in ["XA", "XL", "XSW", "XK1", "XK2", "XFB", "XKA", "XPOUR", "XH", "XFIX"]:
            self.assertIn(name, errs)

    def _edited(self, mutate):
        p = self.tmp / "c.yaml"
        save_constraints(sample_constraints(), p)
        data = yaml.safe_load(p.read_text(encoding="utf-8"))
        mutate(data)
        p.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        return validate(load_constraints(p), ALL_REFS, ALL_NETS)

    def test_validate_reports_missing_members_without_raising(self):
        errs = self._edited(lambda d: d["blocks"][0].pop("members"))
        self.assertIn("missing field blocks[0].members", errs)

    def test_validate_reports_missing_pads_without_raising(self):
        errs = self._edited(lambda d: d["loops"][0].pop("pads"))
        self.assertIn("missing field loops[0].pads", errs)

    def test_validate_reports_bad_pad_entries_without_raising(self):
        def mut(d):
            d["loops"][0]["pads"] = ["U1", [], ["U1"], ["U1", "1", "x"], ["U1", "1"]]
        errs = self._edited(mut)
        for j in range(4):
            self.assertTrue(any(f"pads[{j}]" in e for e in errs), errs)
        self.assertFalse(any("pads[4]" in e for e in errs))

    def test_nullable_fields_may_be_omitted(self):
        def mut(d):
            d["nets"][0].pop("current_a")
            d["nets"][0].pop("layers_allowed")
            d["blocks"][0].pop("side")
            d["loops"][0].pop("sw_net")
        self.assertEqual(self._edited(mut), [])

    def test_loops_unknown_roundtrip_and_validation(self):                  # final review C2
        c = sample_constraints()
        c.loops_unknown = ["U1"]
        save_constraints(c, self.tmp / "c.yaml")
        back = load_constraints(self.tmp / "c.yaml")
        self.assertEqual(back.loops_unknown, ["U1"])
        self.assertEqual(validate(back, ALL_REFS, ALL_NETS), [])
        back.loops_unknown = ["U77"]
        self.assertTrue(any("U77" in e for e in validate(back, ALL_REFS, ALL_NETS)))
        # an old file without the key loads as empty
        data = yaml.safe_load((self.tmp / "c.yaml").read_text(encoding="utf-8"))
        data.pop("loops_unknown")
        (self.tmp / "c.yaml").write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        self.assertEqual(load_constraints(self.tmp / "c.yaml").loops_unknown, [])

    def test_validate_names_stale_pad_numbers(self):                        # final review minor
        pads = {"U1": {"1", "2", "3", "9"}, "C1": {"1", "2"}, "D1": {"1", "2"}, "C2": {"1", "2"}}
        self.assertEqual(validate(sample_constraints(), ALL_REFS, ALL_NETS, pads), [])
        c = sample_constraints()
        c.loops[0].pads[1] = ("C1", "7")
        c.keep_near[0].to_pad = "33"
        c.heat[0].pad = "44"
        errs = " | ".join(validate(c, ALL_REFS, ALL_NETS, pads))
        self.assertIn("C1.7", errs)
        self.assertIn("U1.33", errs)
        self.assertIn("U1.44", errs)

    def test_keep_near_pad_set_roundtrip_and_validation(self):              # R21 follow-up
        pads = {"U1": {"1", "2", "3", "9"}, "C1": {"1", "2"}, "D1": {"1", "2"}, "C2": {"1", "2"}}
        c = sample_constraints()
        save_constraints(c, self.tmp / "old.yaml")
        self.assertNotIn("to_pads", (self.tmp / "old.yaml").read_text(encoding="utf-8"))   # single-pad shape unchanged
        self.assertEqual(c.keep_near[0].target_pads(), ["3"])
        c.keep_near[0].to_pads = ["3", "9"]
        save_constraints(c, self.tmp / "c.yaml")
        back = load_constraints(self.tmp / "c.yaml")
        self.assertEqual(back, c)
        self.assertEqual((back.keep_near[0].target_pads(), back.keep_near[0].target_label()), (["3", "9"], "U1.3/9"))
        self.assertEqual(validate(back, ALL_REFS, ALL_NETS, pads), [])
        back.keep_near[0].to_pads = ["3", "55"]
        self.assertTrue(any("U1.55" in e for e in validate(back, ALL_REFS, ALL_NETS, pads)))
        back.keep_near[0].to_pads = "3"
        self.assertTrue(any("keep_near[0].to_pads must be a list" in e for e in validate(back, ALL_REFS, ALL_NETS)))

    def test_tbd_lists_nets_without_current(self):
        c = sample_constraints(); c.nets[0].current_a = None
        self.assertEqual(c.tbd, ["VIN", "FB"])


if __name__ == "__main__":
    unittest.main()



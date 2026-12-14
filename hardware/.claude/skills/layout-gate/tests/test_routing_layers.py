import _paths  # noqa: F401
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
import _fx  # noqa: E402
import gatectx  # noqa: E402
from checks import layers, routing  # noqa: E402
from pcbkit import testing  # noqa: E402


class RoutingLayerTests(unittest.TestCase):
    def mk(self, n=2):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        board, _ = testing.boost_fixture(Path(t.name), layers=n)
        return board

    def test_layer_rule_no_tracks_on_plane(self):
        board = self.mk(4)
        testing.add_track(board, "GND", [(10, 10), (20, 10)], 0.3, layer="In1.Cu")
        g = gatectx.GateCtx(board)
        r = layers.check_layers(g, _fx.cons(layers=[_fx.layer_rule("In1.Cu")]))
        self.assertFalse(r.passed)
        self.assertEqual(r.offenders[0].what, "GND")

    def test_layer_rule_ok_without_tracks_on_plane(self):
        board = self.mk(4)
        testing.add_track(board, "GND", [(10, 10), (20, 10)], 0.3, layer="F.Cu")
        g = gatectx.GateCtx(board)
        self.assertTrue(layers.check_layers(g, _fx.cons(layers=[_fx.layer_rule("In1.Cu")])).passed)

    def test_forbidden_netclass_on_layer(self):
        board = self.mk(4)
        pro = json.loads(board.with_suffix(".kicad_pro").read_text())   # VOUT -> class Power (from the fixture)
        self.assertTrue(any(p["pattern"] == "VOUT" and p["netclass"] == "Power"
                            for p in pro["net_settings"]["netclass_patterns"]))
        testing.add_track(board, "VOUT", [(10, 10), (20, 10)], 0.5, layer="In2.Cu")
        rule = _fx.cons(layers=[_fx.layer_rule("In2.Cu", no_tracks=False, forbidden=["Power"])])
        r = layers.check_layers(gatectx.GateCtx(board), rule)
        self.assertFalse(r.passed)
        self.assertEqual(r.offenders[0].what, "VOUT")

    def test_default_class_track_allowed_on_layer(self):
        board = self.mk(4)
        testing.add_track(board, "SIG_A", [(10, 10), (20, 10)], 0.2, layer="In2.Cu")
        rule = _fx.cons(layers=[_fx.layer_rule("In2.Cu", no_tracks=False, forbidden=["Power"])])
        self.assertTrue(layers.check_layers(gatectx.GateCtx(board), rule).passed)

    def test_two_layer_board_has_no_plane_layer(self):   # Review Focus 3
        board = self.mk(2)
        g = gatectx.GateCtx(board)
        r = layers.check_layers(g, _fx.cons(layers=[_fx.layer_rule("In1.Cu")]))
        self.assertTrue(r.passed)
        self.assertTrue(any("In1.Cu" in n for n in r.notes))
        self.assertEqual(g.layer_id("In1.Cu"), -1)
        self.assertGreaterEqual(g.layer_id("B.Cu"), 0)

    def test_routing_flags_acute_corner(self):
        board = self.mk()
        testing.add_track(board, "SIG_A", [(10, 10), (20, 10), (12, 12)], 0.2)
        r = routing.check_routing(gatectx.GateCtx(board), _fx.cons())
        self.assertFalse(r.passed)
        self.assertTrue(any("acute" in o.detail for o in r.offenders))

    def test_routing_flags_detour(self):
        board = self.mk()
        a, b = _fx.pad_pos(board, "C2", "1"), _fx.pad_pos(board, "C3", "1")
        testing.add_track(board, "VOUT", [a, (a[0], a[1] - 8), (b[0], a[1] - 8), (b[0], b[1])], 0.5)
        r = routing.check_routing(gatectx.GateCtx(board), _fx.cons())
        self.assertTrue(any("detour" in o.detail for o in r.offenders))

    def test_routing_passes_clean_route_and_notes_right_angle(self):
        board = self.mk()
        a, b = _fx.pad_pos(board, "C2", "1"), _fx.pad_pos(board, "C3", "1")
        testing.add_track(board, "VOUT", [a, (b[0], a[1]), b], 0.5)   # one 90-degree corner
        r = routing.check_routing(gatectx.GateCtx(board), _fx.cons())
        self.assertTrue(r.passed, r.offenders)
        self.assertTrue(any("90-degree" in n for n in r.notes))


if __name__ == "__main__":
    unittest.main()


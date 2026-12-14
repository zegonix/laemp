import _paths  # noqa: F401
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
import _fx  # noqa: E402
import pcbnew  # noqa: E402
import rc_common  # noqa: E402
import critical  # noqa: E402
import power  # noqa: E402
import signals  # noqa: E402
from pcbkit import testing  # noqa: E402
from pcbkit.constraints import Block, KeepApart, LayerRule  # noqa: E402

R06 = ("Resistor_SMD", "R_0603_1608Metric")


def _connected(ctx, net):
    """True if the tracks of `net` join all its pads (endpoint graph, same layer)."""
    import netroute
    pads = [p for p in ctx.pads if p.GetNetname() == net]
    uf = netroute.components(ctx, net, pads)
    return len({uf.find(i) for i in range(len(pads))}) == 1


class PowerTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)

    def test_power_respects_layers_allowed(self):
        board, _ = testing.boost_fixture(self.tmp, layers=4)
        ctx4 = rc_common.Ctx(str(board))
        c4 = _fx.cons(nets=[_fx.NetRule("VOUT", 0.5, 0.5, ["F.Cu", "B.Cu"], False, _fx.SRC)])
        log = power.route_power(ctx4, c4, skip_nets=set())
        self.assertEqual(log.failed, [])
        self.assertEqual(log.routed, ["VOUT"])
        vout = _fx.tracks_of(ctx4, "VOUT")
        self.assertTrue(vout)
        self.assertFalse(any(t.GetLayerName().startswith("In") for t in vout))
        self.assertTrue(_connected(ctx4, "VOUT"))
        self.assertTrue(all(t.IsLocked() and abs(pcbnew.ToMM(t.GetWidth()) - 0.5) < 1e-6 for t in vout))

    def test_prefers_footprint_side_and_mst_has_n_minus_1_edges(self):
        board, _ = testing.boost_fixture(self.tmp)
        ctx = rc_common.Ctx(str(board))
        c = _fx.cons(nets=[_fx.NetRule("VIN", 1.0, 0.4, None, False, _fx.SRC)])
        import netroute
        legs, real = [], netroute.route_leg

        def counting(*a, **k):
            r = real(*a, **k)
            legs.append(r[0])
            return r
        netroute.route_leg = counting
        try:
            log = power.route_power(ctx, c, skip_nets=set())
        finally:
            netroute.route_leg = real
        self.assertEqual(log.failed, [])
        trk = _fx.tracks_of(ctx, "VIN")
        self.assertTrue(all(t.GetLayer() == pcbnew.F_Cu for t in trk))
        self.assertTrue(_connected(ctx, "VIN"))
        n_pads = len([p for p in ctx.pads if p.GetNetname() == "VIN"])
        self.assertEqual(n_pads, 6)
        self.assertEqual(legs, [True] * (n_pads - 1))            # a spanning tree: exactly n - 1 legs, none retried

    def test_skip_and_pour_nets_are_not_routed(self):
        board, _ = testing.boost_fixture(self.tmp)
        ctx = rc_common.Ctx(str(board))
        c = _fx.cons(nets=[_fx.NetRule("VIN", 1.0, 0.4, None, False, _fx.SRC),
                           _fx.NetRule("GND", 1.0, 0.4, None, True, _fx.SRC),
                           _fx.NetRule("VOUT", 1.0, 0.4, None, False, _fx.SRC)])
        log = power.route_power(ctx, c, skip_nets={"VIN"})
        self.assertEqual(log.routed, ["VOUT"])
        self.assertEqual(_fx.tracks_of(ctx, "VIN"), [])
        self.assertEqual(_fx.tracks_of(ctx, "GND"), [])

    def test_pads_already_joined_by_loop_copper_are_not_routed_again(self):
        board, _ = testing.boost_fixture(self.tmp)
        ctx = rc_common.Ctx(str(board))
        c = _fx.cons(blocks=[_fx.boost_block()], loops=[_fx.boost_loop()],
                     nets=[_fx.NetRule("SW", 1.0, 0.5, None, False, _fx.SRC)])
        critical.route_loops(ctx, c)
        n = len(_fx.tracks_of(ctx, "SW"))
        log = power.route_power(ctx, c, skip_nets=set())
        self.assertEqual(log.failed, [])
        self.assertTrue(_connected(ctx, "SW"))
        self.assertGreaterEqual(len(_fx.tracks_of(ctx, "SW")), n)

    def test_pad_only_on_front_in_inner_only_net_needs_via(self):
        board, _ = testing.boost_fixture(self.tmp, layers=4)
        ctx = rc_common.Ctx(str(board))
        c = _fx.cons(nets=[_fx.NetRule("VOUT", 0.5, 0.5, ["In1.Cu"], False, _fx.SRC)])
        log = power.route_power(ctx, c, skip_nets=set())
        self.assertEqual([n for n, _ in log.failed], ["VOUT"])
        self.assertIn("needs via", log.failed[0][1])

    def _tht_pair(self):
        board = testing.make_board(self.tmp, (30.0, 20.0), 4, {"Power": {"track_width": 0.5, "nets": ["VIN"]}})
        hdr = ("Connector_PinHeader_2.54mm", "PinHeader_1x02_P2.54mm_Vertical")
        testing.add_fp(board, "J1", *hdr, (6, 8), nets={"1": "VIN", "2": "GND"})
        testing.add_fp(board, "J2", *hdr, (22, 8), nets={"1": "VIN", "2": "GND"})
        return rc_common.Ctx(str(board))

    def test_no_tracks_layer_is_never_used_by_script_legs(self):        # final review I3
        ctx = self._tht_pair()
        c = _fx.cons(nets=[_fx.NetRule("VIN", 1.0, 0.5, ["In1.Cu", "In2.Cu"], False, _fx.SRC)],
                     layers=[LayerRule("In1.Cu", True, [], _fx.SRC)])
        log = power.route_power(ctx, c, skip_nets=set())                  # THT pads: every layer carries both
        self.assertEqual(log.failed, [])
        vin = _fx.tracks_of(ctx, "VIN")
        self.assertTrue(vin)
        self.assertEqual({t.GetLayerName() for t in vin}, {"In2.Cu"})   # In1 (first allowed) is a no-tracks plane

    def test_forbidden_netclass_layer_is_skipped(self):
        ctx = self._tht_pair()
        c = _fx.cons(nets=[_fx.NetRule("VIN", 1.0, 0.5, None, False, _fx.SRC)],
                     layers=[LayerRule("F.Cu", False, ["Power"], _fx.SRC)])
        import netroute
        self.assertEqual(netroute.net_layer_names(ctx, c, "VIN"), ["In1.Cu", "In2.Cu", "B.Cu"])
        self.assertEqual(netroute.net_layer_names(ctx, c, "GND"), ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"])
        log = power.route_power(ctx, c, skip_nets=set())
        self.assertEqual(log.failed, [])
        self.assertNotIn("F.Cu", {t.GetLayerName() for t in _fx.tracks_of(ctx, "VIN")})

    def test_unknown_current_uses_given_width(self):
        board, _ = testing.boost_fixture(self.tmp)
        ctx = rc_common.Ctx(str(board))
        c = _fx.cons(nets=[_fx.NetRule("VIN", None, 0.5, None, False, _fx.SRC)])
        power.route_power(ctx, c, skip_nets=set())
        self.assertTrue(all(abs(pcbnew.ToMM(t.GetWidth()) - 0.5) < 1e-6 for t in _fx.tracks_of(ctx, "VIN")))


class SensitiveTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
        self.board, _ = testing.boost_fixture(self.tmp)
        # SIG_A needs a second pad to be routable; rotated so pad 1 faces U2
        testing.add_fp(self.board, "R5", *R06, (26.0, 39.0), rot=180, nets={"1": "SIG_A", "2": "SIG_E"})
        # a bit of switch-node copper that the straight SIG_A route would pass 4.6 mm from
        testing.add_track(self.board, "SW", [(31.8, 42.2), (32.2, 42.2)], 0.5)

    def load(self):
        ctx = rc_common.Ctx(str(self.board))
        _fx.compact_loop(ctx)
        return ctx

    def constraints(self, apart=True):
        blocks = [_fx.boost_block(), Block("B2", "mcu", "U2", ["U2", "R5"], None, _fx.SRC)]
        ka = [KeepApart("net:SW", "U2", 5.0, _fx.SRC)] if apart else []
        return _fx.cons(blocks=blocks, loops=[_fx.boost_loop()], keep_apart=ka)

    def test_sensitive_route_keeps_away_from_sw(self):
        ctx = self.load()
        c = self.constraints()
        self.assertEqual([n for n, _ in critical.route_loops(ctx, c).failed if n != "U1_loop"], [])   # legs routed
        log = signals.route_sensitive(ctx, c)
        self.assertIn("SIG_A", log.routed)
        self.assertGreaterEqual(_fx.min_dist_tracks(ctx, "SIG_A", "SW"), 5.0 - 0.05)
        sig = _fx.tracks_of(ctx, "SIG_A")
        self.assertTrue(all(t.IsLocked() and abs(pcbnew.ToMM(t.GetWidth()) - 0.2) < 1e-6 for t in sig))
        # power nets of the mcu block (class Power) are not signals
        self.assertTrue(all(n not in log.routed for n in ("GND", "VOUT")))
        skipped = dict(log.skipped)                       # dropped candidates are reported, not silent
        self.assertIn("ground", skipped["GND"])
        self.assertIn("net class Power", skipped["VOUT"])
        self.assertIn("single pad", skipped["SIG_B"])

    def test_keep_apart_is_what_moves_the_route(self):
        ctx = self.load()
        c = self.constraints(apart=False)
        critical.route_loops(ctx, c)
        log = signals.route_sensitive(ctx, c)
        self.assertIn("SIG_A", log.routed)
        self.assertLess(_fx.min_dist_tracks(ctx, "SIG_A", "SW"), 5.0 - 0.05)

    def test_feedback_net_is_routed(self):
        ctx = self.load()
        c = self.constraints()
        critical.route_loops(ctx, c)
        log = signals.route_sensitive(ctx, c)
        self.assertIn("FB", log.routed)
        self.assertNotIn("FB", [n for n, _ in log.failed])
        self.assertTrue(_connected(ctx, "FB"))
        fb = _fx.tracks_of(ctx, "FB")
        self.assertTrue(fb)
        self.assertTrue(all(abs(pcbnew.ToMM(t.GetWidth()) - 0.2) < 1e-6 for t in fb))     # Default class width

    def test_feedback_net_in_custom_class_uses_its_class_width(self):
        import json
        pro = self.board.with_suffix(".kicad_pro")
        d = json.loads(pro.read_text(encoding="utf-8"))
        sig = dict(d["net_settings"]["classes"][0], name="Sig", track_width=0.3, priority=1)
        d["net_settings"]["classes"].append(sig)
        d["net_settings"]["netclass_patterns"].append({"netclass": "Sig", "pattern": "FB"})
        pro.write_text(json.dumps(d), encoding="utf-8")
        ctx = self.load()
        c = self.constraints()
        critical.route_loops(ctx, c)
        log = signals.route_sensitive(ctx, c)
        self.assertIn("FB", log.routed)
        self.assertTrue(_connected(ctx, "FB"))
        self.assertTrue(all(abs(pcbnew.ToMM(t.GetWidth()) - 0.3) < 1e-6 for t in _fx.tracks_of(ctx, "FB")))

    def test_own_pad_inside_keep_apart_is_named_in_failure(self):
        ctx = self.load()
        c = self.constraints()
        c.keep_apart = [KeepApart("net:SW", "U2", 30.0, _fx.SRC)]      # SW copper is within 30 mm of the SIG_A pads
        critical.route_loops(ctx, c)
        log = signals.route_sensitive(ctx, c)
        why = dict(log.failed)["SIG_A"]
        self.assertIn("keep-apart net:SW ~ U2", why)

    def test_mcu_net_far_from_switching_block_is_left_alone(self):
        ctx = self.load()
        c = self.constraints()
        c.blocks[0].members = ["U1"]            # switching block shrinks to U1 at (22,25); U2 nets are > 10 mm away
        log = signals.route_sensitive(ctx, c)
        self.assertNotIn("SIG_A", log.routed)
        self.assertEqual(_fx.tracks_of(ctx, "SIG_A"), [])


class ClearanceTests(unittest.TestCase):
    """Foreign copper is kept apart by max(own class clearance, foreign class clearance); under -I only the
    .kicad_pro knows the classes, so the resolver set by netroute must be used."""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        b = testing.make_board(Path(t.name), size=(50.0, 50.0),
                               netclasses={"Power": {"track_width": 0.5, "clearance": 0.6, "nets": ["VP"]}})
        testing.add_fp(b, "R1", "Resistor_SMD", "R_0603_1608Metric", (10.0, 25), rot=180, nets={1: "A", 2: "N1"})
        testing.add_fp(b, "R2", "Resistor_SMD", "R_0603_1608Metric", (40.0, 25), nets={1: "A", 2: "N2"})
        testing.add_track(b, "VP", [(20, 25.7), (30, 25.7)], 0.5)       # 0.35 mm (edge to edge) from a straight A track at y = 25
        self.board = b

    def gap_to_vp(self, pts, w):
        from rc_common import seg_point_dist
        best = 1e9
        for a, c in zip(pts, pts[1:]):
            n = max(1, int(((c[0] - a[0]) ** 2 + (c[1] - a[1]) ** 2) ** 0.5 / 0.05))
            for k in range(n + 1):
                p = (a[0] + (c[0] - a[0]) * k / n, a[1] + (c[1] - a[1]) * k / n)
                best = min(best, seg_point_dist((20, 25.7), (30, 25.7), p) - 0.25 - w / 2)
        return best

    def test_default_net_keeps_power_class_clearance(self):
        import netroute
        ctx = rc_common.Ctx(str(self.board))
        pts = rc_common.grid_route(ctx, "A", "Default", pcbnew.F_Cu, (10.775, 25), (39.225, 25), 0.2, span=30.0)
        self.assertLess(self.gap_to_vp(pts, 0.2), 0.6)                  # without the resolver: Default 0.2 is used

        ctx = rc_common.Ctx(str(self.board))
        pa, pb = [p for p in ctx.pads if p.GetNetname() == "A"]
        ok, why = netroute.route_leg(ctx, "A", pa, pb, [pcbnew.F_Cu], 0.2)
        self.assertTrue(ok, why)
        trk = _fx.tracks_of(ctx, "A")
        segs = [((pcbnew.ToMM(t.GetStart().x), pcbnew.ToMM(t.GetStart().y)),
                 (pcbnew.ToMM(t.GetEnd().x), pcbnew.ToMM(t.GetEnd().y))) for t in trk]
        gap = min(self.gap_to_vp(list(s), 0.2) for s in segs)
        self.assertGreaterEqual(gap, 0.6 - 0.01)                        # max(0.2 own, 0.6 Power) wins


if __name__ == "__main__":
    unittest.main()

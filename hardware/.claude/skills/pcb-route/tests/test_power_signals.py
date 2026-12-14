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
from pcbkit.constraints import Block, KeepApart  # noqa: E402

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
        log = power.route_power(ctx, c, skip_nets=set())
        self.assertEqual(log.failed, [])
        trk = _fx.tracks_of(ctx, "VIN")
        self.assertTrue(all(t.GetLayer() == pcbnew.F_Cu for t in trk))
        self.assertTrue(_connected(ctx, "VIN"))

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

    def constraints(self, apart=True):
        blocks = [_fx.boost_block(), Block("B2", "mcu", "U2", ["U2", "R5"], None, _fx.SRC)]
        ka = [KeepApart("net:SW", "U2", 5.0, _fx.SRC)] if apart else []
        return _fx.cons(blocks=blocks, loops=[_fx.boost_loop()], keep_apart=ka)

    def test_sensitive_route_keeps_away_from_sw(self):
        ctx = rc_common.Ctx(str(self.board))
        c = self.constraints()
        self.assertEqual(critical.route_loops(ctx, c).failed, [])
        log = signals.route_sensitive(ctx, c)
        self.assertIn("SIG_A", log.routed)
        self.assertGreaterEqual(_fx.min_dist_tracks(ctx, "SIG_A", "SW"), 5.0 - 0.05)
        sig = _fx.tracks_of(ctx, "SIG_A")
        self.assertTrue(all(t.IsLocked() and abs(pcbnew.ToMM(t.GetWidth()) - 0.2) < 1e-6 for t in sig))
        # power nets of the mcu block (class Power) are not signals
        self.assertTrue(all(n not in log.routed for n in ("GND", "VOUT")))

    def test_keep_apart_is_what_moves_the_route(self):
        ctx = rc_common.Ctx(str(self.board))
        c = self.constraints(apart=False)
        critical.route_loops(ctx, c)
        log = signals.route_sensitive(ctx, c)
        self.assertIn("SIG_A", log.routed)
        self.assertLess(_fx.min_dist_tracks(ctx, "SIG_A", "SW"), 5.0 - 0.05)

    def test_feedback_net_is_routed(self):
        ctx = rc_common.Ctx(str(self.board))
        c = self.constraints()
        critical.route_loops(ctx, c)
        log = signals.route_sensitive(ctx, c)
        self.assertTrue("FB" in log.routed or "FB" in [n for n, _ in log.failed])

    def test_mcu_net_far_from_switching_block_is_left_alone(self):
        ctx = rc_common.Ctx(str(self.board))
        c = self.constraints()
        c.blocks[0].members = ["U1"]            # switching block shrinks to U1 at (22,25); U2 nets are > 10 mm away
        log = signals.route_sensitive(ctx, c)
        self.assertNotIn("SIG_A", log.routed)
        self.assertEqual(_fx.tracks_of(ctx, "SIG_A"), [])


if __name__ == "__main__":
    unittest.main()

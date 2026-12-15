import _paths  # noqa: F401  (must be first)
import tempfile
import unittest

import pcbnew

import rc_common
from pcbkit import testing


def _board(tmp):
    """Pads of net A at (10,25) and (40,25) (0603 pad 1 centres)."""
    b = testing.make_board(tmp, size=(50.0, 50.0))
    testing.add_fp(b, "R1", "Resistor_SMD", "R_0603_1608Metric", (10.825, 25), nets={1: "A", 2: "N1"})
    testing.add_fp(b, "R2", "Resistor_SMD", "R_0603_1608Metric", (40.825, 25), nets={1: "A", 2: "N2"})
    return b


class GridRouteTest(unittest.TestCase):
    def test_routes_around_obstacle_with_45_90_moves(self):
        with tempfile.TemporaryDirectory() as tmp:
            b = _board(tmp)
            testing.add_track(b, "B", [(25, 15), (25, 35)], 0.25)
            ctx = rc_common.Ctx(str(b))
            pts = rc_common.grid_route(ctx, "A", "Default", pcbnew.F_Cu, (10, 25), (40, 25), 0.25, span=30.0)
            self.assertIsNotNone(pts)
            self.assertEqual(pts[0], (10, 25))
            self.assertEqual(pts[-1], (40, 25))
            self.assertGreater(max(abs(p[1] - 25) for p in pts), 9.0)   # it had to go round the track ends
            self.assertTrue(all(rc_common.is_45(a, c) for a, c in zip(pts, pts[1:])))
            self.assertTrue(ctx.path_clear(pts, "A", "Default", pcbnew.F_Cu, 0.25))

    def test_returns_none_when_walled_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            b = _board(tmp)
            testing.add_track(b, "B", [(6, 21), (14, 21), (14, 29), (6, 29), (6, 21)], 0.25)
            ctx = rc_common.Ctx(str(b))
            self.assertIsNone(rc_common.grid_route(ctx, "A", "Default", pcbnew.F_Cu, (10, 25), (40, 25), 0.25, span=30.0))


def _pocket(cx, cy):
    """Obstacle round (cx, cy): a 1.0 mm disc with a closed pocket 0.45-0.95 mm north of the centre. Its free nodes are
    the nearest to the centre, but a track cannot leave the pocket (laemp U5.2: a node between the SOT-23 pin rows)."""
    def poly(pts):
        ol = pcbnew.SHAPE_LINE_CHAIN()
        for x, y in pts:
            ol.Append(pcbnew.VECTOR2I(pcbnew.FromMM(x), pcbnew.FromMM(y)))
        ol.SetClosed(True)
        s = pcbnew.SHAPE_POLY_SET()
        s.AddOutline(ol)
        return s
    import math
    disc = poly([(cx + 1.0 * math.cos(k * math.pi / 32), cy + 1.0 * math.sin(k * math.pi / 32)) for k in range(64)])
    disc.BooleanSubtract(poly([(cx - 0.3, cy - 0.95), (cx + 0.3, cy - 0.95), (cx + 0.3, cy - 0.45),
                               (cx - 0.3, cy - 0.45)]))
    return disc


class NeckTest(unittest.TestCase):
    """grid_route's optional neck (pcb-route R24): the stub from the pad is checked at the neck width, and every node
    within the neck length is a possible start, not only the nearest."""

    def test_neck_starts_from_any_node_within_the_neck_length(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = rc_common.Ctx(str(_board(tmp)))
            A, B = (10, 25), (40, 25)
            obs = [_pocket(*A)]
            pts = rc_common.grid_route(ctx, "A", "Default", pcbnew.F_Cu, A, B, 0.3, span=30.0, extra_obstacles=obs,
                                       neck_a=0.2, neck_len=1.5)
            self.assertIsNotNone(pts)
            self.assertEqual((pts[0], pts[-1]), (A, B))
            self.assertLessEqual(rc_common.dist(pts[0], pts[1]), 1.5 + 1e-9)       # the stub: drawn at the neck width
            self.assertGreater(rc_common.dist(pts[0], pts[1]), 1.0)                 # it starts outside the disc

    def test_neck_never_ends_on_a_pad_of_the_net(self):                  # laemp U2.4 -> D1.2
        # R1.1 (net A, the start) with R3.1 (net A) touching it to the north; an obstacle with a notch to the north
        # leaves free nodes only on those two pads within the neck length. A neck ending there is a thin pad-to-pad
        # run to layout-gate, so grid_route must not return one.
        with tempfile.TemporaryDirectory() as tmp:
            b = _board(tmp)
            testing.add_fp(b, "R3", "Resistor_SMD", "R_0603_1608Metric", (10.825, 24.025), nets={1: "A", 2: "N3"})
            testing.add_fp(b, "R4", "Resistor_SMD", "R_0603_1608Metric", (10.825, 8.0), nets={1: "A", 2: "N4"})
            ctx = rc_common.Ctx(str(b))
            A, B = (10, 25), (10, 8)                                # north: the way out through the notch is shortest
            ring = _pocket(10, 25)                                  # reuse the disc ...
            notch = pcbnew.SHAPE_POLY_SET()
            ol = pcbnew.SHAPE_LINE_CHAIN()
            for x, y in ((9.7, 23.0), (10.3, 23.0), (10.3, 25.0), (9.7, 25.0)):
                ol.Append(pcbnew.VECTOR2I(pcbnew.FromMM(x), pcbnew.FromMM(y)))
            ol.SetClosed(True)
            notch.AddOutline(ol)
            ring.BooleanSubtract(notch)                             # ... opened to the north, over the two pads
            pts = rc_common.grid_route(ctx, "A", "Default", pcbnew.F_Cu, A, B, 0.3, span=30.0, extra_obstacles=[ring],
                                       neck_a=0.2)
            pads = [p for p in ctx.pads if p.GetNetname() == "A"]
            self.assertIsNotNone(pts)                               # it leaves another way (round the disc)
            q = rc_common.V(*pts[1])
            self.assertFalse(any(p.HitTest(q, 0) for p in pads), pts[:3])

    def test_without_a_neck_the_search_is_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = rc_common.Ctx(str(_board(tmp)))
            A, B = (10, 25), (40, 25)
            # the nearest free node is in the pocket and the plain search starts there only: no route, as before
            self.assertIsNone(rc_common.grid_route(ctx, "A", "Default", pcbnew.F_Cu, A, B, 0.3, span=30.0,
                                                   extra_obstacles=[_pocket(*A)]))
            plain = rc_common.grid_route(ctx, "A", "Default", pcbnew.F_Cu, A, B, 0.3, span=30.0)
            self.assertEqual(plain, rc_common.compress(plain))                       # no stub vertex kept


if __name__ == "__main__":
    unittest.main()

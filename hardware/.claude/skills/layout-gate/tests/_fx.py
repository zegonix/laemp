import _paths  # noqa: F401
import sys

sys.dont_write_bytecode = True
import pcbnew as pn  # noqa: E402
from pcbkit.constraints import Constraints, LayerRule, NetRule, Source  # noqa: E402

SRC = Source("user", "test")


def pad_pos(board, ref, num):
    b = pn.LoadBoard(str(board))
    for f in b.GetFootprints():
        if f.GetReference() == ref:
            p = f.FindPadByNumber(str(num)).GetPosition()
            return (pn.ToMM(p.x), pn.ToMM(p.y))
    raise KeyError(ref)


def add_filled_zone(board, net, layer, outline, fills=None):
    """Zone with outline `outline` (list of (x, y) mm) and a stored fill: `fills` (list of polygons), default the
    outline itself. Written without a refill, so the fill is exactly what the test passes."""
    from pcbkit import testing

    def go(b):
        lid = b.GetLayerID(layer)
        z = pn.ZONE(b)
        z.SetLayer(lid)
        ol = pn.SHAPE_LINE_CHAIN()
        for p in outline:
            ol.Append(testing._vec(*p))
        ol.SetClosed(True)
        z.Outline().AddOutline(ol)
        z.SetNet(testing._net(b, net))
        fill = pn.SHAPE_POLY_SET()
        for poly in (fills or [outline]):
            i = fill.NewOutline()
            for p in poly:
                fill.Append(testing._vec(*p).x, testing._vec(*p).y, i)
        z.SetFilledPolysList(lid, fill)
        z.SetIsFilled(True)
        z.SetNeedRefill(False)
        b.Add(z)
    testing._edit(board, go)


def add_real_zone(board, net, layer, outline, connection="THERMAL"):
    """Zone refilled by pcbnew.ZONE_FILLER, so the stored fill has real thermal-relief holes and spokes."""
    from pcbkit import testing

    def go(b):
        z = pn.ZONE(b)
        z.SetLayer(b.GetLayerID(layer))
        ol = pn.SHAPE_LINE_CHAIN()
        for p in outline:
            ol.Append(testing._vec(*p))
        ol.SetClosed(True)
        z.Outline().AddOutline(ol)
        z.SetNet(testing._net(b, net))
        z.SetPadConnection(getattr(pn, "ZONE_CONNECTION_" + connection))
        b.Add(z)
        pn.ZONE_FILLER(b).Fill(b.Zones())
    testing._edit(board, go)


def rect(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def net_rule(net, current, width):
    return NetRule(net, current, width, None, False, SRC)


def cons(nets=(), layers=()):
    return Constraints(board="proj", nets=list(nets), layers=list(layers))


def cons_loops(loops):
    return Constraints(board="proj", loops=list(loops))


def layer_rule(layer, no_tracks=True, forbidden=()):
    return LayerRule(layer, no_tracks, list(forbidden), SRC)

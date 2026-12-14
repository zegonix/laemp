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


def net_rule(net, current, width):
    return NetRule(net, current, width, None, False, SRC)


def cons(nets=(), layers=()):
    return Constraints(board="proj", nets=list(nets), layers=list(layers))


def layer_rule(layer, no_tracks=True, forbidden=()):
    return LayerRule(layer, no_tracks, list(forbidden), SRC)

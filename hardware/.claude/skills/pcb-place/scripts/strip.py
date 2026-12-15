"""Strip routed copper from a board in memory so placement starts from bare footprints."""
import sys

sys.dont_write_bytecode = True


def strip_copper(board):
    """Remove tracks, arcs, vias and zones that are not rule areas. Returns {'tracks','arcs','vias','zones'} counts."""
    counts = {"tracks": 0, "arcs": 0, "vias": 0, "zones": 0}
    kinds = {"PCB_TRACK": "tracks", "PCB_ARC": "arcs", "PCB_VIA": "vias"}
    doomed = [(kinds[t.GetClass()], t) for t in list(board.Tracks()) if t.GetClass() in kinds]
    doomed += [("zones", z) for z in list(board.Zones()) if not z.GetIsRuleArea()]
    for key, item in doomed:     # snapshot first, remove at the end (SWIG iterators break after Remove)
        board.Delete(item)      # never Remove: a collected Remove()d wrapper corrupts pcbnew's SWIG types
        counts[key] += 1
    return counts

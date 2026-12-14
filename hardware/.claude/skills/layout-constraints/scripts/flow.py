"""Signal-flow ordering of function blocks."""
import heapq
import sys

sys.dont_write_bytecode = True

from blocks import is_ground, rail_nets, regulators


def _rank(block):
    return 0 if block.kind == "connector" else 2 if block.kind == "mcu" else 1


def flow_order(blocks, sch):
    """Block ids ordered source -> load. Edge A->B when A provides the rail B is supplied from."""
    rails = rail_nets(sch)
    regs = regulators(sch)
    pin_info = {}
    for net, data in (sch.get("nets") or {}).items():
        for p in (data or {}).get("pins") or []:
            r = p.get("component") or p.get("reference") or p.get("ref")
            pin_info.setdefault(r, []).append((net, str(p.get("pin_type", "")).lower()))

    provides, supplied = {}, {}
    for b in blocks:
        a = b.anchor
        pr, su = set(), set()
        if b.kind == "misc":
            provides[b.id], supplied[b.id] = pr, su
            continue
        if a in regs:
            f = regs[a]
            if f.get("output_rail"):
                pr.add(f["output_rail"])
            if f.get("input_rail"):
                su.add(f["input_rail"])
        elif b.kind == "connector":
            pr |= {n for n, _t in pin_info.get(a, []) if n in rails and not is_ground(n)}
        su |= {n for n, t in pin_info.get(a, [])
               if n in rails and not is_ground(n) and t == "power_in"}
        su -= pr
        provides[b.id], supplied[b.id] = pr, su

    ids = [b.id for b in blocks]
    rank = {b.id: _rank(b) for b in blocks}
    succ = {i: set() for i in ids}
    indeg = {i: 0 for i in ids}
    for a in ids:
        for b in ids:
            if a != b and b not in succ[a] and provides[a] & supplied[b]:
                succ[a].add(b)
                indeg[b] += 1
    connected = {i for i in ids if succ[i] or any(i in succ[j] for j in ids)}

    heap = [(rank[i], i, i) for i in ids if i in connected and indeg[i] == 0]
    heapq.heapify(heap)
    order = []
    while heap:
        _r, _n, cur = heapq.heappop(heap)
        order.append(cur)
        for nxt in succ[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                heapq.heappush(heap, (rank[nxt], nxt, nxt))
    rest = sorted(i for i in ids if i not in order)  # isolated blocks and any cycle members
    return order + rest


"""Stage 5: Freerouting for the nets the earlier stages left open, and the clean-up of what it adds.

patch_dsn   marks the plane layers (the `no_tracks` layers) `(type power)`, drops their wire_keepouts and restricts nets
            to their allowed layers with per-class `use_layer` (see references/freerouting.md).
run         DSN export, Freerouting, SES import on a loaded BOARD. Locked copper of the earlier stages is exported as
            `(type fix)` wiring, so Freerouting leaves it alone.
post_clean  removes what Freerouting must not leave: tracks on plane layers, tracks and vias it added on pour nets,
            and the dangling pieces the SES import leaves behind.
"""
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.dont_write_bytecode = True

import pcbnew as pn  # noqa: E402
from pcbkit import config, drc  # noqa: E402

NOISE = re.compile(r"memory leak|image handler")
PROGRESS = re.compile(r"pass #\d+|stagnation|fallback", re.I)   # Freerouting's per-pass and give-up lines
PASS_LINE = re.compile(r"Auto-routing pass #(\d+)\b.*?\((\d+) unrouted")
FALLBACK_START = re.compile(r"Routing fallback(?! skipped)", re.I)  # its own alternative strategies: full re-runs
STOP_LINE = re.compile(r"(?:The router's best score|Routing fallback skipped).*")     # why its passes stopped
FINAL_LINE = re.compile(r"Auto-routing stage completed.*?final score: [\d.]+ \((\d+) unrouted")
DEFAULT_TIMEOUT_S = 900
# Freerouting 2.6 stops by itself once its score has not improved for `stagnation_pass_limit` passes (default 10), and
# a stagnation stop always starts its fallback: the whole job re-run with 6 "alternative strategies"; after that an
# optimizer runs, and the session file is only written at the very end (laemp: stagnation after ~9.5 min, then the
# 900 s timeout, nothing imported). It writes no intermediate session and has no snapshot option, so a run stopped
# early has nothing to import. A stop at the pass limit skips the fallback ("Routing fallback skipped: the pass loop
# stopped at its pass limit"); `explore_fallback_strategies=false` is accepted but does not stop it (checked on laemp).
# So the stagnation limit is set above the pass limit (the run always ends at -mp passes, or earlier when everything
# is routed) and the optimizer is off (the route clean-up tidies the copper): the session is written as soon as the
# passes end. These settings are not in the CLI help; Freerouting warns about unknown ones ("Unknown settings
# property").
def settings(passes):
    return ["--router.autorouter.stagnation_pass_limit=%d" % (int(passes) + 1), "--router.optimizer.enabled=false"]
DANGLING = ("track_dangling", "via_dangling")
POS_TOL_MM = 0.05


# ---- DSN patching ------------------------------------------------------------------------------------------------
def _skip_string(t, i):
    """t[i] is a double quote: index after the closing quote."""
    j = t.find('"', i + 1)
    return len(t) if j < 0 else j + 1


def _close_of(t, i):
    """Index of the ')' that closes the '(' at t[i] (double-quoted strings are skipped)."""
    depth = 0
    while i < len(t):
        ch = t[i]
        if ch == '"':
            i = _skip_string(t, i)
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise ValueError("unbalanced parentheses in DSN")


_TOKEN = re.compile(r'"[^"]*"|[^\s()"]+')


def _unquote(tok):
    return tok[1:-1] if len(tok) >= 2 and tok[0] == tok[-1] == '"' else tok


def _header_end(s, i):
    """Index of the first '(' at or after i outside double quotes (len(s) if none)."""
    while i < len(s):
        if s[i] == '"':
            i = _skip_string(s, i)
            continue
        if s[i] == "(":
            return i
        i += 1
    return len(s)


def _split_class(body, net_layers, net_widths=None, unit_per_mm=1000.0):
    """One `(class NAME nets... (circuit ...) (rule ...))` block split by the nets' allowed layers and track widths:
    nets without a restriction or width stay in NAME, every distinct (layer set, width) gets its own copy NAME_L<k> with
    `(use_layer ...)` in its circuit and/or its `(width ...)` set to the net's trunk width (ruling R28: GND and the
    pours at least 0.5 mm, never Freerouting's class default). Net tokens are copied verbatim (quoting kept)."""
    net_widths = net_widths or {}
    start = len("(class")
    hdr_end = _header_end(body, start)
    header = body[start:hdr_end]
    toks = _TOKEN.findall(header)
    if not toks:
        return body
    name, nets = toks[0], toks[1:]
    ws = header[len(header.rstrip()):] or " "             # the original break before the first sub-expression
    rest = ws + body[hdr_end:-1]                           # sub-expressions and closing whitespace
    groups = {}
    for tok in nets:
        layers = net_layers.get(_unquote(tok))
        w = net_widths.get(_unquote(tok))
        groups.setdefault((tuple(layers) if layers else None, round(w, 4) if w else None), []).append(tok)
    if list(groups) == [(None, None)]:
        return body
    out = []
    if (None, None) in groups:
        out.append("(class %s %s%s)" % (name, " ".join(groups[(None, None)]), rest))
    keys = sorted((k for k in groups if k != (None, None)), key=lambda k: (k[0] or (), k[1] or 0.0))
    for k, (layers, w) in enumerate(keys, 1):
        cname = '"%s_L%d"' % (_unquote(name), k) if name.startswith('"') else "%s_L%d" % (name, k)
        r = rest
        if layers:
            use = "(use_layer %s)" % " ".join(layers)
            m = re.search(r"\(circuit\b", r)
            r = r[:m.end()] + " " + use + r[m.end():] if m else " (circuit %s)%s" % (use, r)
        if w:
            r = re.sub(r"\(width\s+[\d.]+\)", "(width %g)" % round(w * unit_per_mm, 3), r, count=1)
        out.append("(class %s %s%s)" % (cname, " ".join(groups[(layers, w)]), r))
    return "\n    ".join(out)


def restrict_classes(text, net_layers, net_widths=None):
    """DSN text with the nets of `net_layers` ({net: [layer names]}) moved into classes that may only use those layers
    (Specctra `(circuit (use_layer ...))`, which Freerouting reads per class), and the nets of `net_widths` ({net: mm})
    into classes with that track width."""
    if not net_layers and not net_widths:
        return text
    net_layers = net_layers or {}
    um = re.search(r"\(unit\s+(\w+)\)", text)
    unit_per_mm = {"um": 1000.0, "mm": 1.0, "mil": 1000.0 / 25.4, "inch": 1.0 / 25.4}.get(um.group(1) if um else "um", 1000.0)
    a = text.find("(network")
    if a < 0:
        return text
    b = _close_of(text, a)
    seg, out, i = text[a:b + 1], [], 0
    for m in re.finditer(r"\(class\s", seg):
        if m.start() < i:
            continue
        end = _close_of(seg, m.start())
        out += [seg[i:m.start()], _split_class(seg[m.start():end + 1], net_layers, net_widths, unit_per_mm)]
        i = end + 1
    out.append(seg[i:])
    return text[:a] + "".join(out) + text[b + 1:]


def drop_planes(text, keep_layers):
    """DSN text without the `(plane NET (polygon LAYER ...))` conduction areas on layers outside `keep_layers`.
    KiCad exports every zone as a plane with its zone *outline*; Freerouting then counts every pad of the net inside
    that outline as connected and never routes it. On a layer that also carries tracks the real fill is cut into
    islands (laemp route3: the B.Cu GND fill in 30 pieces, 51 of 73 GND pads cut off from the In1 plane, 39 of 49
    open connections), so only the planes on the `no_tracks` layers, which nothing can cut, stay."""
    keep = set(keep_layers)
    out, i = [], 0
    for m in re.finditer(r"\(plane\s", text):
        if m.start() < i:
            continue
        end = _close_of(text, m.start())
        poly = re.search(r'\((?:polygon|rect|path|circle)\s+"?([^\s")]+)"?', text[m.start():end + 1])
        if poly and poly.group(1) not in keep:
            line_start = text.rfind("\n", 0, m.start()) + 1
            cut_from = line_start if not text[line_start:m.start()].strip() else m.start()
            nl = text.find("\n", end)
            cut_to = nl + 1 if nl >= 0 and not text[end + 1:nl].strip() else end + 1
            out.append(text[i:cut_from])
            i = cut_to
    out.append(text[i:])
    return "".join(out)


def patch_dsn(src, dst, plane_layers, net_layers=None, net_widths=None):
    """Write dst = src with every layer of `plane_layers` typed `power` and every wire_keepout on those layers removed.
    Other keepouts stay: a rule area that also forbids vias or fills is a real obstacle, only the 'no tracks' area
    (exported as wire_keepout) would make Freerouting refuse vias through a plane layer as well.
    net_layers {net: [layer names]}: per-net layer restrictions (layer rules), written as restricted classes.
    Planes (zones) on any other layer are dropped (drop_planes), so Freerouting routes the pads of pour nets there."""
    text = Path(src).read_text(encoding="utf-8")
    text = restrict_classes(text, net_layers, net_widths)
    text = drop_planes(text, plane_layers)
    planes = set(plane_layers)
    for name in planes:
        q = re.escape(name)
        text = re.sub(r'\(layer\s+"?%s"?\s*\(type\s+\w+\)' % q, "(layer %s (type power)" % name, text)
    out, i = [], 0
    for m in re.finditer(r"\(wire_keepout\b", text):
        if m.start() < i:
            continue
        end = _close_of(text, m.start())
        body = text[m.start():end + 1]
        poly = re.search(r'\((?:polygon|rect|path|circle)\s+"?([^\s")]+)"?', body)
        if poly and poly.group(1) in planes:
            line_start = text.rfind("\n", 0, m.start()) + 1
            cut_from = line_start if not text[line_start:m.start()].strip() else m.start()
            nl = text.find("\n", end)
            cut_to = nl + 1 if nl >= 0 and not text[end + 1:nl].strip() else end + 1
            out.append(text[i:cut_from])
            i = cut_to
    out.append(text[i:])
    Path(dst).write_text("".join(out), encoding="utf-8")


# ---- Freerouting -------------------------------------------------------------------------------------------------
def _filtered(*streams):
    return "\n".join(l for s in streams for l in (s or "").splitlines() if not NOISE.search(l))


def unrouted_count(board):
    board.BuildConnectivity()
    return int(board.GetConnectivity().GetUnconnectedCount(True))


def kill_tree(pid):
    """Kill a process and every child it started (the Freerouting launcher starts a Java VM)."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True)
    else:
        try:
            os.killpg(os.getpgid(pid), 9)
        except OSError:
            pass


class FreeroutingStopped(RuntimeError):
    """Freerouting was stopped (timeout, or its fallback re-runs started anyway) before it wrote a session file.
    `progress` is progress(log) of what it printed."""

    def __init__(self, message, progress=None):
        super().__init__(message)
        self.progress = progress or {}


def progress(log):
    """What Freerouting's log says about its passes: {"passes": [(n, unrouted)], "best": (n, unrouted) with the fewest
    unrouted (earliest on a tie) or None, "last": last (n, unrouted) or None, "stop": the line saying why its passes
    stopped or "", "final_unrouted": unrouted count of the result it saved (its stage-completed line) or None}."""
    ls = log.splitlines()
    passes = [(int(m.group(1)), int(m.group(2))) for m in map(PASS_LINE.search, ls) if m]
    stops = [m.group(0).strip() for m in map(STOP_LINE.search, ls) if m]
    finals = [int(m.group(1)) for m in map(FINAL_LINE.search, ls) if m]
    return {"passes": passes, "best": min(passes, key=lambda p: (p[1], p[0])) if passes else None,
            "last": passes[-1] if passes else None, "stop": stops[-1] if stops else "",
            "final_unrouted": finals[-1] if finals else None}


POLL_S = 0.2


def _run_watched(cmd, timeout, kw):
    """Run Freerouting, reading its output as it comes. It is stopped (process tree killed) on the timeout, or as soon
    as it starts its fallback re-runs (a safety net: settings() avoids them). Returns (lines, why stopped or None,
    exit code)."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, **kw)
    lines, seen = [], {"fallback": False}

    def read():
        for line in proc.stdout:
            lines.append(line.rstrip("\n"))
            if FALLBACK_START.search(line):
                seen["fallback"] = True

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    t0, why = time.monotonic(), None
    while proc.poll() is None:
        if seen["fallback"]:
            why = "its fallback strategies started"
        elif time.monotonic() - t0 > timeout:
            why = "timed out after %s s" % timeout
        if why:
            kill_tree(proc.pid)
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
            break
        time.sleep(POLL_S)
    reader.join(10)
    return list(lines), why, proc.returncode


def run(board, work, plane_layers, passes=30, timeout=DEFAULT_TIMEOUT_S, net_layers=None, net_widths=None):
    """Export `board` (a loaded BOARD) as DSN, route with Freerouting and import the SES into the same BOARD.
    net_layers: per-net allowed layer names for the DSN classes (see patch_dsn). Freerouting runs with settings(passes), so it
    writes its session as soon as its passes stop (stagnation or the pass limit).
    Raises pcbkit.config.ToolMissing when Freerouting is not installed, FreeroutingStopped when it had to be stopped
    (timeout, or fallback re-runs) before writing a session (Freerouting 2.6 writes it only at the end and has no
    snapshot option, so there is nothing to import then), RuntimeError on any other failure.
    Returns {"unrouted": ratsnest links left (zones as filled), "log": Freerouting output without KiCad noise,
    "progress": progress(log)}."""
    exe = config.freerouting_exe()
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    raw, dsn, ses = work / "raw.dsn", work / "in.dsn", work / "out.ses"
    ses.unlink(missing_ok=True)
    if not pn.ExportSpecctraDSN(board, str(raw)):
        raise RuntimeError("DSN export failed")
    patch_dsn(raw, dsn, plane_layers, net_layers, net_widths)
    cmd = [str(exe), "-de", str(dsn), "-do", str(ses), "-mp", str(int(passes)), "-mt", "1"] + settings(passes)
    kw = {} if os.name == "nt" else {"start_new_session": True}
    lines, why, code = _run_watched(cmd, timeout, kw)
    log = _filtered("\n".join(lines))
    (work / "freerouting.log").write_text(log + "\n", encoding="utf-8")
    prog = progress(log)
    if why and not ses.is_file():
        last = [l for l in log.splitlines() if PROGRESS.search(l)][-1:]
        best = prog["best"]
        raise FreeroutingStopped(
            "Freerouting stopped: %s (process tree killed), before it wrote a session file, so nothing was imported%s; "
            "log: %s%s" % (why, "; best pass #%d with %d unrouted" % best if best else "", work / "freerouting.log",
                           "; last progress: " + last[0].strip()[-200:] if last else ""), prog)
    if not ses.is_file():
        raise RuntimeError("Freerouting wrote no session file (exit %s): %s" % (code, log[-800:]))
    if not pn.ImportSpecctraSES(board, str(ses)):
        raise RuntimeError("SES import failed")
    return {"unrouted": unrouted_count(board), "log": log, "progress": prog}


# ---- post clean --------------------------------------------------------------------------------------------------
def _save_keep_project(board, path):
    """pcbnew.SaveBoard rewrites the .kicad_pro (dropping net classes): put ours back."""
    pro = Path(path).with_suffix(".kicad_pro")
    keep = pro.read_bytes() if pro.is_file() else None
    pn.SaveBoard(str(path), board)
    if keep is not None:
        pro.write_bytes(keep)


def _refill(board):
    board.BuildConnectivity()
    pn.ZONE_FILLER(board).Fill(board.Zones())
    board.BuildConnectivity()


def _is_via(t):
    return t.GetClass() == "PCB_VIA"


def _remove_pour_net_items(board, nets):
    """Remove the unlocked tracks and vias of each pour net unless that leaves more of the board unconnected (the zone
    fills count as connections). Returns (items removed, nets restored).

    pcbnew (KiCad 10) hazard: BOARD.Remove(item) hands the C++ item to its Python wrapper (thisown=1), and when that
    wrapper is garbage-collected the item's destruction corrupts pcbnew's SWIG type table for the whole process (every
    later wrapper comes back as a bare SwigPyObject, LoadBoard included). So the trial removal here keeps `mine`
    referenced until each item is either put back (Add returns ownership to the board) or, when the removal stands,
    put back and then Deleted (BOARD.Delete frees the item on the C++ side and detaches the wrapper). A removed but not
    re-added wrapper is never let go. Elsewhere items that go for good use board.Delete directly."""
    removed, restored = 0, []
    if not nets:
        return removed, restored
    _refill(board)
    for net in sorted(nets):
        mine = [t for t in board.Tracks() if t.GetNetname() == net and not t.IsLocked()]
        if not mine:
            continue
        before = unrouted_count(board)
        for t in mine:
            board.Remove(t)
        _refill(board)
        worse = unrouted_count(board) > before
        for t in mine:
            board.Add(t)                     # back on the board in both cases, so no wrapper owns a detached item
        if worse:
            _refill(board)
            restored.append(net)
        else:
            for t in mine:
                board.Delete(t)              # the trial showed the net stays connected: free them for good
            board.BuildConnectivity()        # same copper as the trial fill, so no refill needed
            removed += len(mine)
        del mine
    return removed, restored


def _dangling_items(report):
    """[(net, (x, y))] of the DRC's dangling track and via items."""
    out = []
    for v in report.get("violations", []):
        if v.get("type") not in DANGLING:
            continue
        for it in v.get("items") or []:
            pos = it.get("pos") or {}
            m = re.search(r"\[([^\]]*)\]", it.get("description", ""))
            if "x" in pos and "y" in pos:
                out.append((m.group(1) if m else None, (float(pos["x"]), float(pos["y"]))))
    return out


def _at(t, net, pos):
    if net is not None and t.GetNetname() != net:
        return False
    pts = [(pn.ToMM(t.GetPosition().x), pn.ToMM(t.GetPosition().y))] if _is_via(t) else \
        [(pn.ToMM(p.x), pn.ToMM(p.y)) for p in (t.GetStart(), t.GetEnd())]
    return any(abs(x - pos[0]) <= POS_TOL_MM and abs(y - pos[1]) <= POS_TOL_MM for x, y in pts)


def _free_end(board, t, others):
    """True when an end of track `t` touches no pad, via or other track of its net (a stub's loose end)."""
    for p in (t.GetStart(), t.GetEnd()):
        if any(f_pad.IsOnLayer(t.GetLayer()) and f_pad.GetNetname() == t.GetNetname() and f_pad.HitTest(p, 0)
               for f in board.GetFootprints() for f_pad in f.Pads()):
            continue
        if any(o is not t and o.GetNetname() == t.GetNetname() and
               ((_is_via(o) and (o.GetPosition() - p).EuclideanNorm() <= pn.FromMM(POS_TOL_MM)) or
                (not _is_via(o) and o.GetLayer() == t.GetLayer() and
                 any((q - p).EuclideanNorm() <= pn.FromMM(POS_TOL_MM) for q in (o.GetStart(), o.GetEnd()))))
               for o in others):
            continue
        return True
    return False


def post_clean(board_path, c, plane_layers, max_rounds=5):
    """Clean the board file in place (see the module docstring). Locked copper is never removed, so the stages'
    tracks and the thermal/stitching vias stay. Returns counts: plane_tracks_removed, pour_items_removed,
    restored_nets (pour nets whose Freerouting copper had to stay because the net would open), dangling_removed,
    dangling_left, rounds."""
    board_path = Path(board_path)
    planes = set(plane_layers)
    pour_nets = {p.net for p in c.pours}
    board = pn.LoadBoard(str(board_path))
    stray = [t for t in board.Tracks() if not _is_via(t) and not t.IsLocked() and t.GetLayerName() in planes]
    for t in stray:
        board.Delete(t)                     # Delete, never Remove: see _remove_pour_net_items
    pour_removed, restored = _remove_pour_net_items(board, pour_nets)
    _save_keep_project(board, board_path)
    res = {"plane_tracks_removed": len(stray), "pour_items_removed": pour_removed, "restored_nets": restored,
           "dangling_removed": 0, "dangling_left": 0, "rounds": 0}
    with tempfile.TemporaryDirectory(prefix="route-clean-") as tmp:
        for rnd in range(max_rounds + 1):
            report = drc.run_drc(board_path, Path(tmp) / "drc.json", parity=False)
            found = _dangling_items(report)
            res["dangling_left"] = len(found)
            if not found or rnd == max_rounds:
                break
            board = pn.LoadBoard(str(board_path))
            gone = 0
            everything = list(board.Tracks())
            hit = [t for t in everything if not t.IsLocked() and any(_at(t, net, pos) for net, pos in found)]
            # a via is dangling only on its own; a track only when it has a loose end (the DRC position can also be
            # the shared end of a good track that a stub hangs on)
            doomed = [t for t in hit if _is_via(t) or _free_end(board, t, everything)]
            for t in doomed:
                board.Delete(t)
                gone += 1
            if not gone:
                break                                   # only locked items are left: nothing more we may remove
            _save_keep_project(board, board_path)
            res["dangling_removed"] += gone
            res["rounds"] = rnd + 1
    return res

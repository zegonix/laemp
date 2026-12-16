---
name: kicad-route-cleanup
description: Clean up the copper routing of a KiCad PCB after autorouting or rough hand routing. It gives every trace one consistent width (the net-class width, with short necks only at fine-pitch pads), removes Freerouting artifacts (0.15 mm necks, split and duplicate segments, stubs, tiny segments, pointless vias and via hops), straightens detours and staircases into 45-degree routes, chamfers sharp corners, and nudges small parts when that makes routing shorter or cleaner. Every change is clearance-checked and every pass is DRC-gated on a scratch copy before anything goes back to the project. Use this skill whenever someone wants to tidy, clean up, beautify, straighten or fix the routing/traces/tracks of a .kicad_pcb, complains about inconsistent trace widths, ugly autorouter output, Freerouting leftovers, wiggly or detouring traces, unnecessary vias, or asks to move parts so routing gets easier, even if they don't say "clean-up".
---

# KiCad route clean-up

Improve an already-routed board without breaking it. The guiding rule is that a clean-up must never trade a
working board for a prettier one: a change is kept only if it passes a clearance check and the DRC that
follows shows nothing new (no new error or warning type count, no new unconnected item, no new parity issue).

Scope is copper routing and small part moves. Silkscreen, BOM, schematic edits and fab outputs are out of
scope here (hand those to `pcb-layout-review` / `release-pcba-fabrication`).

## Tools

All scripts are in `scripts/` and run with KiCad's bundled Python (`pcbnew` and PyMuPDF live there):

```
$py = "C:\Program Files\KiCad\10.0\bin\python.exe"     # adjust for other KiCad versions or OSes
& $py -I -W ignore <skill>\scripts\<script>.py ...
```

| Script | What it does |
|---|---|
| `route_audit.py board [--json f]` | Read-only metrics: mixed-width traces, track under class width, sharp corners, off-45° segments, tiny/mergeable segments, dangling ends, single-layer vias, via hops, detours. Lists the worst offenders with coordinates |
| `run_cleanup.py board --work DIR [--pass-args "..."]` | Copies the project to `DIR/proj`, runs a baseline DRC and audit, then runs each pass with `route_fix.py`, DRC-gates it, retries with offending spots excluded, and writes `DIR/accepted.kicad_pcb` plus `DIR/report.md` |
| `route_fix.py board --pass NAME` | One pass in place: `tidy`, `vias`, `nudge`, `straighten`, `reroute`, `angles`, `unify` (see its `--help`) |
| `drc_gate.py before.json after.json` | The gate used by `run_cleanup.py` |
| `render_copper.py board out.png --layer F.Cu [--fixes step_*.fixes.json]` | PNG of one copper layer, tracks coloured by net class, red boxes around fixes |

## Workflow

1. **Preflight (don't skip; each item has bitten before, see `references/pitfalls.md`).**
   - Find the board and its `.kicad_pro` (same basename). Read the project's net classes.
   - Look for lock files `~*.lck` in the project folder. If KiCad has the project open, ask the user to
     close it: KiCad rewrites `.kicad_pro` from memory and will undo work. Don't close it yourself.
   - Note `git status` and the board's hash so you can tell later whether someone changed it meanwhile.
   - Read project notes if present (for laemp: `references/laemp.md`), especially parts that must not move
     and DRC items that are already waived.

2. **Audit.** Run `route_audit.py` on the project board. Tell the user in a few lines what is wrong
   (counts plus the worst examples) before changing anything.

3. **Run the clean-up on a scratch copy.**
   ```
   & $py -I -W ignore <skill>\scripts\run_cleanup.py <board> --work <scratchpad>\route-cleanup-<date> `
         --pass-args "--keep <fixed refs>"
   ```
   - Default pass order: `tidy, vias, nudge, straighten, reroute, angles, tidy, unify, tidy`. `reroute` fixes
     the traces the cheaper passes can't (rips each one up and routes it again at one width); `unify` comes
     late so the final geometry gets the final widths; `tidy` runs again to merge segments others split.
   - On laemp (≈ 100 nets) a full run takes about 2–3 minutes.
   - Pass every part whose position is a design decision through `--keep` (LEDs on a ring, connectors,
     modules, mechanically placed parts). Connectors, holes, fiducials and test points are kept by default;
     only SMD parts with at most 8 pads and no via in a pad are candidates. Use `--no-nudge` if the user
     doesn't want any part moved.
   - Useful options in `--pass-args`: `--max-move 0.5` (smaller part moves), `--neck 0.8` (shorter allowed
     necks), `--chamfer90` (also soften right angles).
   - Runs take a few minutes; start them in the background and wait for completion.

4. **Check the result yourself, not just the gate.**
   - Read `report.md`: DRC before/after, metrics before/after, pass status, parts moved, traces left blocked.
   - Render every copper layer (`--layer F.Cu`, `In1.Cu`, …) of `DIR/proj/<name>.kicad_pcb` (the accepted board inside its project copy; a board
     opened away from its `.kicad_pro` loses its net classes and everything looks like Default) with
     `--fixes DIR/step_*.fixes.json`, and render the original for comparison. Look at them; check that moved
     parts still make sense (a decoupling cap must stay close to its pin; a feedback part near its IC).
   - Re-run `route_audit.py` on `DIR/proj/<name>.kicad_pcb` for the remaining worst items.
   - If a pass was rejected, its gate column says which DRC count rose. You can rerun that pass alone
     (`route_fix.py`) with different options, or leave it.

5. **Traces the passes could not fix** (listed under "left mixed or below class width" and "Remaining items"):
   these need a routing change. Small cases can be hand-routed with clearance-checked segments
   (`Ctx.path_clear` in `rc_common.py`); cases blocked by a part's position may justify a bigger move and a
   local reroute, which follows `references/move-and-reroute.md` and needs the user's go-ahead because it
   changes placement.

6. **Apply.** Only after the user has seen the summary (or asked you to just do it):
   - Confirm KiCad is closed and the project board still has the hash you noted.
   - Back up the project board, then copy `accepted.kicad_pcb` over it. Only the board file changes; the
     passes never edit the schematic or project file.
   - Run DRC with schematic parity on the project itself and confirm it matches the report.
   - Don't commit unless the user asks.

7. **Report** what changed: metrics before/after, parts moved (ref and offset), what was rejected and why,
   what still needs manual work, and where the backup is.

## How the passes decide (so you can explain or tune them)

- **One width per trace.** A trace (chain) runs between pads, vias and junctions. Target width = the larger
  of the net-class width and the widest width already in the trace; if that doesn't fit, the next smaller
  standard width, but never thinner than what is there. A segment entering a fine-pitch pad may stay
  narrower for at most `--neck` mm (it is split so only that piece stays thin). With `--neck 0` (what pcb-route
  passes: width per branch, no necks) nothing is split: a run ending on a pad narrower than the class width gets
  one width no wider than that pad, the others one width. If no single width fits, the trace is left alone and
  reported.
- **Straighten** shortcuts runs of vertices with the shortest clear straight or 45° dogleg path and keeps a
  change only if it saves at least 0.3 mm or 2 %.
- **Reroute** targets traces that are mixed-width, under class width or detouring. It rips up one trace at a
  time (keeping short pad necks), rasterises the obstacles around it on a 0.1 mm grid (`--grid`), and finds a
  new path with A* using only 0/45/90° moves, a penalty per turn and no acute turns. Width = class width or
  the widest already present, stepping down at most twice. A new route must pass the exact clearance check
  and be no more than 1.5× (or +4 mm) the old length. `--time-budget` caps the pass (default 300 s).
- **Nudge silkscreen check** uses exact glyph/shape collision (`GetEffectiveShape().Collide`), because a
  reference text's bounding box often overlaps a neighbouring outline already while the letters don't.
- **Nudge** tries part offsets on a 0.25 mm grid up to `--max-move`, drags the attached track ends, and keeps
  the best offset that is clearance-clean, keeps courtyards from overlapping more than before, stays inside the
  board and keepouts, and shortens or straightens the attached tracks.
- **Vias**: removes a via whose tracks are all on one layer, and replaces a short trip to the other layer and
  back with a direct route when one is clear. Nets with zones are skipped (their vias stitch pours).
- **Clearance checks** use each net class's clearance against foreign pads, tracks, vias, holes, no-track
  keepouts and the copper-to-edge rule. Other nets' zones are ignored because they refill around new
  copper. Sampling is every 0.1 mm, which is why the DRC gate still matters.

## Gotchas

- Same-net overlap counts as a connection; a trace may cross its own net's pads.
- Thinned power traces are an electrical problem, not just cosmetic: report any remaining under-class power
  or LED track with its length and expected current.
- The gate compares counts per type, so a pass that fixes one silk warning and creates another of the same
  type passes. Look at the renders.

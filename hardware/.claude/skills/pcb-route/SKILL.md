---
name: pcb-route
description: Route a placed KiCad board from scratch, after pcb-place's checkpoint was accepted. Switching-loop legs first, current-sized power tracks, agent-made pours (whole-board planes and block pours), thermal and stitching vias, Freerouting for the remaining nets, then Freerouting clean-up, route clean-up and the layout-gate. Everything runs on a scratch copy; the project is only written with apply_candidate on the user's go-ahead. Use when asked to route, autoroute or finish the routing of a placed board, or to re-run routing after the placement or constraints changed.
---

# pcb-route

Input is the placed board the user accepted at the placement checkpoint, plus its `constraints.yaml`
(layout-constraints) and optional `waivers.yaml`. Output is a candidate board in a scratch folder and a report.

## Tools

KiCad's bundled Python (`$py = "C:\Program Files\KiCad\10.0\bin\python.exe"`, override with `PCBKIT_KICAD_PY`):

```
& $py -I -W ignore <skill>\scripts\route.py <placed board> --constraints <layout>\constraints.yaml `
      --work <scratchpad>\route-<date> [--waivers <layout>\waivers.yaml] [--passes 30] [--keep "J1,U3"]
```

Exit 0 gate passed, 1 gate failed (the board is still written), 2 error (Freerouting missing, constraints stale,
`--work` equal to the input board's own work folder, KiCad error; the message says which). `--work` must be a new
folder: giving pcb-place's work folder (the one holding `proj/<board>`) would copy the board onto itself. Freerouting
is `PCBKIT_FREEROUTING` or `%USERPROFILE%\tools\freerouting\freerouting-cli.exe`. A run takes a few minutes; start
it in the background.

Stages, in order: `critical.py` (loop legs shortest first, then the rest of each switching node such as the
inductor pad, then the ground return legs at the loop width, falling back to the ground net's own width; locked)
-> `pours.py` (zones + refill; zone minimum width = the board's minimum track width) -> `power.py` (nets with a
rule, poured nets skipped; a block pour's fed pads that its fill does not reach are joined by a track to the
nearest pad on the pour's side) -> `signals.py` (feedback and sensitive nets, shortest first, keep-apart obstacles; a
net it cannot finish has its partial legs removed and is left whole to Freerouting) -> `vias.py` (thermal vias, GND
stitching) -> `freeroute.py` (Freerouting, best of up to three runs, then post-clean; in the DSN only the zones on plane
layers stay planes, so Freerouting routes the pads of outer-layer pours instead of taking them for connected) ->
plane joins (a pad of a plane net still cut off from its plane, e.g. in a B.Cu GND fill island, gets a locked via
next to it; route.md lists any that found no room) -> `run_cleanup.py` ->
refill -> layout-gate stage `routed`. The script stages route each leg on one layer as one run of one
width (width per branch, ruling R28; no necks): the net's trunk width (rule width, else class width, a pour net at
least 0.5 mm), or, when a pad is narrower than that, the pad's width (then 0.75 and 0.5 of it where obstacles leave
no room) for the whole run; each stage then snaps its runs so a leg that branches off another past a junction is at
the trunk width; a fine-pitch pad already joined starts no second leg when another pad of its net can. Runs end just
inside the pad edge, not at the centre (laemp's switching nodes: 5.01 mm centre to centre, 2.65 mm edge to edge).
A ground return of a net with a plane goes down to the plane through a locked via next to each pad instead of a
surface leg round the IC; route.md gives the loop area with the vias. Long legs search on a coarser grid, and a net whose pads only meet through a
via (an LED on top, its driver on the bottom) is listed as `skipped: left to Freerouting` with the leg named; the
script stages never place a via of their own. A leg that fails because a pad lies inside a no-tracks rule area
(e.g. a module's RF keepout) names the pad and the area: that is a placement problem. Every script-routed leg
obeys the layer rules: no `no_tracks` layer, no layer that forbids the net's class, only the net rule's
`layers_allowed`; Freerouting gets the same restrictions as DSN classes. Plane layers are exactly the `no_tracks`
layers (a GND fill on a signal layer is not a plane). Earlier stages lock their copper, so Freerouting and
post-clean leave it alone. Details of the Freerouting handling: `references/freerouting.md`.

## Workflow

1. **Preflight.** Confirm the placement checkpoint was accepted and `constraints.yaml` matches the board (a stale
   file stops the run with exit 2 and names the part, net or pad). Look for `~*.lck` in the project folder: if
   KiCad has the project open, ask the user to close it before any apply.
2. **Run `route.py`** on the placed board. No part moves after the placement checkpoint: every footprint is kept
   in place by the clean-up, and locked copper (stage tracks, thermal/stitching vias) is never changed by it. If a
   clean-up result changes locked copper it is discarded and `route.md` says so.
3. **Read `DIR/route.md`.** Per stage: routed, failed with reason, skipped, notes (pour widenings, stitching
   notes); then the unrouted nets after Freerouting and the gate table. A failed critical leg or a loop over its
   area limit is a placement problem: say so and propose moving parts (go back to pcb-place) instead of papering
   over it. A clean-up failure is recorded there too; the board is then the post-clean result.
4. **Look at the copper.** Render every copper layer of `DIR/proj/<board name>.kicad_pcb` (the routed board inside
   its project copy, which carries the net classes) with kicad-route-cleanup's `render_copper.py`
   (`render_copper.py <board> <out.png> --layer F.Cu`, then `In1.Cu`, ..., `B.Cu`) and view each PNG. Check loops,
   decoupling distance, pour shapes and necks, plane layers free of tracks, and the branch-width table (every branch
   width and the current it assumed: check those currents).
5. **Gate both boards.** Run layout-gate standalone (`gate.py <board> --constraints c.yaml --waivers w.yaml
   --stage routed --md out.md`) on the routed candidate **and on the current project board**; show the two tables
   side by side so the user sees what routing changed. The gate is absolute: 0 unconnected, 0 parity, no DRC item
   beyond `waivers.yaml`, loop areas within limit; a skipped DRC is incomplete, not passed.
6. **Apply only on the user's go-ahead**: `pcbkit.safewrite.apply_candidate(candidate, project_board,
   expected_hash, backup_dir)` with `project_board` and `expected_hash` taken from `DIR/source.json` (also in
   `route.md`): the hash pcb-place recorded before its scratch copy, carried forward by route.py, never a hash taken
   at apply time, so a project edited since placement is refused. It also refuses while KiCad has the project open,
   makes a backup and writes only the board file. Then DRC with schematic parity on the project and compare with
   the report. Never edit `.kicad_pro`. Never commit unless asked.
7. **Report**: gate table before/after, nets left unrouted and why, loops over limit, parts the clean-up moved,
   TBD currents, where the backup is.

## Gotchas

- Open the routed board from `DIR/proj/`, not a loose copy: without its `.kicad_pro` every net looks like Default.
- Freerouting (2.6) runs exactly `--passes` passes (fewer when everything is routed) and writes its session right
  after: its stagnation stop, which always started six fallback re-runs and hit the timeout with nothing imported, is
  set out of reach and its optimizer is off (references/freerouting.md). If it still has to be stopped (timeout, or
  the fallback starts), route.md says "imported nothing" and the run goes on with the best earlier run or the
  stages' copper. Connections it cannot make (pads inside keepouts, failed critical legs: see route.md) only cost
  passes; fix those rather than raising `--freerouting-timeout` or `--passes`.
- Freerouting adds tracks to pour nets and leaves dangling stubs; `post_clean` removes them. A pour net listed
  under `restored_nets` needs a via or a wider pour so the zone alone can carry it.
- Power nets with unknown current (`current_a: null`) are routed at the net-class width and listed as TBD in the
  gate report; ask the user for the current instead of letting it pass as checked.
- Passives smaller than 0603 are not wanted on laemp; a route that only works with smaller parts is a placement
  problem.

## Known limits (as of 2026-12-16)

On laemp (99 footprints, 4 layers) the best run (R28) still ended with exit 1, so no candidate was applied:

- **Open connections remain.** 8 connections stayed open, mostly around a dense buck (+24V input, BOOT, RT,
  +15V). The stages route switching legs, power and signals one net at a time, without rip-up between nets.
  Freerouting gets what is left, and a crowded IC can end up with no way out. Treat exit 1 with unconnected items
  as "finish by hand or re-place", never as a candidate to apply.
- **Branch current is a model.** A branch's current is the net current split evenly over the fed parts
  downstream. Pins of one part on the same net are not split yet: each VIN pin of a three-pin VIN part gets the
  part's whole current, so the gate can demand widths its fine-pitch pads can't take. Check the branch table in
  route.md before trusting a width finding on such a pad.
- **Freerouting's neck-down stays on.** Turned off, it can't enter 0.5 mm-pitch pins at full width
  (25 open against 16 on laemp). Its necks are snapped to one width per run afterwards. That can leave a whole
  run narrower than its class where there is no room to widen it, and the width gate reports it.
- **The clean-up's reroute** can occasionally leave an in-between width (seen once: 0.45 mm); the width gate
  catches it.
- **Silkscreen is out of scope**: update the board's silk waiver counts from the final DRC.

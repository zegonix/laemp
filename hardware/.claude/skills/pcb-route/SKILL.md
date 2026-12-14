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
KiCad error; the message says which). Freerouting is `PCBKIT_FREEROUTING` or
`%USERPROFILE%\tools\freerouting\freerouting-cli.exe`. A run takes a few minutes; start it in the background.

Stages, in order: `critical.py` (loop legs, shortest first, locked) -> `pours.py` (zones + refill) -> `power.py`
(nets with a rule, poured nets skipped) -> `signals.py` (feedback and sensitive nets, keep-apart obstacles) ->
`vias.py` (thermal vias, GND stitching) -> `freeroute.py` (Freerouting, then post-clean) -> `run_cleanup.py` -> refill
-> layout-gate stage `routed`. Plane layers are derived from the whole-board pour rules, never hard-coded; a
2-layer board has none. Earlier stages lock their copper, so Freerouting and post-clean leave it alone.
Details of the Freerouting handling: `references/freerouting.md`.

## Workflow

1. **Preflight.** Confirm the placement checkpoint was accepted and `constraints.yaml` matches the board (a stale
   file stops the run with exit 2 and names the part or net). Look for `~*.lck` in the project folder: if KiCad
   has the project open, ask the user to close it before any apply. Note the board's hash.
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
   decoupling distance, pour shapes and necks, plane layers free of tracks.
5. **Gate both boards.** Run layout-gate standalone (`gate.py <board> --constraints c.yaml --waivers w.yaml
   --stage routed --md out.md`) on the routed candidate **and on the current project board**; show the two tables
   side by side so the user sees what routing changed. The gate is absolute: 0 unconnected, 0 parity, no DRC item
   beyond `waivers.yaml`, loop areas within limit; a skipped DRC is incomplete, not passed.
6. **Apply only on the user's go-ahead**: `pcbkit.safewrite.apply_candidate(candidate, project_board,
   expected_hash, backup_dir)` (refuses while KiCad has the project open or the board hash changed, makes a
   backup, writes only the board file), then DRC with schematic parity on the project and compare with the report.
   Never edit `.kicad_pro`. Never commit unless asked.
7. **Report**: gate table before/after, nets left unrouted and why, loops over limit, parts the clean-up moved,
   TBD currents, where the backup is.

## Gotchas

- Open the routed board from `DIR/proj/`, not a loose copy: without its `.kicad_pro` every net looks like Default.
- Freerouting adds tracks to pour nets and leaves dangling stubs; `post_clean` removes them. A pour net listed
  under `restored_nets` needs a via or a wider pour so the zone alone can carry it.
- Power nets with unknown current (`current_a: null`) are routed at the net-class width and listed as TBD in the
  gate report; ask the user for the current instead of letting it pass as checked.
- Passives smaller than 0603 are not wanted on laemp; a route that only works with smaller parts is a placement
  problem.

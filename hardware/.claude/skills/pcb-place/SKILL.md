---
name: pcb-place
description: Place all components of a KiCad PCB from scratch, grouped by function block, around the parts the user has locked (connectors, holes, fixtures). It strips existing routing on a scratch copy, places each block around its anchor (switching loops tight, decoupling and feedback parts next to their pins), arranges the blocks inside the board outline along the signal flow with simulated annealing, runs the placement gate and writes a checkpoint report (placement.md) plus top and bottom renders for the user to review. Use this skill after layout-constraints whenever someone wants to place, re-place, or lay out the parts of a KiCad board before routing, asks for a block-wise or "from scratch" placement, or wants a placement checked against the switching-loop and keep-near/keep-apart rules, even if they don't say "pcb-place".
---

# pcb-place

Turns `constraints.yaml` (from `layout-constraints`) into a placed board. The project board is never written: the work
happens on a scratch copy in `<work>/proj`, and the user decides afterwards what goes back. Routing is a later step
(`pcb-route`), started only after the user accepted the placement.

```
$py = "C:\Program Files\KiCad\10.0\bin\python.exe"     # or env PCBKIT_KICAD_PY
& $py -I -W ignore <skill>\scripts\place.py <board.kicad_pcb> --constraints <project>\layout\constraints.yaml `
      --work <scratchpad>\place-<date> [--seed 1] [--lock "J1,J2,H1"]
```

## Workflow

1. **Constraints first.** `<project>\layout\constraints.yaml` must exist and match the board (run
   `layout-constraints` if not). Check for `~*.lck` in the project folder: KiCad must be closed before anything is
   applied to the project later.
2. **Locks.** Locked footprints never move and anchor the placement. List the locked parts of the board and the
   proposed ones (running `place.py` with no `--lock` on a board with no locked part prints the proposals and exits 3;
   they come from `locks.propose_locks`: connectors, holes, fiducials, test points, the constraints' `fixed` parts,
   modules with an antenna keepout). **Show the list to the user and wait for a yes** (or their changes) before
   locking anything. `--lock` locks the agreed parts on the scratch copy only; locking them in the project itself is
   a separate step the user approves (`locks.apply_locks` backs the board up first).
3. **Run** `place.py`. It takes a few seconds to a minute. Order: scratch copy, locks, strip routed copper, place
   each block around its anchor (blocks with a locked anchor first, around the real anchor pose), arrange the
   unpinned blocks, save, placement gate, renders, report.
4. **STOP and show the user the checkpoint.** Present `<work>\placement.md` (gate table, loop areas against their
   limits, keep-near and keep-apart results with any "keep-near unmet" lines, total connection length, moved and
   locked counts, the source board's sha256) and both renders
   `top.png` / `bottom.png` (courtyards by block colour, block ids, switching loops outlined red). **Wait for the
   user to accept, ask for changes, or name extra locks. Do not start routing before that.** For changes: edit the
   constraints or locks, rerun (a different `--seed` gives another arrangement).
5. **Accepted:** hand `<work>\proj\<name>.kicad_pcb` to `pcb-route` (it carries `<work>\source.json` forward), or,
   if the user wants the placement in the project: KiCad closed, then `safewrite.apply_candidate` with the sha256
   from `<work>\source.json` (taken before the scratch copy, so a project edited since then is refused); the same
   apply rules as `kicad-route-cleanup`.

## Options and exit codes

| Option | Meaning |
|---|---|
| `--constraints` | `constraints.yaml` of the board (required) |
| `--work DIR` | output folder: `proj/<name>.kicad_pcb`, `placement.md`, `top.png`, `bottom.png`, `source.json` (project board path + sha256) (required) |
| `--seed N` | annealing seed (default 1); the same seed gives the same result |
| `--lock "J1,J2"` | lock these refs on the scratch copy before placing |

Exit **0** placed and the placement gate passed. **1** the placement gate failed (loop area, keep-near/apart,
courtyard overlap, courtyard outside the outline); all outputs are still written, read `placement.md`. A keep-near
the placer could not meet does not stop the run: the part goes to the best spot found, `placement.md` lists
"keep-near unmet: <ref> → <to_ref>.<pad> <d> mm > <max> mm" and the gate's proximity check fails. A switching node
whose pad-centre spanning tree stays over `max_sw_len_mm` is listed the same way ("switching node over limit: <loop>
(<net>) <d> mm > <max> mm") and the gate's loops check fails. **2** error, or the
constraints name a part, net or pad the board does not have (stale: regenerate them). **3** no footprint is locked and
`--lock` was not given; the message lists the proposed locks. **4** a block does not fit inside the outline (names the
block), or a part has no room inside its block (names the block and part); free space, enlarge the board or loosen
the rule.

## How it decides

- **Inside a block** (`intra.py`): anchor first, then the parts of each switching loop in loop order (minimising the
  pad-centre polygon area, a figure-eight counted as the sum of its lobes, the same measure as the gate, plus 100 mm2
  per mm a loop part misses its own keep-near rule and 0.01 x the loop perimeter as a tie-break; a loop part on the
  switching node, such as the diode, also pays 1 mm2 per mm of the node's pad-centre tree and 100 mm2 per mm over
  `max_sw_len_mm`), then the rest of each switching node (the inductor: its sw_net pad as close as possible to the
  placed sw_net pads, connection length as tie-break; a bootstrap cap, BOOT to SW, is no part of the node's length
  here or in the gate, so it is placed later like any other part), then
  keep-near parts (decoupling, feedback; a rule with a `to_pads` set, e.g. all VIN pads, is optimised to the nearest
  of them and "keep-near unmet" names that pad), then the rest by shortest connection length. Each part is searched on a
  0.25 mm grid within 8 mm of where it belongs; only if nothing fits there is the search widened to 12 mm, then
  16 mm (`placement.md` lists such parts under "Placed beyond the 8 mm search"; exit 4 when even 16 mm has no room).
  Rotations 0/90/180/270, courtyards never overlap, 1.0 mm block margin. Members of a pinned block stay inside the outline
  deflated by the copper-to-edge clearance.
- **Sides.** Courtyards collide only with courtyards on the same side; a part with a plated through-hole pad occupies
  both sides. A block occupies the sides of its members, so a bottom-side block can sit under a top-side part.
- **Keepouts.** Rule areas that forbid footprints, pads or tracks on F.Cu / B.Cu are obstacles on that side: the
  board's own and those inside the footprints that stay put (a locked radio module's RF keepout reaches beyond its
  courtyard; a pad placed there can never be routed).
- **Between blocks** (`inter.py`): simulated annealing (20 000 steps, 0.5 mm grid, seeded). Hard limits: inside the
  outline deflated by the copper-to-edge clearance, no overlap with obstacles or other blocks, and every keep-apart
  between parts of different blocks met (a part's courtyard rectangle, or a square round each pad of a `net:` side,
  at least `min_mm` from the other side, measured on the in-block poses; a part that stays put counts with its real
  position). Cost: shared nets between blocks times centre distance (power-rail nets x2, GND once per pair), 50 x
  the block-rectangle keep-apart shortfall, 2 per signal-flow inversion along X. If no legal start exists it fails
  (exit 4) with the block's name, and with the keep-apart pair when that rule is what rules the spots out, instead
  of overlapping or breaking the rule. A keep-apart inside one block stays the in-block placer's and the gate's.
- **Locked parts.** A locked anchor pins its block (its free members are placed around the real pose). A locked
  non-anchor member stays where it is and acts as an obstacle and as a keep-near target.
- **Keep-near across blocks.** Rules whose target is in another, unlocked block are not given to the in-block placer;
  `placement.md` lists them as "cross-block, checked by gate". Fix them by editing the rule or locking the target.
- **Block side.** `Block.side` `B` flips the block's parts to the bottom (locked parts are never flipped); otherwise
  parts keep their side.
- Parts that are in no block and not locked stay where they were and are obstacles for every block; `placement.md` counts them. A part listed in two blocks is an
  error (exit 2).

## Gotchas

- The renders use block colours from the constraints order; grey parts are in no block. The bottom view is mirrored.
- Loop areas here are pad-centre polygons, the routed copper loop is larger; leave headroom when the limit is tight.
- The placement gate does not run DRC (nothing is routed). DRC comes with `pcb-route` and the routed gate.

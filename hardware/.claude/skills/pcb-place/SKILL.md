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
   limits, keep-near and keep-apart results, total connection length, moved and locked counts) and both renders
   `top.png` / `bottom.png` (courtyards by block colour, block ids, switching loops outlined red). **Wait for the
   user to accept, ask for changes, or name extra locks. Do not start routing before that.** For changes: edit the
   constraints or locks, rerun (a different `--seed` gives another arrangement).
5. **Accepted:** hand `<work>\proj\<name>.kicad_pcb` to `pcb-route` (or, if the user wants the placement in the
   project: backup, hash check, KiCad closed, then copy; the same apply rules as `kicad-route-cleanup`).

## Options and exit codes

| Option | Meaning |
|---|---|
| `--constraints` | `constraints.yaml` of the board (required) |
| `--work DIR` | output folder: `proj/<name>.kicad_pcb`, `placement.md`, `top.png`, `bottom.png` (required) |
| `--seed N` | annealing seed (default 1); the same seed gives the same result |
| `--lock "J1,J2"` | lock these refs on the scratch copy before placing |

Exit **0** placed and the placement gate passed. **1** the placement gate failed (loop area, keep-near/apart,
courtyard overlap); all outputs are still written, read `placement.md`. **2** error, or the constraints name a part or
net the board does not have (stale: regenerate them). **3** no footprint is locked and `--lock` was not given; the
message lists the proposed locks. **4** a block does not fit inside the outline (names the block), or a block cannot be
placed in itself (names the block and part); free space, enlarge the board or loosen the rule.

## How it decides

- **Inside a block** (`intra.py`): anchor first, then the parts of each switching loop in loop order (minimising the
  pad-centre polygon area), then keep-near parts (decoupling, feedback), then the rest by shortest connection length.
  Grid 0.25 mm, rotations 0/90/180/270, courtyards never overlap, 1.0 mm block margin.
- **Between blocks** (`inter.py`): simulated annealing (20 000 steps, 0.5 mm grid, seeded). Hard limits: inside the
  outline deflated by the copper-to-edge clearance, no overlap with obstacles or other blocks. Cost: shared nets
  between blocks times centre distance (power-rail nets x2, GND once per pair), 50 x keep-apart shortfall, 2 per
  signal-flow inversion along X. If no legal start exists it fails with the block's name instead of overlapping.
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

# laemp layout notes

Per-board files for the layout skills (`layout-constraints`, `pcb-place`, `pcb-route`, `layout-gate`).
The board itself (`../laemp.kicad_pcb`) was **not changed** by the 2026-12-14..16 run: no candidate was applied.
It was changed on 2026-12-17 for the removable Pico (below).

## Files

| File | Written by | What it holds |
|---|---|---|
| `board_rules.yaml` | user decisions | currents, layer rules, pours, sides, locked parts (decision dates in its header) |
| `datasheet_rules.yaml` | agent | layout rules from the datasheets; empty, with the reason for each part |
| `waivers.yaml` | user decisions | DRC items accepted on today's board (Pico footprint items, silkscreen counts) |
| `constraints.yaml` | `layout-constraints` (generated) | blocks, loops, keep-near/keep-apart, pours, fixed parts; rebuild after changing the files above |

Rebuild and check:

```
"C:\Program Files\KiCad\10.0\bin\python.exe" -I hardware\.claude\skills\layout-constraints\scripts\build_constraints.py ...
"C:\Program Files\KiCad\10.0\bin\python.exe" -I hardware\.claude\skills\layout-gate\scripts\gate.py ...
```

(see each skill's SKILL.md for the exact arguments)

## Decisions

- **Locked parts (27):** A1, J1–J3, H1–H4, the eight ring LEDs (D5–D8, D10–D12, D14), FID1–6, TP2–TP6.
  TP1 stays free so J2's protection parts fit below J2.
- **Sides:** J2's parts F1, D18, D19 go to the bottom with the rest. The LEDs are on top; the Pico, connectors and
  U1–U6 are on the bottom.
- **Currents:** +24V 1.5 A, +15V 2.2 A, +5V 1.0 A, +3V3 0.3 A, LED strings 0.36 A.
- **Planes:** no tracks on In1 (the solid GND plane), no Power-class nets on In2. GND must be one piece only on In1.
- **Width:** one width per run. A branch to a fine-pitch pin keeps its own width from the pin to its junction;
  width changes only at junctions and vias. No necks.
- **Datasheets:** LMR51450 (p.26), TPS54202 (p.20), TPS61165 (p.21) and Pico W (p.10) gave no numeric rule beyond
  what the generic loop and decoupling rules already cover.

## Removable Pico (2026-12-17, applied to the board)

The Pico W (A1) plugs into two 1x20 2.54 mm **SMD** female socket strips on the bottom (Harwin M20-786 style;
footprint `laemp:RaspberryPi_Pico_W_Socket_SMD`, made from KiCad's `RaspberryPi_Pico_Common_THT`). The Pico needs
male headers, or use a Pico WH.

- **Why SMD:** through-hole sockets would put holes under ring LEDs D7 and D8 and cut about 20 top-side traces. SMD
  strips leave the top side untouched.
- **Pads:** 1.9 × 1.0 mm, alternating 1.65 mm either side of the pin line, pin 1 and pin 40 outward (pattern "oo",
  the only one of three tried that rerouted with nothing open).
- **Socket height:** the Pico sits about 8.5 mm below the board. The 3D model shows the 8.5 mm socket.
- **Antenna keepout:** the footprint's keepout allows the socket's own pads, since the module is lifted off the board.
- **Routing:** 13 signal nets that ran to the old castellations were rerouted (Freerouting with all other copper
  fixed), at their class widths.
- **DRC:** 0 unconnected, 0 parity, only silkscreen (42 / 41). The A1 `items_not_allowed` and
  `lib_footprint_mismatch` items of the castellated footprint are gone, and their waivers were removed.
- **Debug pads:** the Pico's three debug pads aren't on the new footprint; they were never connected.

## Run 2026-12-14..16 (scratch only)

Placement (seed 3, accepted by the user): every gate passes. Switching nodes U1 3.5 mm, U5 4.0 mm and the boosts
4.8 mm, all under 5 mm. Every converter is at least 13 mm from the Pico and the antenna keepout is clear.
Total connection length is 2795 mm.

Routing: five fix rounds. Open connections went 49 → 8, with parity 0 and all switching loops passing (about
2.7 mm switch nodes). It still failed, so nothing was applied:

| Check | Today's board | Best candidate (route5) |
|---|---|---|
| unconnected | 0 | 8 (+15V, +24V, U1 BOOT/RT, Q1-D, D12-White+) |
| width | 75 | 22 (8 branch-current findings, 14 LED runs narrowed, U1 PG) |
| mixed width | 6 | 5 |
| loops | fail (U1 7.5 mm) | pass |
| pours | 21 | 3 |
| DRC beyond waivers | 86 | 18 (8 unconnected, 3 one-spoke +15V thermals, 7 silkscreen) |

The silkscreen counts on the candidate were 47 silk-over-copper and 43 silk-overlap. `waivers.yaml` keeps
today's board's counts (42 / 41), because the board wasn't changed.

What's left (see also pcb-route SKILL.md, "Known limits"):

- **Around U1:** the 8 open connections cluster around U1. Finish them by hand, or give U1's block more room in a
  re-place.
- **Branch currents:** the current isn't split over a part's pins yet, so U1's three +24V pins are each assumed to
  carry 1.5 A.
- **LED runs:** the narrowed LED runs need a reroute at 0.5 mm.

# laemp board notes

Layout rules, user decisions and the pcb-place / pcb-route run for this board are in
`hardware/laemp_pcb/laemp/layout/` (start with [notes.md](../../../../laemp_pcb/laemp/layout/notes.md)).
Since 2026-12-16 the board's width rule is one width per run, with no necks (`--neck 0`).

Project: `hardware/laemp_pcb/laemp/laemp.kicad_pcb` (KiCad 10, 100 × 100 mm). Routed 2026-12-14
(commit `4ef61db`) as 2 layers by hand-routing power, then Freerouting for the signals; converted to
4 layers the same day.

## Layer stack (4 layers, 1.6 mm)

| Layer | Use | Rule |
|---|---|---|
| F.Cu (35 µm) | LEDs, LED ring traces, GND / +15V pours | |
| In1.Cu (15 µm) | Solid GND plane ("GND In1 plane") | **No tracks.** Only vias pass through. It is the return path and heat spreader for the LEDs; one track splits it |
| In2.Cu (15 µm) | Signal and LED traces, rest filled with GND ("GND In2 fill") | No Power-class nets: thin inner copper. Keep the fill in one piece |
| B.Cu (35 µm) | Pico, drivers, boost cells, +5V / +15V / GND pours | |

The Pico antenna keepout is copied onto In1/In2 as a board-level rule area ("Pico antenna keepout (inner)").
Dielectrics: 0.21 mm prepreg / 1.065 mm core / 0.21 mm prepreg (JLC-style 4-layer).

After the conversion, Freerouting rerouted the 17 problem nets with In2 available. It couldn't fit the two
D7 LED nets (`Net-(D7-Green-)`, `Net-(D7-Blue-)`), so they keep their 2-layer routes. Result: via hops
11 → 6, detours 4 (33 mm) → 1 (4.7 mm), track length 2558 → 2497 mm, DRC warnings 86 → 84.

## Fixed parts (pass with `--pass-args "--keep D5,D6,D7,D8,D10,D11,D12,D14"`)

- The 8 XPLDCL LEDs on the 60 mm ring (D5, D6, D7, D8, D10, D11, D12, D14), on top.
- A1 (Pico W): plugs into two 1x20 SMD socket strips on the bottom (removable), with an antenna keepout. It is
  excluded anyway (more than 8 pads).
- J1, J2, J3 (connectors), H1–H4 (mounting holes), FID1–6 (fiducials), TP1–6 (test points). These are in
  the default keep list.
- U1–U6 and the boost cells' parts may be nudged, but the boost ICs carry vias in their exposed pads, so the
  nudge pass skips them automatically.

## Net classes (in `laemp.kicad_pro`)

| Class | Track | Nets |
|---|---|---|
| Power | 0.8 mm | +24V, +15V, `Net-(Q1-D)`, input chain, boost SW/anode nets |
| LED | 0.5 mm | `/power/LED_*`, LED die nets `Net-(D*-Red/Green/Blue/White±)` |
| Supply | 0.4 mm | +5V, +3V3, `Net-(A1-VSYS)` |
| Default | 0.2 mm | everything else |

Currents: +15V ≈ 2.2 A (carried by pours, not tracks), +24V ≈ 1.5 A, LED strings 0.32–0.36 A.
The +24V trunk along the top edge is deliberately 0.7 mm (space-limited); it's fine for 1.5 A.

## Known DRC state to treat as baseline (waived)

- Since 2026-12-17 the Pico sits on SMD socket strips (footprint `laemp:RaspberryPi_Pico_W_Socket_SMD`), and the
  two A1 `items_not_allowed` items and the `lib_footprint_mismatch` of the castellated footprint are gone.
- Silkscreen warnings (42 silk-over-copper, 41 silk-overlap on the 4-layer board): not in this skill's scope.
- Any track on In1.Cu is a defect even though DRC doesn't flag it: check with
  `route_audit.py` / a layer count before accepting a candidate.

## What the clean-up targets on this board

Trial run of the skill (2026-12-14, scratch copy, not applied): all 9 passes accepted; DRC 2 errors /
95 warnings → 2 / 86, 0 unconnected, 0 parity. Mixed-width traces 23 → 7, under-class track 485 → 177 mm,
off-45° segments 45 → 31, track length −37 mm, 18 small parts nudged by 0.25–1 mm (mostly boost-cell caps
and diodes moving closer to their ICs). Remaining blocked traces sit in the dense area under the Pico
(D7/D10 LED nets) and the 0.7 mm +24V trunk.

The first audit (2026-12-14) showed 23 mixed-width chains, about 485 mm under class width (mostly 0.15 mm
Freerouting necks on LED and Default nets), 45 off-45° segments, 31 tiny segments, 10 single-layer vias and
4 detours (≈ 33 mm extra).

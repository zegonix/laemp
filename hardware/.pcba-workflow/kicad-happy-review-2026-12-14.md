# laemp design review (kicad-happy)

**Project:** laemp (KiCad 10, 2 hierarchical sheets: root + `power`, 2-layer PCB, placed, not routed)
**Date:** 2026-12-14
**Source state:** `main` @ `cfe901e`. The review ran on a scratch copy; zones were refilled there before analysis. Repo files are unchanged.
**Analyzers run** (kicad-happy v3.0.2):
- `analyze_schematic.py`
- `analyze_pcb.py --full --schematic`
- `cross_analysis.py`
- `analyze_emc.py`
- `analyze_thermal.py`

Native KiCad DRC (with schematic parity) and ERC were also run.

## Overview

The board is a 100 × 100 mm RGBW LED light.
- **Input:** 24 V at J2, through F1, D18, D19 and C24.
- **Supplies:** a TPS54202 buck (U5) makes +5V for the Pico W (A1). An LMR51450 buck (U1) makes +15V for four TPS61165 constant-current boost drivers (U2/U3/U4/U6). The drivers feed four strings of 8 dies each in 8 XPLDCL RGBW LEDs on a ring.
- **User interface:** an e-paper header (J1, SPI), an encoder header (J3, with RC filters), and an NTC on ADC0.
- **Placement:** only the LEDs are on top; everything else is on the bottom.

## Critical findings

| Severity | Issue | Basis | Section |
|---|---|---|---|
| CRITICAL (pre-fab) | No MPN on any of the 40 BOM lines (SS-001), so ratings and pinouts can't be checked against real parts. Same as M-09 | Analyzer-derived, raw-file consistent | [Sourcing](#sourcing-and-verification-basis) |
| WARNING | U1 and the TPS61165 drivers will dissipate watts, but no analyzer modelled it. The thermal analyzer assumed 30 mA on +15V; the real load is ≈ 2.2 A | Inference-only | [Thermal](#thermal) |
| WARNING | TVS D19 sits 32.5 mm from J2, with no ground via within 3 mm (ES-001/ES-002) | Analyzer-derived, positions raw-file consistent | [EMC](#emc-and-cross-domain) |
| WARNING | 12 vias sit inside SMD pads with exposed mask (VP-001): A1:8 and A1:33, L2–L5 pad 1, C22 pad 1. Solder wicks into them | Analyzer-derived | [PCB](#pcb-layout) |
| WARNING | `laemp.kicad_pro` lists a stale second top-level "power" sheet (`bf500757…`), and `power.kicad_sch` carries a matching third instance. KiCad's netlist is correct (83 parts), but tools that honour the list read the power sheet twice | Raw-file verified | [Analyzer verification](#analyzer-verification) |
| WARNING | No fiducials on either side (FD-001) and no test points (TE-001). Needed for PCBA and for bring-up | Analyzer-derived | [Manufacturing](#manufacturing--dfm--testability) |

There are no pinout or connectivity blockers in the netlist. The F-01–F-05 and M-01–M-04 fixes are present.

## Component summary

There are 83 components:
- 8 LEDs.
- 6 regulators and drivers: U1, U5, U2, U3, U4, U6.
- The Pico W module (A1).
- 3 connectors: J1, J2, J3.
- 2 MOSFETs: Q1, Q2.
- 4 mounting holes.
- Passives, all 0603 or larger.

## Power tree

```
J2 24 V ─ F1 ─ D18 ─ +24V ─┬─ U5 TPS54202 ─ +5V ─ D20 ─ A1 VSYS ─ (Pico) +3V3 ─ J1 display, encoder pull-ups, NTC
  (D19 TVS, C24 bulk)      └─ U1 LMR51450 ─ +15V ─┬─ Q1 (RED_EN) ─ U2 red   (8 × red)
                                                   ├─ U3 green (8 × green)
                                                   ├─ U6 blue  (8 × blue)
                                                   └─ U4 white (8 × white)
```

Regulator outputs estimated by the analyzer (`vref_source: heuristic`, i.e. the reference voltage was guessed, not taken from a datasheet):
- U1 → 15.04 V on +15V.
- U5 → 4.98 V on +5V.

Both match their rail names. The earlier circuit review checked U5's feedback against the TPS54202 datasheet; U1's is inference-only.

## Analyzer verification

- **Component count:** the analyzer reports 83, and KiCad's netlist has 83. Raw-file verified.
- **Duplicated findings:** findings are duplicated for the 53 parts on the power sheet, because the analyzer followed the stale top-level entry. Examples: PP-001 and LR-001 appear twice for the same part. Counts below are de-duplicated.
- **Schematic/PCB sync:** DRC with parity reports 0 issues. XV-001..003 found nothing. XV-004 (MPN match) was skipped for all 83 parts because no MPNs are set.
- **Regulators and drivers:** detected correctly: U1 and U5 as bucks; U2/U3/U4/U6 as constant-current LED drivers.
- **Encoder filters:** R13/C26, R15/C27 and R17/C28 come out at f_c = 1.59 kHz (10 kΩ, 10 nF). This matches the Bourns filter.
- **NTC filter:** R11/C25 is 159 Hz.

## Thermal

`analyze_thermal.py` reported 0 findings, but **that result is not valid.** It estimated U1's dissipation from a default 30 mA load (0.08 W) with a default θJA, and it doesn't model LEDs at all.

Inference-only estimate:
- **Load:** each driver draws roughly 7–9 W from +15V, so the +15V load is ≈ 30 W (≈ 2.2 A).
- **U1:** at about 90 % efficiency it loses about 3 W, shared between the IC and L6.
- **Drivers:** each TPS61165 loses roughly 0.5–1 W.
- **LEDs:** ≈ 30 W.

Size U1's copper and thermal vias for this, and check the result on the first board (F-06). The LED thermal vias added in `cfe901e` pass TV-001 (for example, D10 has 6 vias against a minimum of 5).

## EMC and cross-domain

EMC risk score: 76/100. The 3 errors and 7 warnings, triaged:

- **ES-001/ES-002 (D19), keep:**
  - Problem: D19 is 32.5 mm from J2, with no nearby ground via.
  - Fix: move D19 to J2, directly after F1 (it is bidirectional, so it can sit before D18), and give it a GND via at its pad.
- **IO-001 (J2), keep as a suggestion:** there is no filter on the 24 V input. With two bucks and four boosts on board, add a footprint for a ferrite or CM choke plus a capacitor at J2, so conducted emissions can be tuned later.
- **GP-001 (`Net-(Q1-D)`), minor:** the 4 mm B.Cu stub from Q1 to its via runs over the gap between the `+15V_red` and `+15V_cells` pours.
- **SW-001 / EE-002:** U1 harmonics fall in the 30–216 MHz range. This is inherent to the buck; keep its hot loop tight when routing.
- **PS-002 (+15V in 8 islands) and TW-001 (0.5 mm trace for 2 A):** these are artifacts of the unrouted board. The real requirement stands: the U1 → cells path must carry about 2.2 A (IPC-2152 suggests ≥ 1.1 mm on outer layers, or a pour).

## PCB layout

- **Via-in-pad (VP-001):** remove the vias from A1:8 and A1:33 (Pico castellated GND pads). Move the inductor and C22 pad vias to just outside the pads, or have them plugged or tented.
- **Edge clearance (PM-002):**
  - A1's courtyard extends 0.3 mm past the edge. This is intentional: the Pico's USB end sits at the board edge. It is also one of the 2 inherent DRC `items_not_allowed` errors.
  - C22 is 0.85 mm from the edge. Acceptable, but tight for depaneling.
- **Native DRC:** 2 errors (both inherent to A1), 45 silk-over-copper and 43 silk-overlap warnings, and 132 unconnected items (nothing routed).

## Manufacturing / DFM / testability

- **Fiducials:** none. Add ≥ 3 on B.Cu (72 SMD parts) and, if the top LEDs are machine-placed, ≥ 3 on F.Cu.
- **Test points:** none on any of the 92 nets. Add them at least on +24V, +15V, +5V, +3V3, GND, RED_EN and the CTRL lines (M-12).
- **Passive orientation:** 24 passives on B.Cu deviate from 0° (OR-001, info).

## Sourcing and verification basis

- **MPNs:** none on any of the 40 BOM lines. That is a pre-fab blocker (SS-001, M-09).
- **Datasheets (DS-001):** there is no `datasheets/` folder and no distributor API keys are set. Every pin-level, rating and regulator statement in this report is therefore a **consistency check, not datasheet-verified**. The only exceptions are the TPS54202, Bourns PEC11R and Waveshare items, which were checked against their datasheets in `circuit-review.md`.
- **Q1/Q2 pinout:** the symbols use SOT-23 G=1, S=2, D=3. This matches the common pinout for AO3401A and 2N7002, but it hasn't been checked against those datasheets.

## False positives / reviewer overrides

| Rule | Analyzer said | Override |
|---|---|---|
| RT-001 (81) | Unrouted nets | Expected: the board isn't routed yet |
| LR-001 (8 LEDs) | No current-limiting resistor | The strings are driven by constant-current TPS61165s with sense resistors R3–R6 |
| VM-001 (3) | CTRL_GREEN/BLUE/WHITE are 15 V/3.3 V crossings | CTRL is an *input* on the TPS61165, driven by the Pico at 3.3 V. Nothing drives 15 V onto the net. The analyzer assigned the driver's VIN domain to the CTRL pin (inference-only; CTRL threshold ≈ 1.2 V from recall) |
| PP-001 (U2 VIN) | No DC path to a rail | VIN is fed through the Q1 high-side switch (F-05), which the analyzer's 2-hop walk doesn't cross |
| PU-001 | A1 3V3_EN and U5 EN have no pull-up | Pico 3V3_EN has an on-module pull-up (recall). TPS54202 EN floats enabled (datasheet p.9, in `circuit-review.md`) |
| RS-001 | +24V has no declared source | It comes from J2 through D18. Add a PWR_FLAG to silence ERC (F-16) |
| NT-001 (13) | Unused Pico GPIOs | Add no-connect flags (M-13) |
| DO-DET | A1 has no +3V3 decoupling | +3V3 is the Pico's on-module regulator output, which has its own capacitors |
| CP-002 / EP-AUD / IO-002 | J1 has no opposite copper, no ESD, few grounds | J1 is an internal header for the display cable. ESD on it is optional |

## Not performed / review limits

- **SPICE:** not performed. ngspice, LTspice and Xyce aren't installed.
- **Datasheet sync and extraction:** not performed. There is no `datasheets/` folder and no DigiKey/Mouser/element14 keys. The deep-review pass (per-IC datasheet comparison, `deep_review.json`) was therefore not done.
- **Lifecycle audit:** not performed (LC-007), because no MPNs are set.
- **Gerber analysis:** not performed. No fabrication outputs exist yet.
- **Previous review delta:** this is the first kicad-happy run. Earlier manual findings are in `circuit-review.md`.
- **Thermal:** the analyzer ran but its result is invalid; see [Thermal](#thermal).

## Follow-up (2026-12-14, after routing)

The board has been routed. Details are in `circuit-review.md` → "Corrections applied (2026-12-14)".

| Finding | Status |
|---|---|
| ES-001/ES-002 (D19 far from J2) | **Fixed.** D19 now sits right after F1, about 6 mm from J2 pin 1. Its GND pad is 3.6 mm from the J2 GND pad, through the GND pour |
| VP-001 (vias in SMD pads) | **Fixed** for A1:8/33, L2–L5 and C22. The new boost-EP thermal vias are intentionally in the pad: tent or plug them |
| Stale top-level power sheet | **Fixed** |
| FD-001 / TE-001 | **Fixed.** 3 fiducials per side; test points TP1–TP6 on the rails and GND |
| PS-002 / TW-001 (+15V copper for 2.2 A) | **Fixed.** +15V runs as an F.Cu pour corridor from U1 to the cells |
| RT-001 (unrouted) | **Fixed.** DRC reports 0 unconnected items and 0 parity issues; the only errors are the 2 inherent A1 errors |
| SS-001 (no MPNs) | Open: still blocks fab |

## Verdict

**Not ready for fab.** *(Update 2026-12-14: items 1–5 below are done and the board is routed. Items 6, the silkscreen clean-up and a re-run of this review on the routed board remain.)* The board is unrouted and has no MPNs. Electrically, the netlist is consistent: no pin or net errors were found. Before routing, do the following:
1. Move D19 next to J2 and give it a GND via.
2. Take the vias out of the SMD pads.
3. Delete the stale top-level "power" sheet entry.
4. Plan copper for about 2.2 A on +15V and about 3 W at U1.
5. Add fiducials, test points and the input-filter footprint.
6. Then run the sourcing step (MPNs and datasheets), which turns this from a consistency check into a verified review.

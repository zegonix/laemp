# Circuit review

- Project: laemp (RGBW lamp, Raspberry Pi Pico W/2W)
- Revision: `main`, uncommitted working tree, 2026-12-10
- Status: `BLOCKED`. F-01 to F-04 are fixed; F-05 to F-09 are still open. The board was routed on 2026-12-14 (see "Corrections applied (2026-12-14)"). The missing-parts audit of 2026-12-10 adds M-01 to M-13 (see below).
- Electrical source of truth: `hardware/laemp_pcb/laemp/laemp.kicad_sch` (root) and `power.kicad_sch` (sub-sheet). No generator.
  - `laemp.kicad_sch` sha256 `F55610EE…12BD3`
  - `power.kicad_sch` sha256 `A7C06090…A821`
  - Protected `laemp.kicad_pcb` sha256 `AAD39E10…9C6C` (not changed by this review)
- Reviewed evidence:
  - KiCad 10 netlist export and ERC: 61 errors, 10 warnings.
  - README.
  - TI TPS61165 datasheet SLVS790E (2019).
  - TI LMR514x0 datasheet SLUSEP7 (2022).
  - Cree LED XP-L Color datasheet CLD-DS340 rev 2B.
  - Not available: the TPS54202 and Pico W datasheets (the related points are marked *unknown/recall*), firmware, an enclosure, a product brief and a sourcing lock.
- Mode: review-only. Nothing was edited.

## Operating principle

24 V enters on J2. It feeds two buck converters:

- **U1 (LMR51450):** produces +15 V at up to about 2.5 A. This rail feeds the LED drivers.
- **U5 (TPS54202):** produces +5 V, which feeds the Pico's VSYS.

Four TPS61165 boost LED drivers (U2 red, U3 green, U4 white, U6 blue) each raise +15 V to drive one colour string. Each string is the same colour die in all 8 XP-L Color LEDs, wired in series:

D6 → D14 → D12 → D11 → D10 → D7 → D8 → D5 → R_sense → ground.

The current is set by the 200 mV FB reference:

- red: 0.2 V / 0.56 Ω = 357 mA
- green, blue and white: 0.2 V / 0.62 Ω = 323 mA

The brightness of each colour is meant to be set by a PWM or EasyScale signal from the Pico on the driver's CTRL pin. In the current schematic, none of these control connections exist.

## Functional blocks and component roles

| Block | Parts | Role |
|---|---|---|
| Input | J2 (2-pin), C1 2.2 µF, C13 100 nF, C15 4.7 µF | 24 V entry and decoupling. No fuse, reverse-polarity protection or TVS |
| 15 V buck | U1 LMR51450, L6 10 µH, C17 BOOT, R7/R8 FB, R9 RT, R10 PG pull-up, C14/C16 22 µF, C22 220 µF | Supply for the LED drivers |
| 5 V buck | U5 TPS54202, L1 10 µH, C2 BOOT, R1/R2 FB divider, C3 47 pF feed-forward, C4 47 µF | Pico VSYS |
| LED drivers ×4 | U2/U3/U4/U6, L2–L5 22 µH, D1/D9/D13/D17 Schottky, C6/C8/C10/C12 10 µF out, C5/C7/C9/C11 4.7 µF in, C18–C21 220 nF COMP, R3–R6 sense | Constant-current boost converters |
| LEDs | D5–D8, D10–D12, D14 (XPLDCL, RGBW) | 8 packages × 4 dies |
| Controller | A1 Pico W | Planned brain. Only VSYS, GND and AGND are connected |
| Display | J1 2×4 | All 8 pins unconnected (README names a Waveshare 2.66" e-paper) |

## Power tree and budget

The figures are calculated from datasheet typicals. None has been measured.

| Rail | Source | Load at full white (all channels) | Notes |
|---|---|---|---|
| +24 V | J2 | ≈ 1.5 A | No input protection |
| +15 V | U1, rated 5 A | ≈ 2.3 A | Boost input. Each string is about 8–9 W of output power at 85 % efficiency |
| LED strings | TPS61165 | Vout ≈ 20 V (red) / 27 V (G/B/W) | Below the 37 V minimum OVP ✓ |
| +5 V | U5 (TPS54202, 2 A) | Pico < 0.2 A | |

**LED power:** about 0.85 W (R) + 1.1 W (G) + 1.0 W (B) + 1.0 W (W) per package, so roughly **30 W for 8 packages**. The package R_th from junction to solder point is 1.4 °C/W, and the maximum junction temperature is 150 °C (Cree, p.3).

**TPS61165 output current:** I_out,max = (Vin/Vout)·(I_LIM,min − ΔI/2)·η. With Vin 15 V, Vout 27.4 V, L 22 µH, f_s 1.0–1.2 MHz and I_LIM,min 0.96 A, this gives 0.37–0.39 A. That is about 15 % above the 323 mA set point. It is adequate but not generous (TI p.5, p.10).

## Voltage domains and interfaces

| Signal/pin | Domain | Limit | Status |
|---|---|---|---|
| TPS61165 VIN | +15 V | 3–18 V recommended, 20 V abs | ✓ |
| TPS61165 CTRL | Pico 3.3 V GPIO | V_IH 1.2 V, V_IL 0.4 V, abs 20 V, internal 400–1600 kΩ pull-down | Unconnected |
| LMR51450 EN | tied to +24 V | EN ≤ VIN allowed | ✓ |
| LMR51450 PG | pulled up to +15 V via 100 k | PG ≤ 20 V | ✓, but the output is unused |
| LMR51450 RT | 30.9 kΩ | RT = 31.6 k gives 425 kHz | ≈ 435 kHz ✓ |
| LMR51450 FB | 100 k / 5.62 k, V_REF 0.8 V | | V_out = 15.03 V ✓ |
| TPS54202 VIN | +24 V | 28 V max (*recall*, verify) | Only about 4 V of headroom and no TVS |
| Pico VSYS | +5 V | 1.8–5.5 V (*recall*) | ✓, but see F-09 for back-feed |

## Operating states, reset, and ownership

- **Firmware not running or Pico absent:** CTRL is pulled low internally, so the drivers stay in shutdown. This is the intended safe default, but F-05 breaks it for the red string.
- **Start-up:** U1 starts as soon as 24 V is present, because EN is tied to VIN. The TPS61165 soft-start lasts 32 steps × 213 µs.
- **CTRL timing:** when firmware enables a driver, it must keep CTRL high. Any low period longer than 160 µs during the 1 ms window after enable can select EasyScale mode. PWM dimming must run at 5–100 kHz (TI p.12–14).
- **USB only, no 24 V:** see F-09.
- **Open LED:** the 38 V OVP latches the driver off until CTRL is toggled.

## Timing and signal integrity

- The CTRL PWM is a low-speed logic signal.
- The switching nodes are the noise sources: 1.2 MHz on the four boost converters, about 435 kHz on U1, and about 500 kHz on U5 (*recall*).

## Protection, thermal, and mechanics

- No fuse, reverse-polarity protection or TVS on the 24 V input.
- No temperature sensor, although the README asks for one.
- The LED thermal pad is electrically neutral (Cree, p.1), so it can go to any copper.

## Layout handoff constraints

- **[SPEC]** Keep the boost hot loop small: SW pin → Schottky → C_out → GND pin. The inductor goes right at SW. (TI layout section)
- **[SPEC]** C_IN (4.7 µF) goes right at each TPS61165 VIN/GND pair. The COMP capacitor and R_sense sit beside their own driver. Route the FB sense path Kelvin-style from the top of R_sense.
- **[SPEC]** LMR51450: input capacitor right at VIN/PGND, BOOT capacitor right at BOOT/SW, FB divider at the FB pin and away from SW.
- **[TARGET]** +15 V and the boost-input paths should carry 1 A per channel and 3 A in total. Use a 2-layer board with a continuous ground plane on B.Cu, outside the Pico W antenna keepout.
- **[TBD-MEASURE]** LED heat path. At about 30 W, an FR4 board needs a metal-core PCB or a defined heatsink. Measure the solder-point temperature at full white.
- **[SPEC]** Pico W antenna: keep it copper-free on both layers, following the RP2040/Pico W layout guidance.

## Findings

| ID | Severity | Evidence | Consequence | Action | Gate | Status |
|---|---|---|---|---|---|---|
| F-01 | critical | U5 pin 1 (GND) is on net `unconnected-(U5-GND-Pad1)` (netlist, ERC) | The 5 V buck has no ground, so the Pico is unpowered | Connect U5 GND to the power ground | circuit, layout | fixed (see Corrections applied) |
| F-02 | critical | U5 FB connects only to C3. The R1/R2 midpoint is the isolated net `Net-(R1-Pad2)` | The FB divider is missing, so the output runs away toward VIN (24 V) and kills the Pico | Connect the R1/R2 midpoint to U5 FB, with C3 across R1 | circuit | fixed (see Corrections applied) |
| F-03 | critical | GND (J2.2, Pico GND, C1, C4, C6, C8, C12, R2) and AGND (U1, U2–U6, sense resistors, other caps) are separate nets, joined only through Pico pin 33 | All of the ~2–3 A driver and U1 return current, and the boost outputs, would flow through the Pico's AGND pin. Without the Pico there is no return path at all | Merge into one power ground. Keep the Pico's AGND for the ADC only | circuit, layout | fixed (see Corrections applied) |
| F-04 | critical | The CTRL pin (5) of U2, U3, U4 and U6 is unconnected. All Pico GPIOs are unconnected | The LEDs can never be turned on | Wire four Pico GPIOs to CTRL (PWM-capable pins), optionally with series resistors | circuit | fixed (see Corrections applied) |
| F-05 | major | TI p.9: there is a DC path from input through the inductor and Schottky when the driver is off, so the minimum V_f of the string must exceed V_IN,max. The red string is 8 × red; Cree gives red V_f of 2.7 V typical at 700 mA, about 2.0 V at µA–mA (*estimate*), so about 16 V | The red LEDs may glow or carry uncontrolled current from the 15 V rail with the driver off. There is little margin over 15 V | Lower +15 V to about 12 V (still below the minimum V_f of the G/B/W strings), use 9 red dies, or add a load switch. Measure the red string V_f at 1 mA | circuit | fixed 2026-12-10 (red input switch, see Corrections applied) |
| F-06 | major | About 30 W of LED dissipation on a 2-layer FR4 board. No thermal sensor (README asks for one) | LED overheating or board damage at full brightness | Decide on a metal-core PCB or heatsink. Add an NTC or temperature sensor on a Pico ADC pin. Have firmware derate | layout, product | design risk |
| F-07 | major | No fuse, reverse-polarity or TVS protection on J2 +24 V. TPS54202 VIN max is 28 V (*recall*) | A reversed or hot-plugged supply can destroy U1, U5 and everything downstream | Add a fuse or PTC, a reverse-polarity P-FET or diode, and a SMBJ24A-class TVS | circuit | design risk |
| F-08 | major | 23 parts have no footprint, including U1, J1, J2, L1, L6, D1, D9, D13, D17, C1–C4, C6, C8, C10, C12, C14–C16, C22, R1 and R2 | The power section can't be placed or reviewed | Assign footprints and part numbers (→ qualify-pcba-sourcing) | sourcing, layout | footprints fixed 2026-12-10; part numbers still open (see M-09) |
| F-09 | major | Pico VSYS is fed straight from +5 V. The Pico has an internal VBUS→VSYS Schottky (*recall*, Pico datasheet §4.5) | With USB plugged in and no 24 V, USB back-feeds the TPS54202 output and possibly +24V | Add a Schottky diode or ideal-diode in series from +5 V to VSYS | circuit | design risk |
| F-10 | minor | Voltage rating missing on C14 and C16 (22 µF), C15 (4.7 µF), C1 (2.2 µF) and C4 (47 µF) | Wrong parts may be bought | ≥ 25 V for +15 V, ≥ 50 V for +24 V | sourcing | open |
| F-11 | minor | The L6 ripple is about 1.3 A pk-pk (≈ 54 % of 2.4 A) at about 435 kHz | Higher output ripple and core loss | Consider 15–22 µH. The present value still works | circuit | design risk |
| F-12 | minor | C1 (2.2 µF) is the only bulk input capacitor for U5. The TPS54202 typically uses about 10 µF (*recall*) | Input ripple | Increase C1 | circuit | design risk |
| F-13 | minor | Different sense values: red 357 mA, other colours 323 mA | Probably an intentional colour balance | Confirm it is intended | circuit | user review |
| F-14 | info | LMR51450 PG is pulled up to +15 V but not used | None | Route PG to a GPIO through a divider, or remove it | circuit | open |
| F-15 | info | J1 (2×4) is unconnected. The README mentions an e-paper display, encoder, buttons and an FT230XS. None of these are in the schematic | The design is incomplete | Plan these blocks | product | open |
| F-16 | info | ERC also reports: 9 `lib_symbol_issues` (library `laemp` missing from the sym-lib-table), 1 dangling 0.11 mm wire, and Pico RUN/3V3_EN/ADC_VREF/VBUS unconnected (fine for now: they need no-connect flags or a use) | ERC noise | Add `laemp.kicad_sym` to the project sym-lib-table. Delete the stub wire | schematic | open |
| F-17 | info | Each driver sits at about 15 % current margin at minimum I_LIM (calculation above) | Fine at nominal. A higher LED V_f or a lower V_IN eats the margin | Keep +15 V or more if F-05 is solved by lowering V_IN: recompute the margin | circuit | information |

## Corrections applied (2026-12-10, authorized by the user: "fix F-01 to F-04")

| ID | Change | Where |
|---|---|---|
| F-01 | GND power symbol placed on U5 pin 1 | `laemp.kicad_sch`, at (147.32, 62.23) |
| F-02 | Wire from the C3/FB node (190.5, 66.04) to the R1/R2 midpoint (201.93, 66.04), with junctions at both ends | `laemp.kicad_sch` |
| F-03 | All 17 power symbols named `AGND` renamed to `GND`: 16 in `power.kicad_sch`, plus the Pico pin-33 symbol in the root | both sheets |
| F-04 | Global labels `CTRL_RED`, `CTRL_GREEN`, `CTRL_BLUE` and `CTRL_WHITE` | Pico GP16, GP17, GP18, GP19 (pins 21, 22, 24, 25); CTRL of U2, U3, U6, U4 |

The GPIO choice follows RP2040 PWM slices: GP16/GP17 are slice 0 A/B and GP18/GP19 are slice 1 A/B, so each colour gets its own PWM channel.

**Connectivity delta.** Before/after KiCad XML netlist exports were compared:

- No components added or removed.
- Exactly 42 pins changed net:
  - 31 pins moved from AGND to GND.
  - U5.1 moved to GND.
  - R1.2 and R2.1 moved to `Net-(U5-FB)`.
  - 8 pins joined the four `CTRL_*` nets.
- No other nets merged.

**ERC.** Errors went from 56 to 43. The resolved items are U5 GND, the CTRL pins and the four GPIOs. One new item is expected:

- `pin_to_pin`: A1 GND and AGND are both "power output" pins that are now tied. This is intended, because the Pico's AGND is its ADC ground return.

**Rendered check.** Both sheets were exported to PDF. The U5, Pico and U2/U3/U4/U6 areas were inspected at 170 and 400 dpi. No label covers a wire, pin or text.

**PCB.** `laemp.kicad_pcb` is unchanged (`AAD39E10…`). It still carries the old AGND and unconnected nets until **Update PCB from Schematic** is run.

**Hashes after the change:**
- `laemp.kicad_sch` `5CBC751D…31E46`
- `power.kicad_sch` `FC89EAE9…8DEE6`

## Missing-parts audit (2026-12-10, review-only)

Scope: parts the circuit needs but does not have, part data the BOM needs, and schematic-to-board completeness.

**Evidence:**
- KiCad XML netlist exported from the current schematic, with all 61 symbols checked field by field.
- `laemp.kicad_pcb` reference designators compared with the schematic.
- TI TPS54202 datasheet (SLUSCU7, fetched 2026-12-10):
  - p.4: VIN absolute maximum 30 V.
  - p.5: VIN recommended 4.5–28 V.
  - p.9: "EN pin has an internal pullup-current source which allows the user to float the EN pin to enable the device".
  - p.14: "A ceramic capacitor over 10 µF is recommended for the decoupling capacitor"; an extra 0.1 µF is optional.
- Not readable: the Pico W datasheet, which is over the 10 MB fetch limit. M-03 is still marked *recall*.

**Completeness:**
- Schematic to board: all 61 symbols are on the board. H1–H4 are on the board only, marked board-only, which is intended.
- Footprints: every symbol has one.
- No single-node nets apart from the explicit `unconnected-*` pins.
- U5 EN floating: allowed by the datasheet (p.9), so no part is missing there.

| ID | Severity | Missing | Evidence | Consequence | Action | Status |
|---|---|---|---|---|---|---|
| M-01 | major | Proper input capacitor for U5 | Only C1 is fitted: 2.2 µF in 0603, X5R, 35 V (C1608X5R1V225K). TI asks for more than 10 µF ceramic (p.14). At 24 V DC bias, a 35 V 0603 X5R keeps roughly 25–40 % of its rating (*estimate*) | Input ripple and switching spikes at a supply only 2 V below the 30 V absolute maximum | Add a ≥ 10 µF, 50 V X7R capacitor (1210) at U5 VIN, and optionally 100 nF, 50 V. Replaces F-12 | open |
| M-02 | major | Input protection and bulk capacitance on +24 V | J2 feeds ceramics only: C1, C13, C15. There is no fuse, reverse-polarity protection, TVS or electrolytic. U5's absolute maximum is 30 V (p.4), and U1's is 38 V | Hot-plugging a 24 V supply into ceramics alone can ring well past 30 V. A reversed supply destroys U1 and U5 | Add a fuse or PTC, a reverse-polarity P-FET or Schottky, a TVS clamping below 30 V (for example SMBJ24A, clamp ≈ 38.9 V at I_PP, so check U5, or pick a lower-clamp part) and a 47–100 µF, 50 V electrolytic at J2. Same issue as F-07 | open |
| M-03 | major | OR-ing diode between +5 V and Pico VSYS | VSYS connects straight to +5 V. The Pico has an internal VBUS→VSYS diode (*recall*, Pico W datasheet "Powering the board") | With USB plugged in and no 24 V, USB back-feeds the U5 output | Add a Schottky (for example SS14 or PMEG3020) or an ideal-diode from +5 V to VSYS. Same issue as F-09 | open, *recall* |
| M-04 | major | Temperature sensor | README: "temperature sensor for safety". There is no NTC or sensor IC, and ADC0–2 (GP26–28) are unused | No over-temperature derating with about 30 W of LEDs (F-06) | Add an NTC (10 k, B3435) with a 10 k divider from the Pico 3V3 pin (36) to ADC0 (GP26), placed near the LEDs, or an I²C sensor | open |
| M-05 | major (product) | Blocks planned in the README | README lists a USB-C panel connector (X-49166), FT230XS-R, a rotary encoder (PEC11R-4220F-S0024), buttons and a Waveshare 2.66" e-paper. None is in the schematic. J1 (2×4) has all pins unconnected. The Pico 3V3 pin is unused, but the display would need it | The board can't drive the display or take user input | Wire J1 to SPI (VCC 3V3, GND, DIN, CLK, CS, DC, RST, BUSY). Add encoder and button inputs with pull-ups or RC debounce. Decide whether the FT230XS and the panel USB-C are still wanted (the Pico already has USB) | open |
| M-09 | major (BOM) | Orderable part numbers and some values | There is no MPN field on any symbol. Value is `~` on U1 and on all 8 LEDs. D1, D9, D13 and D17 have the value `SOD123F`, which is a package, not a part | The BOM can't be ordered. Required ratings aren't captured | Add MPN fields. Schottkys: V_R ≥ 40 V (OVP up to 39 V), I_F ≥ 1 A, rated for 1.44 A peak (I_LIM max). L2–L5 (22 µH): I_sat ≥ 1.5 A. L6 (10 µH): I_sat ≥ 3.5 A (2.4 A + ½ ripple). U1: LMR51450. LEDs: XPLDCL-00-0000-0000HC6AAAE5 (from README). Hand off to `$qualify-pcba-sourcing` | open |
| M-10 | minor | Correct sense-resistor part | The Datasheet field of R3–R6 (0.56/0.62 Ω, 1206) says CRCW0402100KFKED, which is a 0402 100 kΩ resistor | The wrong part could be bought, and the LED current would then be about 0 | Replace with a 1206 low-ohm 1 % part rated ≥ 0.25 W (dissipation is 71 mW red, 65 mW others) | open |
| M-11 | minor | Voltage ratings | No rating on C13 and C15 (+24 V, need ≥ 50 V), C14 and C16 (+15 V, need ≥ 25 V), C17, C18–C21 or C3 | Wrong parts may be bought. Updates F-10 | Add ratings in the value or MPN | open |
| M-12 | info | Optional parts | Pico RUN (pin 30) has no reset button. There is no series resistor on CTRL_* and no test points | Convenience and debugging only. The CTRL default is safe (TPS61165 internal pull-down) | Optional: reset button to GND on RUN; 33–100 Ω series on CTRL; test points on +24V, +15V, +5V, GND | optional |
| M-13 | info | No-connect flags | 25 unused Pico pins and U5 EN have no no-connect flags | ERC noise (F-16) | Add flags once the pin plan is fixed | open |

## Corrections applied (2026-12-10, authorized by the user: "Yes, add M-01–M-04")

| ID | Parts added (root sheet `laemp.kicad_sch`) | Board placement (all bottom side) |
|---|---|---|
| M-01 | C23 10 µF 50 V X7R 1210, from +24V to GND, in parallel with C1 at U5 VIN | Next to U5 and C1 |
| M-02 | J2.1 → F1 (fuse, 3 A slow, 1812) → D18 (SS54 Schottky, SMC, anode toward fuse) → +24V. D19 (SMBJ24CA TVS, SMB) and C24 (47 µF 50 V electrolytic, 6.3×7.7) from +24V to GND. Removed: the +24V symbol #PWR04 and its wire on J2.1 | Column under L6: F1, D18, D19, C24 |
| M-03 | D20 (PMEG3020EH Schottky, SOD-123F) from +5V (anode) to Pico VSYS (cathode). Removed: the direct +5V → VSYS wire | Between C4 and the Pico's VSYS pin. C4 moved 1.5 mm down. The +5V zone finger to VSYS was removed |
| M-04 | R11 10 k 1 % from +3V3 (Pico pin 36) to `TEMP_SENSE`; RT1 10 k NTC B3435 from `TEMP_SENSE` to GND; C25 100 nF filter; `TEMP_SENSE` to GP26/ADC0 (pin 31) | RT1 directly under LED D7, with R11 and C25 at the Pico's ADC side |

**Design choices:**
- **TVS:** KiCad's `D_TVS` symbol is bidirectional, so the SMBJ24CA is used; it clamps the same as an SMBJ24A on this DC rail.
- **Reverse-polarity protection:** a Schottky in series, not a P-FET. At 1.5 A it drops about 0.5 V and dissipates about 0.75 W. A P-FET with a gate zener can replace it later if the loss matters.
- **Part numbers:** the values are working choices; final MPNs remain under M-09.

**Connectivity delta** (before/after netlists compared):
- 9 components added.
- 22 pins changed net:
  - J2.1 moved from +24V to `Net-(J2-Pin_1)`.
  - A1.39 moved from +5V to `Net-(A1-VSYS)`.
  - A1.31 and A1.36 went from unconnected to `TEMP_SENSE` and +3V3.
  - The rest are the new parts' pins.
- No other nets merged.

**ERC:** 53 → 52 items.
- Gone: A1 pins 31 and 36 unconnected.
- Expected `power_pin_not_driven`:
  - +24V (#PWR06): it now sits behind D18, as #PWR04 did before.
  - A1 VSYS: it now sits behind D20.
  - A PWR_FLAG on each net would silence both.

**Rendered check:** the PDF crops of the input area and the Pico area were inspected at 220 dpi. No text overlaps after the field fixes.

**PCB** (updated from the schematic and placed):
- DRC with schematic parity: 0 parity issues, and no errors except the 2 inherent to the Pico footprint (`items_not_allowed`).
- A1 pad 38 (GND) was set to a solid zone connection, because the neighbouring pads leave room for only one thermal spoke.
- H1–H4 kept their GND net.

**Hashes after the change:**
- `laemp.kicad_sch` `058A97E0…`
- `laemp.kicad_pcb` `A7D22B07…`

**Backups:** `laemp.before-M.kicad_sch` and `laemp.before-M.kicad_pcb` in the session scratchpad.

**Status:** M-01 to M-04 are fixed. F-07, F-09 and F-12 are covered by them, with F-06 covered only in part (a sensor now exists; firmware derating is still open). M-03's need is still *recall* until the Pico datasheet is checked.

## Corrections applied (2026-12-10, authorized by the user: "add a connector for the PEC11R-4220F-S0024 Rotary Encoder and for the Display")

**Evidence:**
- **Waveshare Pico-ePaper-2.66 wiki, "Hardware Connection":** VCC→VSYS, GND, DIN→GP11, CLK→GP10, CS→GP9, DC→GP8, RST→GP12, BUSY→GP13. The page lists no PWR pin.
- **Bourns PEC11R datasheet:**
  - "Filter Circuit": 10 kΩ pull-up, 10 kΩ series, 0.01 µF, on terminals A and B; terminal C is common. The datasheet draws the pull-up to 5 V.
  - Ordering key: 4 = PC pin horizontal / rear facing; 2 = 24 detents; 20 = 20 mm shaft; F = metal flatted; S = push switch; 0024 = 24 pulses.

| Item | Change |
|---|---|
| Display J1 | The 2×4 placeholder was replaced by a 1×8 2.54 mm header in the Waveshare cable order: 1 +3V3, 2 GND, 3 DIN, 4 CLK, 5 CS, 6 DC, 7 RST, 8 BUSY. Signals go to GP11, GP10, GP9, GP8, GP12, GP13 (pins 15, 14, 12, 11, 16, 17), so the Waveshare Pico examples run unchanged |
| Encoder J3 | New 1×5 2.54 mm header: 1 A, 2 C (GND), 3 B, 4 SW, 5 SW return (GND) |
| Encoder filters | Bourns filter on A, B and SW: R12/R14/R16 10 k pull-up to +3V3; R13/R15/R17 10 k series; C26–C28 10 nF to GND. Outputs `ENC_A`/`ENC_B`/`ENC_SW` go to GP2/GP3/GP4 (pins 4, 5, 6) |
| Schematic layout | The Pico block (A1, D20, the NTC divider and their labels: 33 items) was shifted 25.4 mm right, so the labels on the Pico's left-hand pins stay on the sheet. No connection changed |

**Decisions:**
- **Pull-up voltage:** 3.3 V instead of the datasheet's 5 V, because RP2040 GPIOs are not 5 V tolerant.
- **Display supply:** +3V3 from the Pico. Waveshare wires VCC to VSYS on its Pico HAT, but its operating voltage is 3.3 V. Move J1.1 to VSYS only if the module needs it.

**Connectivity delta:**
- 10 components added (J3, R12–R17, C26–C28), and J1's symbol changed.
- 40 pins changed net, all intended.
- No existing net changed, so the shift preserved every connection.

**ERC:** 52 → 35 items. Removed: 9 Pico GPIOs and 8 J1 pins unconnected. Nothing new.

**Rendered check:** the connector, Pico and filter areas were inspected at 170 dpi. The text on the sideways GND symbols was hidden to avoid crowding.

**PCB** (all bottom side):
- J1 sits at the left edge below H1, with J3 below it.
- The filter network sits beside J3, clear of LED D10.
- DRC with parity: 0 issues, and no errors except the 2 inherent to the Pico.
- H1–H4 are still on GND.

**Hashes after the change:**
- `laemp.kicad_sch` `804EEA93…`
- `laemp.kicad_pcb` `5AC8B855…`

**Status:** M-05 is fixed in part (display and encoder done). Still open: the buttons, the FT230XS and the USB-C panel connector.

## Corrections applied (2026-12-10, authorized by the user: "Fix F-05")

**Options checked:**

| Option | Result |
|---|---|
| Lower +15 V to about 12 V | **Rejected.** With the F-17 formula at V_IN 12 V, V_out 27.4 V (white), L 22 µH, f_s 1.2 MHz, ΔI ≈ 0.26 A, I_LIM,min 0.96 A and η 0.85, I_out,max = 0.438 × (0.96 − 0.13) × 0.85 ≈ 0.31 A. That is below the 323 mA set point, so the G/B/W drivers would fall out of regulation |
| 9 red dies | **Not possible.** Each XPLDCL package has one red die, and the ring has 8 packages |
| Series FET in the red string, gated by CTRL_RED | **Rejected.** The TPS61165 turns the CTRL PWM duty into an FB reference (*recall*), so the string current is continuous. Chopping the string opens the loop, and the output runs up to OVP |
| **High-side input switch on the red cell** | **Chosen.** It removes the DC path V_IN → L2 → D1 → string at the source. If the switch and CTRL disagree, the result is safe either way: input off with CTRL on means the driver sits in UVLO; input on with CTRL off is the old leakage case |

**Change** (`power.kicad_sch`, red cell; `laemp.kicad_sch`):

| Part | Value | Function |
|---|---|---|
| Q1 | AO3401A, P-MOSFET, −30 V, SOT-23 | Switch from +15V to the red cell input (C5, L2, U2 VIN). The new net is `Net-(Q1-D)` |
| R18 | 10k 0603 | Q1 gate–source pull-up: off by default |
| R19 | 10k 0603 | Q1 gate drive. Its divider with R18 limits V_GS to −7.5 V (AO3401A V_GS max ±12 V, *recall*) |
| Q2 | 2N7002, SOT-23 | Level shifter from a 3.3 V GPIO to the 15 V gate |
| R20 | 100k 0603 | `RED_EN` pull-down: red cell off during boot and reset |
| `RED_EN` | Pico GP20 (pin 26) | New global label |

Red cell input current at full output is about 0.56 A, so Q1 dissipates about 20 mW at roughly 60 mΩ (*estimate*). The "RED" channel title was moved clear of Q1.

**Firmware rule:** drive `RED_EN` high before starting PWM on `CTRL_RED`, and low whenever red is off. Getting this order wrong cannot damage anything.

**Connectivity delta:**
- 5 parts added.
- 16 pins changed. C5.1, L2.1 and U2.6 moved from +15V to `Net-(Q1-D)`; A1.26 went to `RED_EN`.
- No unintended merges.

**ERC:** stays at 35 items. Fixed: A1 pin 26 unconnected. New: `power_pin_not_driven` on U2 VIN, which is expected because it is fed through Q1 (same as F-16; a PWR_FLAG would clear it).

**PCB:**
- The F.Cu pour `+15V_cells` now starts at y 76.
- New F.Cu pour `+15V_red` (`Net-(Q1-D)`, x 141–149, y 61–74.5, plus the C5 finger) carries the existing L2 and C5 vias.
- Q1 sits on the bottom at (144, 77.6). One via on the drain into `+15V_red`, and one on the source into `+15V_cells`. Q2 and R18–R20 sit beside it, between L2 and L4.
- DRC with parity: 0 issues, and no errors except the 2 inherent to the Pico. Unconnected went from 126 to 132 (new nets, not routed).

**Hashes after the change:**
- `laemp.kicad_sch` `E6A48B1D…`
- `power.kicad_sch` `B52B3C17…`
- `laemp.kicad_pcb` `6C506E11…`

**Still to verify:** measure the red string V_f at 1 mA on hardware (as before). With the switch in place, that measurement no longer gates the design.

## Corrections applied (2026-12-14, authorized by the user: "route the PCB and fix the issue")

Fixes from the kicad-happy review of 2026-12-14, followed by routing the board.

**Schematic** (`laemp.kicad_sch`, `power.kicad_sch`, `laemp.kicad_pro`):

| Change | Detail |
|---|---|
| D19 moved | The TVS now sits on the F1–D18 node (`Net-(D18-A)`), directly after the fuse, instead of on +24V. It is bidirectional (SMBJ24CA), so sitting before the reverse-polarity diode is fine, and it clamps the connector side |
| Test points TP1–TP6 | `TestPoint_Pad_D2.0mm`, excluded from the BOM, on +24V, +15V, +5V, +3V3, GND and GND (M-12) |
| Stale sheet removed | The duplicate top-level "power" sheet `bf500757…` was removed from `laemp.kicad_pro`, along with its 88 instance blocks in `power.kicad_sch` |
| Net classes | **Power:** 0.8 mm track, 0.2 mm clearance, 0.8/0.4 vias. Covers +24V, +15V, `Net-(Q1-D)`, the input-chain nets and the four boost SW/anode nets. **LED:** 0.5 mm, for the `LED_*` and LED die nets. **Supply:** 0.4 mm, for +5V, +3V3 and VSYS |

- **Connectivity delta:** 6 parts added (TP1–TP6). 7 pins changed: D19.1 moved from +24V to `Net-(D18-A)`, and the six TP pins were added. No other merges.
- **ERC:** 35 before, 35 after.

**PCB** (`laemp.kicad_pcb`):

| Area | What was done |
|---|---|
| Placement | D18 moved to the top at (140, 59.5). F1 is on top at (140, 51.4), with D19 beside it at (147.75, 55.3). C24 moved to (133.5, 58.6) on the bottom. TP1–TP6 sit on the bottom. Six fiducials were added: FID1–3 on top, FID4–6 on the bottom |
| Hand-routed power | J2 → F1 → D18 on F.Cu (1.5–2 mm). U1 VIN, SW and input capacitors. The +24V trunk to U5 runs along the top edge. U5 SW, BOOT and VIN. +15V uses an F.Cu corridor pour from U1 down to the boost cells, plus the existing cell pour. The red-cell feed `Net-(Q1-D)` now runs as 1.0 mm B.Cu track; its F.Cu pour was removed |
| Boost cells (×4) | Each has an EP tie to pin 3, 2 thermal vias in the EP, a short COMP track, FB routed over the top layer to Rsense, and a shared GND via for Ccomp and Rsense. The EP vias are in the pad: have them tented or plugged |
| Pico GND pads | The 5 in-pad vias in each of A1:8 and A1:33 were removed. Vias now sit beside pads 8, 13, 23 and 33. A1 and J3 GND pads use solid zone connection |
| GND | Vias at 25 small GND pads. 49 edge-stitching vias. 3 vias tie the F.Cu GND area under the Pico to the B.Cu plane |
| Signals | Routed with Freerouting 2.6 (DSN/SES), with the power copper locked and the corridor and cell pours kept clear. Afterwards, power and LED segments the router had thinned to 0.15 mm were widened to the class width wherever clearance allowed |

**Verification (repo files, after the change):**
- DRC with schematic parity:
  - 0 unconnected items and 0 parity issues.
  - Errors: only the 2 inherent A1 paste-pad `items_not_allowed` errors (the module's own antenna keepout).
  - Warnings: 48 silk-over-copper, 46 silk-overlap and 1 `lib_footprint_mismatch`. All silkscreen warnings are still open.
- Copper: 325 vias. Power tracks are 0.3–2.0 mm wide, except 1.2 mm of necks at pads. LED strings: 879 mm at 0.5 mm and 142 mm at 0.15 mm in tight bundles. At 0.36 A, the 0.15 mm sections rise about 3 °C (IPC-2221, 1 oz outer layer) and drop under 0.1 V; acceptable, but widen them if they are re-routed.
- Renders: 2D per-layer views and 3D top/bottom renders checked. No routing crosses the Pico antenna keepout.

**Hashes after the change:**
- `laemp.kicad_sch` `29FE5FB4…`
- `power.kicad_sch` `0CED086F…`
- `laemp.kicad_pro` `5988B054…`
- `laemp.kicad_pcb` `9DC8214C…`

**Still open:**
- MPNs (M-09).
- The silkscreen clean-up.
- A thermal check of U1 and the drivers on the first board (F-06).
- Ask the fab to tent or plug the boost-EP and LED-pad thermal vias.

## Approved design decisions and waivers

None.

## Verification and unresolved evidence

- Items marked *recall* (TPS54202 VIN max and input capacitor, Pico VSYS/VBUS circuit) are from memory and must be checked against the TI and Raspberry Pi datasheets.
- The red-string V_f at low current is an estimate (F-05). Measure it on a real string.
- No firmware, enclosure, product brief or sourcing lock exists yet. Gate status stays `BLOCKED` until F-05 to F-09 have decisions. F-01 to F-04 are fixed, as recorded above.
- Hand off:
  - `$qualify-pcba-sourcing` for F-08 and F-10
  - `$pcb-layout-review` for the layout constraints above (see `layout-review.json`)
  - `$schematic-humanizer` is optional, for readability

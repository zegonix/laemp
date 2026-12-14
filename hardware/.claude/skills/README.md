# PCBA design skills

Project-scoped Claude Code skills for the laemp hardware. Claude Code loads them when it runs in `hardware/` or a folder below it.

Source: https://github.com/Keitark/pcba-design-skills (MIT license, see `LICENSE` in each skill folder). All skills are included except the JLCPCB order skill.

| Skill | Use |
|---|---|
| `plan-electronic-product` | Turn an idea into a brief and architecture |
| `design-and-review-circuit` | Circuit audit and corrections |
| `schematic-humanizer` | Schematic readability |
| `qualify-pcba-sourcing` | Part numbers, stock, footprints |
| `pcb-layout-review` | Placement and routing review |
| `release-pcba-fabrication` | Fabrication release package |
| `manage-pcba-program` | Coordinates the stages above |

## kicad-happy

Source: https://github.com/aklofas/kicad-happy, v3.0.2 (commit `6b9767e`), MIT license (see `LICENSE` in each skill folder). All 11 skills are included; `datasheets` is a shared dependency of the others.

| Skill | Use |
|---|---|
| `kicad` | Schematic and PCB analysis, net tracing, DRC/ERC, DFM and power-tree checks |
| `emc` | EMC pre-compliance risk report (FCC, CISPR) |
| `spice` | Simulates filters, dividers and op-amp stages (needs ngspice or LTspice) |
| `datasheets` | Pulls structured specs out of datasheet PDFs |
| `bom` | BOM management and sourcing workflow |
| `digikey`, `mouser`, `element14`, `lcsc` | Part search, stock, prices, datasheet downloads |
| `jlcpcb`, `pcbway` | Fab ordering guides |

Requirements:
- Python 3.10 or newer.
- API keys for DigiKey, Mouser and element14, set as environment variables (for example `DIGIKEY_CLIENT_ID`, `MOUSER_SEARCH_API_KEY`). LCSC needs no key.

The root `.gitignore` excludes folders named `datasheets`, with an exception for `hardware/.claude/skills/datasheets/`.

## Records

The PCBA design skills write their records to `.pcba-workflow/`, relative to the folder Claude Code runs in. For this project that folder is `hardware/.pcba-workflow/`, so run Claude Code from `hardware/`.

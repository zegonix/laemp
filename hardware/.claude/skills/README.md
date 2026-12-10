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

The skills write their records to `.pcba-workflow/`, relative to the folder Claude Code runs in. For this project that folder is `hardware/.pcba-workflow/`, so run Claude Code from `hardware/`.

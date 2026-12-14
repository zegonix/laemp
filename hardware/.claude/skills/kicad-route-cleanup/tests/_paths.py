"""Put the skill's scripts and the shared pcbkit on sys.path. Import this first in every test module."""
import sys
from pathlib import Path

sys.dont_write_bytecode = True
_SKILLS = Path(__file__).resolve().parents[2]
for _p in (_SKILLS / "kicad-route-cleanup" / "scripts", _SKILLS / "_pcbkit"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

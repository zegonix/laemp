"""Tool locations. Each is overridable through an environment variable."""
import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True


class ToolMissing(Exception):
    def __init__(self, name, tried):
        self.name, self.tried = name, list(tried)
        super().__init__("%s not found; tried: %s" % (name, ", ".join(self.tried) or "(nothing)"))


def _resolve(name, env, defaults):
    tried = []
    # an override that is set but missing is an error: silently running another install would hide the typo
    cands = [os.environ[env]] if os.environ.get(env) else list(defaults)
    for c in cands:
        tried.append(str(c))
        if Path(c).is_file():
            return Path(c)
    raise ToolMissing(name, tried)


def kicad_python():
    return _resolve("KiCad Python", "PCBKIT_KICAD_PY", [r"C:\Program Files\KiCad\10.0\bin\python.exe"])


def kicad_cli():
    return _resolve("kicad-cli", "PCBKIT_KICAD_CLI", [r"C:\Program Files\KiCad\10.0\bin\kicad-cli.exe"])


def freerouting_exe():
    home = os.environ.get("USERPROFILE") or str(Path.home())
    return _resolve("Freerouting", "PCBKIT_FREEROUTING",
                    [os.path.join(home, "tools", "freerouting", "freerouting-cli.exe")])
"""Check result records shared by the skills' gates."""
import sys
from dataclasses import dataclass, field, asdict
from typing import Optional, Union

sys.dont_write_bytecode = True

Num = Union[float, int, None]


@dataclass
class Offender:
    what: str
    x: Optional[float] = None
    y: Optional[float] = None
    detail: str = ""

    def to_dict(self):
        return asdict(self)


@dataclass
class CheckResult:
    name: str
    passed: bool
    value: Num = None
    limit: Num = None
    offenders: list = field(default_factory=list)
    notes: list = field(default_factory=list)

    def to_dict(self):
        return {"name": self.name, "passed": self.passed, "value": self.value, "limit": self.limit,
                "offenders": [o.to_dict() for o in self.offenders], "notes": list(self.notes)}
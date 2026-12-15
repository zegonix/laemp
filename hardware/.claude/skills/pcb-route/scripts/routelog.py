"""Result of one routing stage: nets routed and nets (or legs) that failed, with a reason."""
import sys
from dataclasses import dataclass, field
from typing import List, Tuple

sys.dont_write_bytecode = True


@dataclass
class RouteLog:
    routed: List[str] = field(default_factory=list)
    failed: List[Tuple[str, str]] = field(default_factory=list)
    skipped: List[Tuple[str, str]] = field(default_factory=list)     # candidates deliberately not routed, with reason
    notes: List[str] = field(default_factory=list)                   # routed, but with something the user should know

    def ok(self, net):
        if net not in self.routed:
            self.routed.append(net)

    def fail(self, net, reason):
        self.failed.append((net, reason))

    def merge(self, other):
        for n in other.routed:
            self.ok(n)
        self.failed.extend(other.failed)
        self.skipped.extend(other.skipped)
        self.notes.extend(other.notes)
        return self

    def to_dict(self):
        return {"routed": list(self.routed), "failed": [[n, r] for n, r in self.failed],
                "skipped": [[n, r] for n, r in self.skipped], "notes": list(self.notes)}

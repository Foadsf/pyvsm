"""Directed branch-current measurements with an explicit component target."""
from dataclasses import dataclass


@dataclass(frozen=True)
class CurrentProbe:
    probe_id: str
    label: str
    component_ref: str
    direction: int = 1

    def __post_init__(self):
        if type(self.direction) is not int or self.direction not in (-1, 1):
            raise ValueError("current probe direction must be +1 or -1")

    def to_dict(self):
        return dict(probe_id=self.probe_id, label=self.label,
                    component_ref=self.component_ref, direction=self.direction)

    @classmethod
    def from_dict(cls, data):
        return cls(data["probe_id"], data["label"], data["component_ref"], data.get("direction", 1))

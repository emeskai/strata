from dataclasses import dataclass, asdict


@dataclass
class Finding:
    """Machine-readable error or lint finding (AGT-3): stable code, JSON-pointer path, message, suggested fix."""
    code: str
    severity: str  # error | warning
    path: str
    message: str
    fix: str
    source: str = ""

    def to_dict(self):
        return asdict(self)


def has_errors(findings):
    return any(f.severity == "error" for f in findings)

import json
from pathlib import Path

import jsonschema
import yaml

from .findings import Finding

SCHEMA = json.loads((Path(__file__).parent / "schema.json").read_text())


def apply_set(raw, expr):
    """--set a.b.c=value; value parsed as YAML."""
    key, _, val = expr.partition("=")
    parts = key.split(".")
    cur = raw
    for p in parts[:-1]:
        cur = cur.setdefault(p, {})
    cur[parts[-1]] = yaml.safe_load(val)


def _fix_for(e):
    v = e.validator
    if v == "additionalProperties":
        return "Remove or rename the unknown key; run 'fabric schema' to see allowed keys."
    if v == "required":
        return "Add the missing key shown in the message."
    if v in ("enum", "const"):
        return f"Use one of the allowed values: {e.validator_value}."
    if v == "pattern":
        return f"Value must match the pattern {e.validator_value}."
    if v == "type":
        return f"Use a value of type {e.validator_value}."
    return "See 'fabric schema' for the field's description."


def load_spec(path, sets=()):
    path = Path(path)
    try:
        raw = yaml.safe_load(path.read_text())
    except yaml.YAMLError as e:
        return None, [Finding("FC000", "error", "", f"YAML parse error: {e}", "Fix the YAML syntax at the reported line.", str(path))]
    for s in sets:
        apply_set(raw, s)
    out = []
    v = jsonschema.Draft202012Validator(SCHEMA)
    for e in sorted(v.iter_errors(raw), key=lambda e: [str(p) for p in e.absolute_path]):
        ptr = "/" + "/".join(str(p) for p in e.absolute_path)
        out.append(Finding("FC001", "error", ptr, e.message, _fix_for(e), str(path)))
    return raw, out

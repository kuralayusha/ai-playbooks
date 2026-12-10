"""A small JSON Schema checker (draft 2020-12 subset), standard library only. See DESIGN.md §26.7.

It exists so `load_manifest` and `aipb panel check` can validate `requires` and `panel` against the schemas in
core/schema/ (mirrors of panel/schema/) without installing a package. It supports exactly the keywords those schemas
use; any other keyword is ignored, so a schema that needs more must extend this file and its tests.

    errors = jsoncheck.validate(instance, schema)      # list of (path, message); empty means valid

Supported: $ref (local "#/$defs/..." only), type, enum, const, properties, additionalProperties, required,
propertyNames, maxProperties, items, minItems, maxItems, uniqueItems, minLength, maxLength, minimum, maximum,
pattern, allOf, anyOf, oneOf, if/then, unevaluatedProperties, and boolean schemas. `default`, `description`,
`title`, `$id` and `$schema` are annotations and ignored.
"""
from __future__ import annotations

import json
import os
import re

SCHEMA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))), "schema")
MAX_DEPTH = 40


def load(name: str) -> dict:
    """A schema shipped with core, e.g. load("panel-1")."""
    with open(os.path.join(SCHEMA_DIR, name + ".json"), encoding="utf-8") as f:
        return json.load(f)


def _kind(v) -> str:
    if isinstance(v, bool):
        return "boolean"
    if v is None:
        return "null"
    if isinstance(v, int):
        return "integer"
    if isinstance(v, float):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    return "object" if isinstance(v, dict) else type(v).__name__


def _is_type(v, want: str) -> bool:
    k = _kind(v)
    return k == want or (want == "number" and k == "integer") or (want == "integer" and k == "number" and v == int(v))


def _same(a, b) -> bool:
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def _short(v) -> str:
    text = json.dumps(v, ensure_ascii=False)
    return text if len(text) <= 60 else text[:57] + "..."


def _resolve(ref: str, root: dict) -> dict:
    if not ref.startswith("#/"):
        raise ValueError(f"unsupported $ref {ref!r}")
    node = root
    for part in ref[2:].split("/"):
        node = node[part.replace("~1", "/").replace("~0", "~")]
    return node


def _join(path: str, part) -> str:
    return f"{path}[{part}]" if isinstance(part, int) else (f"{path}.{part}" if path else str(part))


def _score(errors: list) -> int:
    """How far an alternative is from matching: a wrong `type` discriminator counts heavily, so the report points at
    the alternative the author most likely meant."""
    return sum(100 if p.endswith(".type") or p == "type" else 1 for p, _ in errors)


def _walk(schema, inst, path: str, root: dict, depth: int) -> tuple:
    """Returns (errors, evaluated): `evaluated` is the set of object keys that some keyword looked at."""
    if schema is True or schema == {}:
        return [], set()
    if schema is False:
        return [(path, "is not allowed here")], set()
    if depth > MAX_DEPTH:
        return [(path, "is nested too deeply")], set()
    errs: list = []
    seen: set = set()

    def sub(s, value, p):
        e, ev = _walk(s, value, p, root, depth + 1)
        return e, ev

    if "$ref" in schema:
        e, ev = sub(_resolve(schema["$ref"], root), inst, path)
        errs += e
        seen |= ev
    if "type" in schema:
        want = schema["type"]
        wants = want if isinstance(want, list) else [want]
        if not any(_is_type(inst, w) for w in wants):
            return errs + [(path, f"must be {' or '.join(wants)}, not {_kind(inst)}")], seen
    if "const" in schema and not _same(inst, schema["const"]):
        errs.append((path, f"must be {_short(schema['const'])}"))
    if "enum" in schema and not any(_same(inst, x) for x in schema["enum"]):
        errs.append((path, f"must be one of {', '.join(_short(x) for x in schema['enum'])}"))

    if isinstance(inst, str):
        if len(inst) < schema.get("minLength", 0):
            errs.append((path, f"must have at least {schema['minLength']} characters"))
        if len(inst) > schema.get("maxLength", 10 ** 9):
            errs.append((path, f"must have at most {schema['maxLength']} characters"))
        if "pattern" in schema and not re.search(schema["pattern"], inst):
            errs.append((path, f"{_short(inst)} does not match the pattern {schema['pattern']}"))
    if isinstance(inst, (int, float)) and not isinstance(inst, bool):
        if "minimum" in schema and inst < schema["minimum"]:
            errs.append((path, f"must be at least {schema['minimum']}"))
        if "maximum" in schema and inst > schema["maximum"]:
            errs.append((path, f"must be at most {schema['maximum']}"))

    if isinstance(inst, list):
        if len(inst) < schema.get("minItems", 0):
            errs.append((path, f"needs at least {schema['minItems']} item(s)"))
        if len(inst) > schema.get("maxItems", 10 ** 9):
            errs.append((path, f"allows at most {schema['maxItems']} item(s)"))
        if schema.get("uniqueItems"):
            dumped = [json.dumps(x, sort_keys=True) for x in inst]
            if len(set(dumped)) != len(dumped):
                errs.append((path, "must not repeat an item"))
        if "items" in schema:
            for i, item in enumerate(inst):
                errs += sub(schema["items"], item, _join(path, i))[0]

    if isinstance(inst, dict):
        props = schema.get("properties", {})
        if len(inst) > schema.get("maxProperties", 10 ** 9):
            errs.append((path, f"allows at most {schema['maxProperties']} entries"))
        for key in schema.get("required", []):
            if key not in inst:
                errs.append((path, f"is missing '{key}'"))
        if "propertyNames" in schema:
            for key in inst:
                for _, msg in sub(schema["propertyNames"], key, path)[0]:
                    errs.append((_join(path, key), f"the name {msg}"))
        for key, val in inst.items():
            if key in props:
                seen.add(key)
                errs += sub(props[key], val, _join(path, key))[0]
        if "additionalProperties" in schema:
            ap = schema["additionalProperties"]
            for key, val in inst.items():
                if key in props:
                    continue
                seen.add(key)
                if ap is False:
                    errs.append((_join(path, key), "is not an allowed field here"))
                else:
                    errs += sub(ap, val, _join(path, key))[0]

    for s in schema.get("allOf", []):
        e, ev = sub(s, inst, path)
        errs += e
        seen |= ev
    if "anyOf" in schema:
        results = [sub(s, inst, path) for s in schema["anyOf"]]
        good = [r for r in results if not r[0]]
        if not good:
            best = min(results, key=lambda r: _score(r[0]))
            errs += best[0] or [(path, "matches none of the allowed forms")]
        for r in good:
            seen |= r[1]
    if "oneOf" in schema:
        results = [sub(s, inst, path) for s in schema["oneOf"]]
        good = [r for r in results if not r[0]]
        if len(good) == 1:
            seen |= good[0][1]
        elif good:
            errs.append((path, "matches more than one allowed form"))
        else:
            best = min(results, key=lambda r: _score(r[0]))
            errs += best[0] or [(path, "matches none of the allowed forms")]
    if "if" in schema:
        if not sub(schema["if"], inst, path)[0]:
            if "then" in schema:
                e, ev = sub(schema["then"], inst, path)
                errs += e
                seen |= ev
        elif "else" in schema:
            e, ev = sub(schema["else"], inst, path)
            errs += e
            seen |= ev
    if isinstance(inst, dict) and "unevaluatedProperties" in schema:
        for key, val in inst.items():
            if key in seen:
                continue
            seen.add(key)
            if schema["unevaluatedProperties"] is False:
                errs.append((_join(path, key), "is not an allowed field here"))
            else:
                errs += sub(schema["unevaluatedProperties"], val, _join(path, key))[0]
    return errs, seen


def validate(instance, schema: dict, root: dict | None = None, path: str = "") -> list:
    """All problems as [(path, message)], in document order, without duplicates. Empty list = valid."""
    errs, _ = _walk(schema, instance, path, root or schema, 0)
    out, seen = [], set()
    for item in errs:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out

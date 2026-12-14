#!/usr/bin/env python3
"""Code checks for jd-extract output. One module, two users.

* Online guard: jd_extract.py runs check() on every extraction before anything is
  written to Salesforce. A failed check triggers one retry with the errors fed
  back to the model; a second failure is logged and the record is not written.
* Offline evals: evals/jd-extract/run_evals.py runs the same check() as one of its
  graders, so "passes the guard" means the same thing in production and in CI.

Everything here is deterministic. Nothing calls an LLM.
Standard library only, so it runs on the macOS system Python (3.9).
"""
from __future__ import annotations

import html
import json
import pathlib
import re

HERE = pathlib.Path(__file__).resolve().parent
SCHEMA_PATH = HERE / "skills" / "jd-extract" / "schema.json"

# Mirrors the pay test in skills/jd-extract/criteria.md. Keep the two in step.
PAY_FLOOR_GBP = 100000
GBP_PER_UNIT = {"GBP": 1.0, "EUR": 0.85, "USD": 0.75, "CHF": 0.90,
                "SEK": 0.075, "DKK": 0.115}


# --------------------------------------------------------------- schema

def load_schema():
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


_TYPES = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
}


def validate(value, schema, path="$"):
    """Validate against the subset of JSON Schema that schema.json uses.
    Returns a list of error strings (empty = valid). Written by hand so the
    guard has no third-party dependency."""
    errs = []
    t = schema.get("type")
    if t is not None:
        types = t if isinstance(t, list) else [t]
        if not any(_TYPES[x](value) for x in types):
            return ["%s: expected %s, got %s" % (path, "/".join(types), type(value).__name__)]
    if "enum" in schema and value not in schema["enum"]:
        errs.append("%s: %r is not one of %s" % (path, value, schema["enum"]))
    if isinstance(value, dict):
        props = schema.get("properties", {})
        for k in schema.get("required", []):
            if k not in value:
                errs.append("%s: missing required field '%s'" % (path, k))
        if schema.get("additionalProperties") is False:
            for k in value:
                if k not in props:
                    errs.append("%s: unexpected field '%s'" % (path, k))
        for k, sub in props.items():
            if k in value:
                errs.extend(validate(value[k], sub, "%s.%s" % (path, k)))
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errs.append("%s: needs at least %d items" % (path, schema["minItems"]))
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errs.append("%s: allows at most %d items" % (path, schema["maxItems"]))
        for i, item in enumerate(value):
            errs.extend(validate(item, schema.get("items", {}), "%s[%d]" % (path, i)))
    if isinstance(value, str) and "maxLength" in schema and len(value) > schema["maxLength"]:
        errs.append("%s: longer than %d characters" % (path, schema["maxLength"]))
    if _TYPES["number"](value):
        if "minimum" in schema and value < schema["minimum"]:
            errs.append("%s: below minimum %s" % (path, schema["minimum"]))
        if "maximum" in schema and value > schema["maximum"]:
            errs.append("%s: above maximum %s" % (path, schema["maximum"]))
    return errs


# --------------------------------------------------------------- text helpers

def norm(text):
    """Normalise text for substring checks: entities, quotes, dashes, spacing, case."""
    t = html.unescape(text or "")
    t = t.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    t = re.sub(r"[‒–—―]", "-", t)
    t = re.sub(r"\s+", " ", t)
    return t.strip().lower()


_NUM = re.compile(r"(?<![\d.,])(\d{1,3}(?:[,.]\d{3})+|\d+(?:\.\d+)?)\s*([kKmM])?(?![\d])")


def numbers_in(text):
    """Every amount that appears in the text, as a float. '129,144' -> 129144,
    'EUR 69.083' -> 69083, '125K' -> 125000, '1.4m' -> 1400000."""
    out = set()
    for raw, suffix in _NUM.findall(html.unescape(text or "")):
        if re.fullmatch(r"\d{1,3}([,.]\d{3})+", raw):
            val = float(re.sub(r"[,.]", "", raw))
        else:
            val = float(raw)
        if suffix in ("k", "K"):
            val *= 1000
        elif suffix in ("m", "M"):
            val *= 1000000
        out.add(round(val, 2))
    return out


def to_gbp(amount, currency):
    rate = GBP_PER_UNIT.get(currency or "")
    return None if (amount is None or rate is None) else amount * rate


# --------------------------------------------------------------- the guard

def check(out, jd_text, salary_field="", title=""):
    """Return {"ok": bool, "errors": [...], "warnings": [...]} for one extraction.
    errors block the Salesforce write; warnings are recorded but do not."""
    errors = ["schema " + e for e in validate(out, load_schema())]
    warnings = []
    if errors:
        # Later checks assume the shape is right.
        return {"ok": False, "errors": errors, "warnings": warnings}

    # The title counts as source text: seniority usually comes from it.
    source = (title or "") + "\n" + (jd_text or "") + "\n" + (salary_field or "")
    src_norm = norm(source)
    src_nums = numbers_in(source)

    # 1. Salary must come from the text. This is the hallucination check.
    sal = out["salary"]
    has_num = sal["min"] is not None or sal["max"] is not None
    if has_num:
        for k in ("min", "max"):
            v = sal[k]
            if v is not None and not any(abs(v - n) < 1 for n in src_nums):
                errors.append("salary.%s %s does not appear in the JD or salary field" % (k, v))
        if not sal["currency"]:
            errors.append("salary has numbers but no currency")
        if not sal["quote"]:
            errors.append("salary has numbers but no quote")
        if sal["min"] is not None and sal["max"] is not None and sal["min"] > sal["max"]:
            errors.append("salary.min is greater than salary.max")
        for v in (sal["min"], sal["max"]):
            if v is not None and v < 10000:
                errors.append("salary %s looks like a fragment (not an annual amount)" % v)
    elif any(sal[k] for k in ("currency", "basis", "quote")):
        warnings.append("salary has text fields but no numbers")
    if sal["quote"] and norm(sal["quote"]) not in src_norm:
        errors.append("salary.quote is not verbatim in the JD: %r" % sal["quote"][:80])

    # 2. Evidence must be verbatim.
    for k, q in out["evidence"].items():
        if q and norm(q) not in src_norm:
            errors.append("evidence.%s is not verbatim in the JD: %r" % (k, q[:80]))
    if out["work_model"] in ("Hybrid", "Onsite", "Fully Remote") and not out["evidence"]["work_model"]:
        warnings.append("work_model is %s but has no evidence quote" % out["work_model"])
    if out["people_mgmt_required"] == "Yes" and not out["evidence"]["people_mgmt"]:
        warnings.append("people_mgmt_required is Yes but has no evidence quote")

    # 3. Internal consistency.
    wm, days = out["work_model"], out["office_days"]
    allowed = {"Fully Remote": (None, 0), "Hybrid": (None, 1, 2, 3, 4),
               "Onsite": (None, 5), "Not Stated": (None,)}
    if days not in allowed[wm]:
        errors.append("office_days=%s does not fit work_model=%s" % (days, wm))

    dec, reasons, fit = out["decision"], out["skip_reasons"], out["fit_score"]
    if dec == "Skip" and not reasons:
        errors.append("decision is Skip but skip_reasons is empty")
    if dec == "Apply" and reasons:
        errors.append("decision is Apply but skip_reasons is not empty")
    if dec == "Apply" and fit < 55:
        errors.append("Apply with fit_score %d (criteria: Apply scores 55+)" % fit)
    if dec == "Skip" and fit > 60:
        errors.append("Skip with fit_score %d (criteria: Skip scores 60 or lower)" % fit)

    # 4. The pay rule is arithmetic, so code enforces it rather than trusting the model.
    top_gbp = to_gbp(sal["max"] if sal["max"] is not None else sal["min"], sal["currency"])
    if "PAY_BELOW" in reasons and (top_gbp is None or top_gbp >= PAY_FLOOR_GBP):
        errors.append("PAY_BELOW used but the stated top of range is %s GBP" %
                      ("not stated" if top_gbp is None else int(top_gbp)))
    if dec == "Apply" and top_gbp is not None and top_gbp < PAY_FLOOR_GBP:
        errors.append("Apply but the stated top of range is %d GBP, below the %d floor"
                      % (top_gbp, PAY_FLOOR_GBP))
    if len(set(reasons)) != len(reasons):
        warnings.append("skip_reasons has duplicates")

    return {"ok": not errors, "errors": errors, "warnings": warnings}


if __name__ == "__main__":
    import sys
    data = json.load(open(sys.argv[1]))
    jd = open(sys.argv[2]).read()
    print(json.dumps(check(data, jd), indent=2))

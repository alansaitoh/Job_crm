#!/usr/bin/env python3
"""Unit tests for the guard (jd_checks.py). No LLM, no network.

    python3 tests/test_jd_checks.py
"""
import copy
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import jd_checks as c  # noqa: E402

JD = ("We raised a $150M Series D. This is a hybrid role: part architect, part manager. "
      "You will lead a small team of analysts. Base Salary Range £129,144 &mdash; £152,152 GBP. "
      "This role is in the London office 3 days per week. Other offices: EUR 69.083 stipend.")
GOOD = {
    "core_function": "Revenue Operations", "seniority": "Lead / Principal",
    "people_mgmt_required": "Yes", "work_model": "Hybrid", "office_days": 3, "primary_city": "London",
    "salary": {"min": 129144, "max": 152152, "currency": "GBP", "basis": "base",
               "quote": "Base Salary Range £129,144 — £152,152 GBP"},
    "role_scope": ["Own planning", "Own forecasting"],
    "evidence": {"seniority": "Staff RevOps", "people_mgmt": "lead a small team of analysts",
                 "work_model": "in the London office 3 days per week"},
    "fit_score": 80, "decision": "Apply", "skip_reasons": [], "fit_notes": "Apply.",
}


def run(mut, title="Staff RevOps Manager"):
    o = copy.deepcopy(GOOD)
    mut(o)
    return c.check(o, JD, "", title)


def expect(name, res, ok, needle=None):
    assert res["ok"] == ok, (name, res)
    if needle:
        assert any(needle in e for e in res["errors"]), (name, res["errors"])
    print("ok  %s" % name)


expect("valid extraction passes", run(lambda o: None), True)
expect("numbers parsed: 129,144 and 69.083", c.check(GOOD, JD, "", "Staff RevOps Manager"), True)
assert 69083 in c.numbers_in(JD) and 125000 in c.numbers_in("GBP 125K") and 150000000 in c.numbers_in("$150M")
expect("invented salary is blocked",
       run(lambda o: o["salary"].update(min=140000, max=160000, quote=None)), False, "does not appear")
expect("funding is not salary (150M is in the text but is not a salary quote)",
       run(lambda o: o["salary"].update(min=None, max=150000000, quote="$150M Series D", currency="USD")),
       True)  # grounded - the eval's salary grader is what catches this, not the guard
expect("paraphrased evidence is blocked",
       run(lambda o: o["evidence"].update(people_mgmt="manages a team of analysts")), False, "not verbatim")
expect("evidence from the title is allowed",
       run(lambda o: o["evidence"].update(seniority="Staff RevOps Manager")), True)
expect("office_days must fit work_model",
       run(lambda o: o.update(work_model="Fully Remote")), False, "does not fit")
expect("Skip needs a reason", run(lambda o: o.update(decision="Skip", fit_score=40)), False, "skip_reasons is empty")
expect("Apply with low fit is blocked", run(lambda o: o.update(fit_score=40)), False, "Apply with fit_score")
expect("PAY_BELOW against a high range is blocked",
       run(lambda o: o.update(decision="Skip", skip_reasons=["PAY_BELOW"], fit_score=30)), False, "PAY_BELOW used")
LOW = JD.replace("129,144", "65,000").replace("152,152", "85,000")
o = copy.deepcopy(GOOD)
o["salary"].update(min=65000, max=85000, quote="Base Salary Range £65,000 &mdash; £85,000 GBP")
expect("Apply below the pay floor is blocked", c.check(o, LOW, "", "Staff RevOps Manager"), False, "below the 100000 floor")
o.update(decision="Skip", skip_reasons=["PAY_BELOW"], fit_score=30)
expect("Skip PAY_BELOW below the floor passes", c.check(o, LOW, "", "Staff RevOps Manager"), True)
expect("schema: unknown enum is blocked", run(lambda o: o.update(work_model="Remote")), False, "schema")
print("all guard tests passed")

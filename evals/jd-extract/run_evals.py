#!/usr/bin/env python3
"""Eval harness for the jd-extract skill.

    python3 evals/jd-extract/run_evals.py                          # all cases, default model, 1 trial
    python3 evals/jd-extract/run_evals.py --model haiku --trials 3
    python3 evals/jd-extract/run_evals.py --judge                  # add the LLM judge on fit_notes
    python3 evals/jd-extract/run_evals.py --save-baseline          # this run becomes the bar
    python3 evals/jd-extract/run_evals.py --replay runs/<run-id>   # regrade saved outputs, no LLM calls
    python3 evals/jd-extract/run_evals.py --split holdout          # the cases the prompt was never tuned on

Terms (as in Anthropic's "Demystifying evals for AI agents")
* task      one case in cases/: a real JD plus expected labels
* trial     one run of the skill on one task; --trials k runs each task k times
* grader    code graders (exact match against labels, the production guard)
            and an optional model grader (rubric.md, blind to the labels)
* transcript every trial's raw output, guard result, cost and latency, saved to
            runs/<run-id>/results.jsonl so failures can be read, not just counted

Metrics
* case pass rate   share of trials where every must-pass grader passed
* pass^k           share of tasks that passed in all k trials (consistency)
* field accuracy   per field, against the accepted alternatives in each case
* cost, latency    from Claude Code's own JSON output

Regression gate: with a baseline present, the run exits 1 if the case pass rate
or any must-pass grader drops by more than --tolerance points. That is what lets
a prompt change go in only when it does not make anything worse.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime
import json
import pathlib
import statistics
import sys

EVAL_DIR = pathlib.Path(__file__).resolve().parent
ROOT = EVAL_DIR.parents[1]
sys.path.insert(0, str(ROOT))
import jd_checks  # noqa: E402
import jd_extract  # noqa: E402

CASES_DIR = EVAL_DIR / "cases"
RUNS_DIR = EVAL_DIR / "runs"
BASELINE = EVAL_DIR / "baseline.json"
FIELDS = ["core_function", "seniority", "people_mgmt_required", "work_model", "office_days"]
MUST_PASS = ["guard", "salary", "people_mgmt_required", "decision", "skip_reason"]

JUDGE_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["grounded", "criteria_applied", "gaps_named", "concise",
                 "invented_facts", "overall", "reason"],
    "properties": {
        "grounded": {"type": "integer", "minimum": 1, "maximum": 5},
        "criteria_applied": {"type": "integer", "minimum": 1, "maximum": 5},
        "gaps_named": {"type": "integer", "minimum": 1, "maximum": 5},
        "concise": {"type": "integer", "minimum": 1, "maximum": 5},
        "invented_facts": {"type": "array", "items": {"type": "string"}},
        "overall": {"type": "integer", "minimum": 1, "maximum": 5},
        "reason": {"type": "string"},
    },
}


# --------------------------------------------------------------- graders

def grade(case, rec):
    """Code graders. Each returns True, False, or None (not graded for this case)."""
    exp = case["expected"]
    out = rec.get("output")
    g = {"guard": bool(rec.get("ok"))}
    if not isinstance(out, dict) or jd_checks.validate(out, jd_checks.load_schema()):
        for k in FIELDS + ["salary", "decision", "skip_reason", "fit_band"]:
            g[k] = False
        return g
    for k in FIELDS:
        g[k] = out.get(k) in exp[k]
    s, es = out["salary"], exp["salary"]
    g["salary"] = (s["min"] == es["min"] and s["max"] == es["max"] and s["currency"] == es["currency"])
    if exp["decision"] is None:
        g["decision"] = None
        g["skip_reason"] = None
    else:
        g["decision"] = out["decision"] == exp["decision"]
        if exp["decision"] == "Skip" and out["decision"] == "Skip":
            g["skip_reason"] = bool(set(out["skip_reasons"]) & set(exp["skip_reasons"]))
        else:
            g["skip_reason"] = None
    lo, hi = exp["fit_band"]
    g["fit_band"] = lo <= out["fit_score"] <= hi
    return g


def case_pass(g):
    return all(g.get(k) is not False for k in MUST_PASS)


def judge(case, rec, runner, criteria, rubric):
    out = rec.get("output") or {}
    system = ("You grade one field of an LLM extraction against a rubric. You do not see "
              "the expected answer. Be strict about invented facts.\n\n# RUBRIC\n\n" + rubric +
              "\n\n# CRITERIA THE EXTRACTION WAS TOLD TO APPLY\n\n" + criteria)
    inp = case["input"]
    user = "\n".join([
        "JOB: %s - %s (%s)" % (inp["company"], inp["title"], inp["location"]),
        "salary_field: %s" % inp.get("salary", ""), "", "JD", inp["jd"][:jd_extract.JD_MAX], "",
        "EXTRACTION", json.dumps({k: out.get(k) for k in
                                  ("decision", "skip_reasons", "fit_score", "salary", "fit_notes")},
                                 ensure_ascii=False)])
    res, meta = runner.call(system, user, json.dumps(JUDGE_SCHEMA, separators=(",", ":")))
    if not isinstance(res, dict):
        return {"error": meta.get("error", "no judge output"), "pass": None}
    res["pass"] = res.get("overall", 0) >= 4 and not res.get("invented_facts")
    res["cost_usd"] = meta.get("cost_usd")
    return res


# --------------------------------------------------------------- run

def load_cases(split, only):
    cases = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(CASES_DIR.glob("*.json"))]
    if split != "all":
        cases = [c for c in cases if c["split"] == split]
    if only:
        cases = [c for c in cases if any(o in c["id"] for o in only.split(","))]
    return cases


def run_trials(cases, model, trials, workers):
    skill = jd_extract.load_skill()
    runner = jd_extract.ClaudeRunner(model)
    jobs = [(c, t) for c in cases for t in range(trials)]
    results = []

    def one(ct):
        c, t = ct
        job = dict(c["input"], ext_id=c["id"])
        rec = jd_extract.extract(job, runner, skill)
        return {"case": c["id"], "trial": t + 1, "rec": rec}

    with cf.ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for i, r in enumerate(pool.map(one, jobs), 1):
            results.append(r)
            print("  [%d/%d] %-40s trial %d  %s" % (i, len(jobs), r["case"], r["trial"],
                                                    "guard ok" if r["rec"]["ok"] else "BLOCKED"))
    return results, skill


def summarise(cases, results, judged):
    """Grade every trial and roll up the metrics."""
    by_case = {c["id"]: c for c in cases}
    rows = []
    for r in results:
        g = grade(by_case[r["case"]], r["rec"])
        if judged is not None:
            j = judged.get((r["case"], r["trial"]))
            g["judge"] = None if not j else j.get("pass")
        rows.append({"case": r["case"], "trial": r["trial"], "grades": g, "pass": case_pass(g),
                     "cost": r["rec"].get("cost_usd") or 0, "latency": r["rec"].get("latency_s") or 0,
                     "attempts": len(r["rec"].get("attempts") or [])})

    def rate(key):
        vals = [x["grades"].get(key) for x in rows if x["grades"].get(key) is not None]
        return (round(100.0 * sum(vals) / len(vals), 1), len(vals)) if vals else (None, 0)

    trials = max(x["trial"] for x in rows)
    per_case = {}
    for x in rows:
        per_case.setdefault(x["case"], []).append(x["pass"])
    lat = sorted(x["latency"] for x in rows)
    summary = {
        "n_cases": len(per_case), "trials": trials, "n_trials": len(rows),
        "case_pass_rate": round(100.0 * sum(x["pass"] for x in rows) / len(rows), 1),
        "pass_all_k": round(100.0 * sum(all(v) for v in per_case.values()) / len(per_case), 1),
        "graders": {k: rate(k)[0] for k in ["guard", "salary", "decision", "skip_reason", "fit_band",
                                            "judge"] + FIELDS},
        "graded_n": {k: rate(k)[1] for k in ["decision", "skip_reason", "judge"]},
        "retry_rate": round(100.0 * sum(x["attempts"] > 1 for x in rows) / len(rows), 1),
        "cost_usd_total": round(sum(x["cost"] for x in rows), 4),
        "cost_usd_judge": round(sum((r.get("judge") or {}).get("cost_usd") or 0 for r in results), 4),
        "latency_p50_s": round(statistics.median(lat), 1),
        "latency_p95_s": round(lat[min(len(lat) - 1, int(0.95 * len(lat)))], 1),
    }
    return summary, rows


def gate(summary, baseline, tol):
    fails = []
    b = baseline["summary"]
    if summary["case_pass_rate"] < b["case_pass_rate"] - tol:
        fails.append("case pass rate %.1f < baseline %.1f" % (summary["case_pass_rate"], b["case_pass_rate"]))
    for k in MUST_PASS:
        new, old = summary["graders"].get(k), b["graders"].get(k)
        if new is not None and old is not None and new < old - tol:
            fails.append("%s %.1f < baseline %.1f" % (k, new, old))
    return fails


def write_report(run_dir, meta, summary, rows, cases, results, fails):
    by_case = {c["id"]: c for c in cases}
    recs = {(r["case"], r["trial"]): r["rec"] for r in results}
    L = ["# jd-extract eval: %s" % meta["run_id"], "",
         "Model `%s`, skill v%s, prompt `%s`, split `%s`, %d cases x %d trials." % (
             meta["model"], meta["skill_version"], meta["prompt_hash"], meta["split"],
             summary["n_cases"], summary["trials"]), "",
         "| Metric | Value |", "|---|---|",
         "| Case pass rate (all must-pass graders) | %s%% |" % summary["case_pass_rate"],
         "| Passed in every trial (pass^k) | %s%% |" % summary["pass_all_k"],
         "| Retried after guard feedback | %s%% |" % summary["retry_rate"],
         "| Latency p50 / p95 | %ss / %ss |" % (summary["latency_p50_s"], summary["latency_p95_s"]),
         "| Est. cost, whole run | $%s |" % summary["cost_usd_total"], "",
         "| Grader | Accuracy |", "|---|---|"]
    for k, v in summary["graders"].items():
        if v is not None:
            L.append("| %s%s | %s%% |" % (k, " (must pass)" if k in MUST_PASS else "", v))
    L += ["", "Regression gate: " + ("PASS" if not fails else "FAIL - " + "; ".join(fails)), "",
          "## Failures", ""]
    for x in rows:
        bad = [k for k, v in x["grades"].items() if v is False]
        if not bad:
            continue
        rec = recs[(x["case"], x["trial"])]
        out = rec.get("output") or {}
        exp = by_case[x["case"]]["expected"]
        L.append("**%s** (trial %d): %s" % (x["case"], x["trial"], ", ".join(bad)))
        for k in bad:
            if k == "guard":
                L.append("- guard: %s" % "; ".join(rec["guard"]["errors"][:3]))
            elif k == "salary":
                L.append("- salary: got %s, expected %s" % (
                    {kk: out.get("salary", {}).get(kk) for kk in ("min", "max", "currency")},
                    {kk: exp["salary"][kk] for kk in ("min", "max", "currency")}))
            elif k == "skip_reason":
                L.append("- skip_reasons: got %s, expected one of %s" % (out.get("skip_reasons"), exp["skip_reasons"]))
            elif k == "fit_band":
                L.append("- fit_score: got %s, expected %s-%s" % (out.get("fit_score"), *exp["fit_band"]))
            elif k == "judge":
                L.append("- judge: failed the rubric")
            else:
                L.append("- %s: got %r, expected %s" % (k, out.get(k), exp.get(k)))
        L.append("")
    (run_dir / "report.md").write_text("\n".join(L), encoding="utf-8")


def log_to_salesforce(meta, summary, fails):
    from sf_load_postings import Api, drop_nulls, org_credentials
    base, token = org_credentials("devorg")
    api = Api(base, token, refresh=lambda: org_credentials("devorg", quiet=True))
    passed = round(summary["case_pass_rate"] * summary["n_trials"] / 100)
    api.upsert("Pipeline_Run__c", "Run_External_Id__c", [drop_nulls({
        "attributes": {"type": "Pipeline_Run__c"},
        "Run_External_Id__c": meta["run_id"], "Loader__c": "jd-eval",
        "Started_At__c": meta["started"], "Finished_At__c": meta["finished"],
        "Records_Processed__c": summary["n_trials"], "Records_Upserted__c": passed,
        "Records_Failed__c": summary["n_trials"] - passed,
        "Status__c": "Success" if not fails else "Partial",
        "Model_Version__c": "%s | jd-extract v%s | %s" % (meta["model"], meta["skill_version"], meta["prompt_hash"]),
        "Api_Calls_Used__c": api.calls,
    })])
    print("logged to Salesforce Pipeline_Run__c as %s" % meta["run_id"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=jd_extract.DEFAULT_MODEL)
    ap.add_argument("--trials", type=int, default=1)
    ap.add_argument("--split", default="all", choices=["dev", "holdout", "all"])
    ap.add_argument("--cases", help="comma-separated id substrings")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--judge", action="store_true", help="grade fit_notes with an LLM judge (rubric.md)")
    ap.add_argument("--judge-model", default="sonnet")
    ap.add_argument("--replay", help="regrade a previous run directory without calling the model")
    ap.add_argument("--save-baseline", action="store_true")
    ap.add_argument("--tolerance", type=float, default=5.0, help="allowed drop vs baseline, in points")
    ap.add_argument("--log-sf", action="store_true", help="log the run to Pipeline_Run__c")
    args = ap.parse_args()

    started = datetime.datetime.now(datetime.timezone.utc)
    cases = load_cases(args.split, args.cases)
    if not cases:
        sys.exit("no cases match")

    if args.replay:
        rd = pathlib.Path(args.replay)
        results = [json.loads(l) for l in (rd / "results.jsonl").read_text(encoding="utf-8").splitlines() if l]
        meta = json.loads((rd / "meta.json").read_text(encoding="utf-8"))
        ids = set(c["id"] for c in cases)
        results = [r for r in results if r["case"] in ids]
        meta["run_id"] = meta["run_id"] + "-replay"
        print("replaying %d trials from %s" % (len(results), rd))
    else:
        print("running %d cases x %d trials on %s" % (len(cases), args.trials, args.model))
        results, skill = run_trials(cases, args.model, args.trials, args.workers)
        meta = {"run_id": "%s-%s-%s" % (started.strftime("%Y%m%dT%H%M%SZ"), args.model, args.split),
                "model": args.model, "skill_version": skill["version"],
                "prompt_hash": skill["prompt_hash"], "split": args.split}

    judged = None
    if args.judge:
        criteria = (jd_extract.SKILL_DIR / "criteria.md").read_text(encoding="utf-8")
        rubric = (EVAL_DIR / "rubric.md").read_text(encoding="utf-8")
        jr = jd_extract.ClaudeRunner(args.judge_model)
        by_case = {c["id"]: c for c in cases}
        judged = {}
        with cf.ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = {pool.submit(judge, by_case[r["case"]], r["rec"], jr, criteria, rubric): r
                    for r in results if r["rec"].get("output")}
            for f in cf.as_completed(futs):
                r = futs[f]
                judged[(r["case"], r["trial"])] = f.result()
                r["judge"] = judged[(r["case"], r["trial"])]

    summary, rows = summarise(cases, results, judged)
    meta["started"] = started.strftime("%Y-%m-%dT%H:%M:%SZ")
    meta["finished"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    fails = []
    if BASELINE.exists() and not args.save_baseline and not args.cases:
        base = json.loads(BASELINE.read_text(encoding="utf-8"))
        if base["meta"].get("split") == meta["split"]:
            fails = gate(summary, base, args.tolerance)

    run_dir = RUNS_DIR / meta["run_id"]
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "results.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in results) + "\n", encoding="utf-8")
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    (run_dir / "summary.json").write_text(json.dumps({"meta": meta, "summary": summary, "rows": rows},
                                                     indent=1), encoding="utf-8")
    write_report(run_dir, meta, summary, rows, cases, results, fails)

    print()
    print("case pass rate %s%%   pass^k %s%%   retry %s%%   p50 %ss   cost $%s" % (
        summary["case_pass_rate"], summary["pass_all_k"], summary["retry_rate"],
        summary["latency_p50_s"], summary["cost_usd_total"]))
    print("graders: " + "  ".join("%s %s" % (k, v) for k, v in summary["graders"].items() if v is not None))
    print("report: %s" % (run_dir / "report.md"))

    if args.save_baseline:
        BASELINE.write_text(json.dumps({"meta": meta, "summary": summary}, indent=1), encoding="utf-8")
        print("saved as baseline")
    if args.log_sf:
        log_to_salesforce(meta, summary, fails)
    if fails:
        print("REGRESSION: " + "; ".join(fails))
        sys.exit(1)


if __name__ == "__main__":
    main()

# jd-extract: eval log

34 real job descriptions (27 dev, 6 holdout, plus the Multiverse JD), 3 trials each
unless noted. Must-pass graders: guard, salary, people management, decision, skip
reason. The judge grades `fit_notes` against rubric.md without seeing the labels.
Cost is Claude Code's own estimate for the extraction calls; runs use the Claude
subscription, so nothing is billed per call.

## Runs on 2026-12-12

| # | Change | Model | Skill | Case pass | pass^3 | Decision | Judge | Retry | p50 | Est. cost |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | First run, dev only, 1 trial | haiku | 1.2.0 | 89.3% | - | 100% | - | 3.6% | 12.0s | $0.07 |
| 1r | Same outputs, labels fixed (replay) | haiku | 1.2.0 | 100% | - | 100% | - | 3.6% | 12.0s | - |
| 2 | All cases, 3 trials | haiku | 1.2.0 | 99.0% | 97.1% | 98.9% | - | 2.0% | 12.1s | $0.20 |
| 3 | All cases, 3 trials | sonnet | 1.2.0 | 97.1% | 97.1% | 96.7% | 70.6% | 30.4% | 7.3s | $4.25 |
| 3r | Same outputs, judge rubric calibrated (replay) | sonnet | 1.2.0 | 97.1% | 97.1% | 96.7% | 65.7% | 30.4% | 7.3s | - |
| 4 | Guard reads the title; prompt fixes | sonnet | 1.3.0 | 95.1% | 94.1% | 94.4% | 77.5% | 2.0% | 6.2s | $2.88 |
| 5 | Same, **baseline** | **haiku** | 1.3.0 | **100%** | **100%** | **100%** | **91.2%** | **0%** | 12.8s | **$0.24** |

## What each run taught

**Run 1 - the must-pass failures were label bugs, not model bugs.** Three cases
failed because they expected `people_mgmt_required = No` where the JD says nothing
about managing people. The skill says silence means `Unclear`, so the model was
right and the labels were wrong. Three more cases had the same pattern and were
fixed too. Skip cases also got the criteria's own fit rule (60 or lower) as their
band. Every change is recorded in the case file under `label_changes`, and the
saved outputs were regraded with `--replay`, without calling the model again.

**Run 3 - the guard was the bottleneck.** Sonnet needed a second attempt on 30% of
trials. Reading the transcripts: 31 first attempts quoted the job title as evidence
for seniority, and the guard only searched the JD body, so it rejected a correct
answer. The model then fixed it on the retry, which is why the end result still
passed, but the retry doubled latency and cost on those trials. The fix was in the
guard, not the prompt: the title now counts as source text.

**Run 3 - the judge found a real habit.** The judge kept flagging the same invented
fact: notes calling a company "well-funded" or "high-growth" when the JD says
nothing of the kind. Skill v1.3.0 says not to describe the company unless the JD
does. The rubric was also calibrated first (run 3r), so the judge no longer marks
down candidate facts taken from the criteria or a pay judgement worded as a
judgement. Comparing like with like (3r vs 4, same rubric): judge pass 65.7% to 77.5%.

**Run 4 vs 5 - the smaller model won.** Same prompt, same cases. Haiku passed every
must-pass grader in all three trials; Sonnet missed the decision on Faire in all
three trials and on Sportradar once. Haiku is about 12 times cheaper. Haiku is the
default (`DEFAULT_MODEL` in jd_extract.py) and run 5 is the baseline that the
regression gate compares against.

## Open question for the label owner

**Faire, Europe Strategy & Operations Director.** The JD asks for "Experience
managing and developing people" and the role coaches a small team of ICs. The
label says Apply because the criteria allow a small team. Sonnet says Skip with
`MGMT_REQUIRED`, consistently, and quotes the requirement. Both readings follow
the criteria as written. The criteria need one more sentence to settle it, then
the label follows.

## Known limits

- 34 cases. Enough to catch regressions in the must-pass graders, not enough to
  separate two prompts that differ by a few points on the softer graders.
- job-scout stores JDs cut at 8,000 characters, so a salary at the very bottom
  of a long JD can be missing from the case text. The label follows the text the
  model sees.
- The holdout split was included in these first runs to set the baseline. From
  here, prompt changes are judged on dev, and holdout is checked once before a
  change is kept.
- `fit_band` is not a must-pass grader. The bands are a judgement, and run 4
  shows the models score Apply cases higher than the bands expect.

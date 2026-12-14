# jd-extract eval: 20261213T141313Z-haiku-all

Model `haiku`, skill v1.3.0, prompt `4215f1a2b3`, split `all`, 3 cases x 1 trials.

| Metric | Value |
|---|---|
| Case pass rate (all must-pass graders) | 100.0% |
| Passed in every trial (pass^k) | 100.0% |
| Retried after guard feedback | 0.0% |
| Latency p50 / p95 | 95.5s / 118.5s |
| Est. cost, whole run | $0.2273 |

| Grader | Accuracy |
|---|---|
| guard (must pass) | 100.0% |
| salary (must pass) | 100.0% |
| decision (must pass) | 100.0% |
| skip_reason (must pass) | 100.0% |
| fit_band | 66.7% |
| core_function | 100.0% |
| seniority | 66.7% |
| people_mgmt_required (must pass) | 100.0% |
| work_model | 100.0% |
| office_days | 100.0% |

Regression gate: PASS

## Failures

**chainguard-staff-revops-emea** (trial 1): fit_band
- fit_score: got 73, expected 75-95

**multiverse-gtm-engineer** (trial 1): seniority
- seniority: got 'Senior Analyst', expected ['Unclear', 'Manager', 'Lead / Principal']

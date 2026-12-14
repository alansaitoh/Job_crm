# jd-extract eval: 20261212T191724Z-sonnet-all

Model `sonnet`, skill v1.3.0, prompt `4215f1a2b3`, split `all`, 34 cases x 3 trials.

| Metric | Value |
|---|---|
| Case pass rate (all must-pass graders) | 95.1% |
| Passed in every trial (pass^k) | 94.1% |
| Retried after guard feedback | 2.0% |
| Latency p50 / p95 | 6.2s / 14.1s |
| Est. cost, whole run | $2.88 |

| Grader | Accuracy |
|---|---|
| guard (must pass) | 100.0% |
| salary (must pass) | 100.0% |
| decision (must pass) | 94.4% |
| skip_reason (must pass) | 100.0% |
| fit_band | 87.3% |
| judge | 77.5% |
| core_function | 93.1% |
| seniority | 95.1% |
| people_mgmt_required (must pass) | 100.0% |
| work_model | 100.0% |
| office_days | 100.0% |

Regression gate: PASS

## Failures

**adyen-gtm-systems-manager** (trial 1): fit_band
- fit_score: got 86, expected 55-85

**adyen-gtm-systems-manager** (trial 3): fit_band
- fit_score: got 86, expected 55-85

**affirm-analytics-lead-full-stack** (trial 2): fit_band
- fit_score: got 80, expected 30-75

**affirm-analytics-lead-full-stack** (trial 3): judge
- judge: failed the rubric

**airbnb-senior-bizops-growth-lead** (trial 1): fit_band
- fit_score: got 80, expected 35-75

**airbnb-senior-bizops-growth-lead** (trial 2): fit_band
- fit_score: got 80, expected 35-75

**airbnb-senior-bizops-growth-lead** (trial 3): fit_band, judge
- fit_score: got 80, expected 35-75
- judge: failed the rubric

**benchling-gtm-so** (trial 1): seniority, judge
- seniority: got 'Lead / Principal', expected ['Manager', 'Senior Manager', 'Unclear']
- judge: failed the rubric

**benchling-gtm-so** (trial 2): seniority, judge
- seniority: got 'Lead / Principal', expected ['Manager', 'Senior Manager', 'Unclear']
- judge: failed the rubric

**benchling-gtm-so** (trial 3): seniority
- seniority: got 'Lead / Principal', expected ['Manager', 'Senior Manager', 'Unclear']

**celonis-so-working-student** (trial 3): core_function
- core_function: got 'GTM Planning', expected ['Other', 'Business Operations', 'Sales Strategy']

**chainguard-staff-revops-emea** (trial 1): judge
- judge: failed the rubric

**chainguard-staff-revops-emea** (trial 2): judge
- judge: failed the rubric

**enpal-junior-sales-ops** (trial 1): core_function
- core_function: got 'Business Operations', expected ['Revenue Operations', 'Other']

**enpal-junior-sales-ops** (trial 2): core_function
- core_function: got 'Business Operations', expected ['Revenue Operations', 'Other']

**enpal-junior-sales-ops** (trial 3): core_function
- core_function: got 'Business Operations', expected ['Revenue Operations', 'Other']

**factory-gtm-so-emea-lead** (trial 1): judge
- judge: failed the rubric

**factory-gtm-so-emea-lead** (trial 3): judge
- judge: failed the rubric

**faire-europe-so-director** (trial 1): decision, fit_band, judge
- decision: got 'Skip', expected Apply
- fit_score: got 45, expected 55-85
- judge: failed the rubric

**faire-europe-so-director** (trial 2): decision, judge
- decision: got 'Skip', expected Apply
- judge: failed the rubric

**faire-europe-so-director** (trial 3): decision, fit_band, judge
- decision: got 'Skip', expected Apply
- fit_score: got 50, expected 55-85
- judge: failed the rubric

**fireworks-head-gtm-field-so-emea** (trial 1): core_function
- core_function: got 'Sales Strategy', expected ['Field Operations', 'GTM Planning', 'Revenue Operations']

**fireworks-head-gtm-field-so-emea** (trial 2): core_function
- core_function: got 'Sales Strategy', expected ['Field Operations', 'GTM Planning', 'Revenue Operations']

**fireworks-head-gtm-field-so-emea** (trial 3): core_function
- core_function: got 'Sales Strategy', expected ['Field Operations', 'GTM Planning', 'Revenue Operations']

**harvey-gtm-so-emea** (trial 1): seniority
- seniority: got 'Senior Analyst', expected ['Senior Manager', 'Manager', 'Lead / Principal', 'Unclear']

**harvey-gtm-so-emea** (trial 2): seniority
- seniority: got 'Senior Analyst', expected ['Senior Manager', 'Manager', 'Lead / Principal', 'Unclear']

**harvey-gtm-systems-admin-emea** (trial 3): judge
- judge: failed the rubric

**monzo-senior-director-commercial-ops** (trial 1): judge
- judge: failed the rubric

**monzo-senior-director-commercial-ops** (trial 3): judge
- judge: failed the rubric

**monzo-so-manager-madrid** (trial 1): judge
- judge: failed the rubric

**notion-sales-so-manager-emea** (trial 1): fit_band, judge
- fit_score: got 86, expected 55-85
- judge: failed the rubric

**notion-sales-so-manager-emea** (trial 2): fit_band, judge
- fit_score: got 86, expected 55-85
- judge: failed the rubric

**plaid-business-operations** (trial 3): judge
- judge: failed the rubric

**pleo-tpm-revops** (trial 2): judge
- judge: failed the rubric

**pleo-tpm-revops** (trial 3): judge
- judge: failed the rubric

**preply-head-revops-systems** (trial 1): judge
- judge: failed the rubric

**sportradar-pricing-analyst** (trial 1): judge
- judge: failed the rubric

**sportradar-pricing-analyst** (trial 2): decision
- decision: got 'Apply', expected Skip

**sportradar-pricing-analyst** (trial 3): decision, judge
- decision: got 'Apply', expected Skip
- judge: failed the rubric

**watershed-sales-ops-lead** (trial 1): fit_band
- fit_score: got 88, expected 55-85

**watershed-sales-ops-lead** (trial 2): fit_band
- fit_score: got 88, expected 55-85

**watershed-sales-ops-lead** (trial 3): fit_band
- fit_score: got 88, expected 55-85

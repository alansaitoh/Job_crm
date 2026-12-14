# Decision criteria

These are the rules I use when I decide whether to apply. The skill reads this
file, the eval cases are labelled against it, and the code guard enforces the
parts that can be checked mechanically. Change a rule here, then rerun the evals.

## Candidate

- About 10 years in GTM planning, revenue operations and quantitative analytics at
  global B2B SaaS. Strengths: annual planning, capacity, quota and territory design,
  forecasting, account and deal scoring, financial and scenario modelling.
- Builds AI-native tooling: Claude, Cursor, GitHub Actions, Snowflake, SQL, Python,
  Salesforce. Moving toward GTM Engineering.
- No direct people-management experience. Has mentored and onboarded people.
- Bilingual English and Japanese.

## Two tests. Both must pass for Apply.

1. **Pay.** Base pay of at least GBP 100,000 a year must be plausible.
   - If the posting states a range and the top of the range is below GBP 100,000
     (convert with the table below), the answer is Skip with `PAY_BELOW`.
   - If pay is not stated, do not guess a number. Judge plausibility from level
     and company, and do not skip for pay alone.
2. **Role fit.** The work must be one of: GTM strategy and operations, revenue
   operations, GTM planning, GTM finance, GTM or revenue analytics, business
   operations, deal desk or pricing with a strategic remit, GTM systems or GTM
   engineering.

## Reasons to skip (use these codes)

| Code | When |
|---|---|
| `PAY_BELOW` | Stated range tops out below GBP 100,000 equivalent. |
| `MGMT_REQUIRED` | Managing a team is a core requirement (for example "manage a team from day one", "track record of building and managing teams", "2+ years in leadership"). Leading a small team of a few people is acceptable and is NOT a reason to skip. A role that starts as an IC and may grow into management is acceptable. |
| `JUNIOR` | Entry level, junior, working student, or analyst level with about 3 years required. |
| `ROLE_MISMATCH` | The work is outside the list above: marketing or CRM lifecycle analytics, product analytics, regulatory operations, order fulfilment queues, supply chain, pure programme management of engineering delivery, transport data operations, and similar. |
| `ENGINEERING_HEAVY` | Writing production software is the main job. |
| `LOCATION` | Outside Europe. Any European city is fine, relocation inside Europe is fine. |

## Things that are NOT reasons to skip

- Office days, including fully in-office roles.
- Company size, valuation or brand.
- Visa sponsorship limited to one country (relocation is fine).
- A title of Head or Director, as long as team management is not a core requirement.

## Currency table (approximate, for the pay test only)

| Currency | GBP per unit |
|---|---|
| GBP | 1.00 |
| EUR | 0.85 |
| USD | 0.75 |
| CHF | 0.90 |
| SEK | 0.075 |
| DKK | 0.115 |

## Fit score

0 to 100. Apply decisions score 55 or higher. Skip decisions score 60 or lower.
Rough bands: 85+ the role is a near-exact match; 70 to 84 strong; 55 to 69 workable
with gaps; below 55 weak or blocked by a skip reason.

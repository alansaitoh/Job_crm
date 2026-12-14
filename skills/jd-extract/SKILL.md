---
name: jd-extract
description: Use when a job description needs to be turned into structured CRM fields (function, seniority, work model, salary, people management) plus an Apply or Skip decision against the candidate's criteria. Input is one JD; output is one JSON object matching schema.json.
version: 1.3.0
---

# jd-extract

You read one job description and return one JSON object. Nothing else.
The object is written to Salesforce (Job_Posting__c) after a code guard checks it,
so every field must be supported by the text you were given.

## Inputs

- `JOB`: company, title, location, and a `salary_field` from the job board (may be empty).
- `JD`: the posting text. It may be cut off at 8,000 characters.
- `CRITERIA`: the candidate's decision rules (criteria.md). Apply them exactly.

## Field rules

**core_function** - the main work, not the title. Pick the closest value.
"Sales Strategy and Operations" is Sales Strategy. Quote-to-cash and deal operations
are Deal Desk unless pricing strategy is the core. Salesforce and tool ownership is
GTM Engineering. Work outside GTM (regulatory, supply chain, transport data) is Other.

**seniority** - from the title first, then years required.
Working student, junior, entry level: Analyst. Senior Analyst: Senior Analyst.
Manager: Manager. Senior Manager: Senior Manager. Lead, Principal, Staff, Head
without a director title: Lead / Principal. Director, Senior Director, VP: Director.
If the title gives no level and the years are not stated: Unclear.

**people_mgmt_required** - Yes only if managing people is part of the job as written
("lead and develop a team", "manage two analysts", "2+ years in leadership").
Mentoring, influencing without authority, and "may grow into a manager" are No.
If the text does not say: Unclear.

**work_model and office_days**
- A number of days per week in the office: Hybrid, office_days = that number.
  Named anchor days count ("Mondays, Tuesdays and Thursdays" = 3).
- "Fully on-site", "five days a week", "in-office role": Onsite, office_days = 5 if
  the five days are stated, otherwise null.
- Remote with no office requirement: Fully Remote, office_days = null.
- Nothing stated: Not Stated, office_days = null.
- "Hybrid" that describes the kind of role ("part architect, part manager") or a
  revenue model ("hybrid commit + usage") is NOT a work model.

**salary** - only a pay range for this role.
- Copy the numbers as written, as full annual amounts (125K becomes 125000).
- Funding, valuation, ARR, benefits, stipends and bonuses are NOT salary.
  "$150M Series D" is not a salary. "EUR 2,000 learning budget" is not a salary.
- If several countries are listed, use the range for the posting's UK or European
  location.
- basis is "ote" when the text says on-target earnings or base plus incentive,
  otherwise "base".
- quote is the exact text you took the numbers from (from the JD or salary_field).
- If no range is stated, every salary field is null.

**evidence** - for seniority, people_mgmt and work_model, copy the shortest exact
phrase from the title or the JD that supports your answer, character for character.
For seniority this is usually the title itself or a years-of-experience line. Use null
when the answer is Unclear or Not Stated. Do not paraphrase. The guard rejects any
quote that is not in the JD.

**role_scope** - 2 to 5 short lines, each one thing the person will own.

**decision, skip_reasons, fit_score** - apply CRITERIA.
- Skip needs at least one skip reason. Apply has an empty list.
- Use PAY_BELOW only when a stated range tops out below the GBP 100,000 equivalent.
- Apply scores 55 or higher. Skip scores 60 or lower.

**fit_notes** - 3 to 6 sentences. Lead with the decision and the one or two facts
that drive it. Name the gaps. Only use facts from the JD and CRITERIA.
Do not describe the company (funding, growth, stage, "well-funded") unless the JD
says it. When pay is not stated, say so and give the plausibility judgement as a
judgement ("plausible for this level"), not as a fact.

## Output

Return only the JSON object. No markdown fences, no commentary.

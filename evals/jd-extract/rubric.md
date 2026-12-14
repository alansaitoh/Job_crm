# Rubric: fit_notes (LLM judge)

The code graders check fields that have one right answer. This rubric covers the
one field that does not: the written reasoning in `fit_notes`. The judge sees the
JD, the criteria and the extraction. It does not see the expected labels.

Score each dimension from 1 to 5.

## grounded
Every factual claim about the role (pay, location, team, years, scope) appears in
the JD or the salary field.
- 5: every claim can be found in the JD.
- 3: one claim is a reasonable reading but not stated.
- 1: a claim contradicts the JD or is invented (for example a salary that is not there).

Not invented, and not a reason to mark down:
- facts about the candidate that come from the criteria;
- a pay plausibility judgement when no range is stated, if it is worded as a judgement;
- a seniority level read from the title.
Invented: a description of the company (funding, growth, stage) that the JD does
not contain, a requirement the JD does not state, or a number that is not there.

## criteria_applied
The decision follows criteria.md: the two tests (pay, role fit) and the skip codes.
- 5: the decision and every skip reason follow directly from the criteria.
- 3: the decision is defensible but the reason given is not the criteria's reason.
- 1: the notes skip or apply for a reason the criteria say to ignore (office days,
  brand, visa limited to one country), or ignore a stated range below the floor.

## gaps_named
The notes name the specific gaps or risks a reader should check before applying.
- 5: names the concrete gaps (for example "asks for 2+ years managing people").
- 3: generic ("some gaps in experience").
- 1: no gaps named although the JD has obvious ones.

## concise
3 to 6 sentences, decision first.
- 5: decision first, no filler.
- 1: long, repetitive, or the decision is buried.

## Pass rule
Pass when `overall` is 4 or 5 and `invented_facts` is empty.
`overall` is the judge's holistic score, not the average.

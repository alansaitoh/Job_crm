# Job Search CRM

A working CRM for my own job search, built on a Salesforce Developer Edition org.

It is fed by `job-scout`, a pipeline I run on my laptop that reads the public job
boards of ~8,000 companies three times a day, scores every matching posting
against my criteria, and emails me the new ones. That pipeline had no memory:
it could tell me what was new, but not where any application stood, which
companies were worth the effort, or what I had already decided about a posting.
This repo is the layer that holds that state.

It is a real tool, not a demo. I use it.

---

## Architecture

```mermaid
flowchart LR
  subgraph SRC[Sources]
    JB[Job boards<br/>public, read only]
    GM[Gmail<br/>headers only]
  end
  subgraph MAC[My Mac: Python jobs on a schedule]
    SC[job-scout<br/>~8,000 companies]
    EX[JD extractor<br/>skill + JSON schema, LLM]
    GD{Guard<br/>every field cites its JD line}
    LD[Loader<br/>upsert, batched]
    ES[Email sync<br/>no reply in 7 days: task + email]
    WD[Watchdog<br/>every morning]
  end
  subgraph SF[Salesforce]
    AC[Account]
    JP[Job Posting]
    OP[Opportunity<br/>my application]
    PR[Pipeline Run]
    AT[Activities]
    FL[Flows]
  end
  subgraph USE[Who uses it]
    ME[Me, every day]
    CL[Claude via MCP]
  end
  JB -- REST --> SC --> EX --> GD -- passed only --> LD --> AC & JP
  GD -. fails twice: not written .-> X[blocked]
  GM -- IMAP --> ES --> AT
  JP --> OP
  FL --> OP
  LD --> PR
  WD -- reads run log --> PR
  WD -- emails me --> ME
  SF --> ME
  CL <-- REST / SOQL --> SF
```

How the extractor changes: a new prompt or model ships only if the eval suite
(34 real JDs, 3 runs each, LLM judge for made-up claims) holds against
`evals/jd-extract/baseline.json`.

| Box on the map | Where it lives |
|---|---|
| job-scout | `job-scout/company_master/` (`fetch_jobs.py`, `detect_ats.py`, `run_daily.sh`) |
| JD extractor | `jd_extract.py`, `skills/jd-extract/` |
| Guard | `jd_checks.py`, `tests/test_jd_checks.py` |
| Loader | `sf_load_postings.py` (auth + HTTP), `sf_load_extractions.py`, `sf_load_applications.py`, `sf_load_profiles.py`, `sf_load_manual_jd.py` |
| Email sync | `sf_sync_email.py`, `setup_email_interviews.sh` |
| Watchdog | `sf_watchdog.py`, `install_watchdog.sh` |
| Salesforce objects, Flows, layouts | `force-app/main/default/` (deployed with `sf` CLI) |
| MCP server | `mcp_server/job_crm_mcp.py`, `install_mcp.sh`, `tests/test_mcp_server.py` |
| Eval suite | `evals/jd-extract/` |

Personal data (my applications, email, interview prep notes, raw JD dumps and
scraped company lists) is kept out of the repo; see `.gitignore`.

---

## What it does

```
job-scout (laptop)                      Salesforce
──────────────────                      ──────────
companies_master.csv  ─┐
jobs_current.csv      ─┼─ sf_load_postings.py ──▶  Account
jobs_seen.json        ─┘                           Job_Posting__c
                                                   Pipeline_Run__c

company_profiles.json ─┬─ sf_load_profiles.py ──▶  Account (scores + evidence)
evals.json            ─┘                           Job_Posting__c (fit, level)

applications.csv      ─── sf_load_applications.py ─▶ Opportunity

manual_postings.json  ─── sf_load_manual_jd.py ───▶ Job_Posting__c (+ JD text)
      + jd/*.txt                                    linked to its Opportunity
```

Current contents: 128 companies, 238 postings, 40 applications, company research
for 27 companies.

---

## Design decisions

These are the parts I would defend in a review.

### Applications live on Opportunity, not a custom object

A job search *is* a pipeline. Putting applications on the standard Opportunity
object means stages, probability, close dates, forecast categories, reports,
dashboards, activity history and the mobile app all work without building
anything. A custom `Application__c` would have meant rebuilding every one of
those by hand.

The same reasoning puts companies on Account and recruiters on Contact. Only two
custom objects exist, because nothing standard represents them:

| Object | Why custom |
|---|---|
| `Job_Posting__c` | No standard object represents a posting |
| `Pipeline_Run__c` | Instrumentation for the loaders |

### Opportunity stages are replaced, and `No Response` is one of them

The standard sales stages (Prospecting, Negotiation, Closed Won…) do not
describe a job search. They are replaced via a `StandardValueSet` with
Preparing → Applied → Recruiter Screen → Hiring Manager → Interview Loop →
Final Round → Offer, closing into Closed Won, Rejected, **No Response** or
Withdrawn.

`No Response` exists because most applications die silently, and that is not the
same outcome as a rejection. Collapsing them hides which channels actually get
a reply. Of my 40 applications, 6 are rejections and 3 are silence — a
distinction that disappears if both are "Closed Lost".

### Every write is an upsert on an external ID

Nothing is ever inserted. Each object carries a unique, indexed External ID:

| Object | External ID | Derived from |
|---|---|---|
| Account | `Company_External_Id__c` | lowercased company name |
| `Job_Posting__c` | `Posting_External_Id__c` | SHA1 of the posting URL |
| Opportunity | `Application_External_Id__c` | company + role slug |
| `Pipeline_Run__c` | `Run_External_Id__c` | UTC timestamp + host |

Running a loader three times leaves the org identical to running it once. There
is no dedupe step and no delete-then-reload, because duplicates cannot be
created in the first place.

The posting key is a hash rather than the URL itself because posting URLs
routinely exceed the 255-character limit on an indexed text field, and an
indexed field is what upsert requires.

### Fields a human owns are not in the payload

`Decision__c` is the one field I edit by hand — Apply, Applied, Watch, Skip.
The LLM-extracted fields (`Core_Function__c`, `Role_Scope__c`, `Fit_Notes__c`,
`Work_Model__c` …) are owned by the extraction step.

None of them are sent by the postings loader. Omitted fields are untouched on
update, so the nightly run cannot reset a decision I made this morning. This is
cheaper and more reliable than conditional update logic: the guarantee comes
from the shape of the payload, not from a branch that could be wrong.

### The run record is written first, marked Failed

`Pipeline_Run__c` is created *before* the work starts, with `Status__c = Failed`,
then updated to Success or Partial at the end. If the process dies, that row
survives as evidence.

Writing the log after success loses exactly the runs you most need to see. I
learned this the hard way on job-scout: a run hung for twelve hours and left no
log line at all, because Python buffers stdout when redirected, so nothing had
been flushed. Three days of job alerts silently stopped. The run record here is
the fix for that class of failure.

### Rate limits are measured, not assumed

Developer Edition allows 15,000 API calls per 24 hours. Each loader reads
`GET /services/data/vXX/limits` at the start and the end and records the
consumption on the run record. The postings loader uses 8 calls for 128
companies and 238 postings, because writes go through the Composite sObject
Collections endpoint in batches of 200 rather than one call per record.

`/limits` is used rather than the `Sforce-Limit-Info` response header because
the header is not always present; the endpoint always answers.

### Two scores, and the gap between them

`Score__c` is the rule-based score from job-scout: regex matches on the job
title and body, plus a small company-size bonus. `Fit_Score_LLM__c` is a
judgement made from reading the posting. They are deliberately separate fields,
and `Score_Gap__c` is the difference.

A large gap means a scoring rule is probably wrong. That is the eval loop: I
have already fixed three rules by hand after noticing misses — forecast, sales
ops and field ops were not being credited — and the gap column is how that
detection stops being manual.

Company standing and AI-nativeness are a third axis, held on Account with the
evidence behind each number, so a strong role at a weak company cannot hide
behind a high job score.

### Company matching is deliberately loose, and that has a cost

job-scout matches companies to ATS slugs by name, accepting some false
positives. Loading everything into Salesforce next to each other made one
failure obvious immediately: the Multiverse row pointed at `ashby:stackfuel`,
a different company in Berlin. The London company's postings were never being
collected at all, and another company's German-language postings were being
attributed to it. A list of postings in an email never surfaced that. Joining
companies and postings in a CRM did, in one glance.

---

## Things that bit me

**Fields deployed through the Metadata API are invisible, including to admins.**
Created in Setup, a field defaults to visible for every profile. Deployed as
metadata, it defaults to hidden, and field-level security applies to System
Administrator too. SOQL then reports `No such column`, which reads like the
field does not exist. The tell was that exactly one field was queryable — the
required one, because FLS cannot hide a required field. The fix is a permission
set; it must omit required fields (setting FLS on them is an error) and mark
formula fields read-only.

**`sf org display --json` does not return the access token.** It returns the
string `[REDACTED] Use 'sf org auth show-access-token' to view`, which a script
will happily send as a bearer token and get `INVALID_AUTH_HEADER` back. The
loader now tries several token sources and validates each against a real API
call before using it, and rejects any candidate containing a space or the word
REDACTED — the value is checked, not the field name.

**macOS system Python links against LibreSSL 2.8.3** and intermittently drops
the TLS connection to Salesforce with `EOF occurred in violation of protocol`.
Every request retries with backoff, which absorbs it. This is separate from the
auth problem above; conflating the two cost me an hour.

---

## LLM extraction, evals and MCP

The collector scores postings with rules. Rules cannot read a JD, so the fields
that need reading (function, seniority, people management, work model, salary,
fit) come from an LLM, behind a guard, measured by an eval suite, and the whole
CRM is reachable from Claude through an MCP server.

```
jobs_current.json ─▶ jd_extract.py ──────────▶ extractions/*.json ─▶ sf_load_extractions.py ─▶ Job_Posting__c
  (JD text)          skill + claude -p          ok / blocked            only guard-passed        + Pipeline_Run__c
                     jd_checks.py guard         + cost, latency,
                     retry once with errors       model, prompt hash

evals/jd-extract/cases/*.json ─▶ run_evals.py ─▶ runs/<id>/report.md ─▶ regression gate vs baseline.json
  34 real JDs + labels           code graders + LLM judge (rubric.md)   (exit 1 if must-pass graders drop)

Claude Desktop / Claude Code ◀─ MCP (stdio JSON-RPC) ─▶ mcp_server/job_crm_mcp.py ─▶ Salesforce REST
```

**The prompt is a versioned skill.** `skills/jd-extract/` holds SKILL.md (the
instructions), schema.json (the output contract) and criteria.md (my decision
rules, in one place). Every CRM value records the model, skill version and a hash
of the prompt in `Extraction_Model__c`, so any value can be traced to the prompt
that wrote it.

**No API key.** The model runs through Claude Code in headless mode
(`claude -p --json-schema ... --tools ""`) on the subscription that is already
logged in. `--tools ""` means the model can read the JD and answer, nothing else.

**The guard runs on every extraction, in production.** `jd_checks.py` checks the
schema, that every salary number appears in the JD, that evidence quotes are
verbatim, that fields agree with each other, and the pay rule in code rather
than trusting the model's arithmetic. A failure goes back to the model once with
the errors. A second failure is saved as blocked and never reaches Salesforce.

**Evals decide changes, including which model runs.** 34 real JDs with labels,
3 trials each. Code graders for fields with one right answer; an LLM judge,
blind to the labels, for the written reasoning. The first runs found label
bugs, a guard that was rejecting correct answers 30% of the time, and a habit of
inventing company descriptions. They also showed Haiku beating Sonnet on this
task at about a twelfth of the cost, so Haiku is the default.
See `evals/jd-extract/RESULTS.md`.

**MCP server.** Nine tools: search and read postings, applications and follow-ups,
upcoming interviews, pipeline run health, the current eval baseline, plus two
narrow writes (set a decision, which fires the Apply Flow; log an interview).
Standard library only, because the system Python is 3.9 and the MCP SDK needs
3.10. Read tools carry `readOnlyHint`; nothing can delete.

```bash
bash setup_jd_ai.sh                                   # tests, smoke eval, extract, load, MCP
python3 jd_extract.py --top 50                        # extract more postings
python3 sf_load_extractions.py                        # write guarded results
python3 evals/jd-extract/run_evals.py --trials 3 --judge   # full eval, gated on the baseline
python3 evals/jd-extract/run_evals.py --replay evals/jd-extract/runs/<id>   # regrade, no LLM calls
bash install_mcp.sh                                   # register with Claude Desktop and Claude Code
```

---

## Not done yet

- The eval set is 34 cases. Enough to gate the must-pass graders, not enough to
  separate two prompts a few points apart.
- Extraction runs by hand, not yet inside the daily schedule.
- Company research covers 27 of 128 companies and is two months old.

---

## Layout

```
force-app/main/default/
  objects/            Account, Opportunity, Job_Posting__c, Pipeline_Run__c
  permissionsets/     Job_Search_CRM — FLS for every custom field
  standardValueSets/  OpportunityStage, replaced with job-search stages
  tabs/ applications/ UI, built in Setup and retrieved into source

sf_load_postings.py      job-scout CSV → Account + Job_Posting__c
sf_load_applications.py  applications.csv → Opportunity
sf_load_profiles.py      company research + job evals → Account, Job_Posting__c
sf_load_manual_jd.py     a posting entered by hand, with its JD text
skills/jd-extract/       SKILL.md, schema.json, criteria.md: the prompt as a versioned skill
jd_extract.py            JD -> structured fields via claude -p, guarded, with retry
jd_checks.py             the guard: schema, grounding, verbatim evidence, rules
sf_load_extractions.py   guarded extractions -> Job_Posting__c
evals/jd-extract/        cases, graders, judge rubric, runs, baseline, RESULTS.md
mcp_server/              job_crm_mcp.py, the MCP server
tests/                   guard and MCP tests, no network
setup_jd_ai.sh           one-time setup for the above
install_mcp.sh           register the MCP server with Claude Desktop / Code
setup.sh                 deploy, assign the permission set, verify
sf_sync_email.py         Gmail headers -> Activities, follow-up flags and reminder email
sf_watchdog.py           morning check that every job wrote a successful Pipeline_Run__c
sf_selftest_flows.py     exercises the Apply and Interview Outcome Flows end to end
job-scout/               the collector that feeds the CRM (company master, ATS detection, daily fetch)
```

The auth and HTTP layer lives once, in `sf_load_postings.py`; the other loaders
import it.

## Running it

```bash
bash setup.sh                       # deploy metadata, assign permission set, verify
python3 sf_load_postings.py         # companies and postings
python3 sf_load_applications.py     # applications
python3 sf_load_profiles.py         # company research
python3 sf_load_manual_jd.py        # hand-entered postings
```

Each takes `--dry-run`. `sf_load_postings.py` takes `--limit N` to load only the
highest-scoring N postings, which is how I test changes without touching the
full set.

Built with heavy AI assistance, which is the point rather than a caveat: the
decisions above are mine, the keystrokes mostly were not.

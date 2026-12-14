#!/usr/bin/env python3
"""Re-apply manual ATS settings that detect_ats may have overwritten."""
from __future__ import annotations
import csv, datetime, pathlib

BASE = pathlib.Path(__file__).resolve().parent
MP = BASE / "data" / "companies_master.csv"
OV = BASE / "data" / "manual_overrides.csv"

ov = {r["company"].strip().lower(): r for r in csv.DictReader(open(OV, encoding="utf-8-sig"))}
rows = list(csv.DictReader(open(MP, encoding="utf-8-sig")))
hdr = list(rows[0].keys())
today = datetime.date.today().isoformat()

changed = 0
for r in rows:
    o = ov.get(r["company"].strip().lower())
    if not o:
        continue
    if (r.get("ats"), r.get("ats_slug"), r.get("ats_status")) == (o["ats"], o["ats_slug"], "found_manual"):
        print(f"  ok      {r['company']} -> {o['ats']}:{o['ats_slug']}")
        continue
    r["ats"], r["ats_slug"] = o["ats"], o["ats_slug"]
    r["ats_status"], r["ats_checked_at"] = "found_manual", today
    print(f"  restored {r['company']} -> {o['ats']}:{o['ats_slug']}")
    changed += 1

if changed:
    with open(MP, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=hdr); w.writeheader(); w.writerows(rows)
print(f"changed: {changed}")

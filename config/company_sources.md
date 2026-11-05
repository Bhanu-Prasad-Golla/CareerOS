# Target companies and research organisations: how each is covered

Checked on 2026-11-03. Rule: only documented APIs, feeds the company publishes, or
the Bundesagentur. If robots.txt forbids a feed, or none exists, the company is
covered by the **manual inbox** (`private/job_inbox/`).

| Company | Automated source (live-verified) | Notes |
|---|---|---|
| Bosch | SmartRecruiters `BoschGroup` (4,992 postings) + Bundesagentur "Robert Bosch GmbH" | |
| ETAS | Inside SmartRecruiters `BoschGroup` (52 postings matched "ETAS") | Not on the Bundesagentur as "ETAS GmbH" |
| Continental | SmartRecruiters `Continental` (564 postings) + Bundesagentur "Continental AG" | |
| ZF | Bundesagentur "ZF Friedrichshafen AG" | jobs.zf.com robots.txt forbids its RSS feed |
| Infineon | Bundesagentur "Infineon Technologies AG" | |
| Siemens | Bundesagentur "Siemens AG" | |
| Mercedes-Benz | Bundesagentur "Mercedes-Benz Group AG" | |
| BMW | Bundesagentur "BMW AG" | |
| Porsche | Bundesagentur "Dr. Ing. h.c.F. Porsche Aktiengesellschaft" | |
| Airbus | Bundesagentur "Airbus Defence and Space GmbH", "Airbus Operations GmbH Werk Bremen" | |
| Rohde & Schwarz | Bundesagentur "Rohde & Schwarz GmbH & Co. KG" | |
| Volkswagen | **manual** | jobs.volkswagen-group.com robots.txt forbids its RSS feed; not found on the Bundesagentur |
| CARIAD | **manual** | Listed on jobs.volkswagen-group.com/cariad; no usable feed |
| HELLA / FORVIA | **manual** | HELLA uses Cornerstone (hella.csod.com), no public feed |
| Vector Informatik | **manual** | Own site jobs.vector.com, no feed or API found |
| dSPACE | **manual** | No official feed or API found |
| Fraunhofer | Bundesagentur "Fraunhofer-Gesellschaft e.V. Zentrale München" | jobs.fraunhofer.de robots.txt forbids /services/ (feeds) |
| University portals, Stellenwerk | Bundesagentur city searches (Bremen, Bremerhaven, Hamburg, Hannover, Berlin, München, Stuttgart, Aachen, Karlsruhe) + **manual** | No official feeds found; Stellenwerk robots.txt not readable, so treated as disallowed |

Adzuna: terms reviewed (personal job search permitted, attribution required, data
must be removed on termination). Connector prepared, **disabled, no key configured**.

# CareerOS — CV Tailoring, Senior Recruiter Review and Clean Layout

**Purpose:** Standing specification for every future CareerOS CV and cover letter. This Markdown file is a policy specification; CareerOS will enforce it only after its Python modules have been updated to read/apply these rules.

## 1. Verified information only
- Treat the approved Master CV and user-confirmed career facts as the only sources of personal qualifications and accomplishments.
- Never invent skills, dates, job titles, projects, individual contributions, statistics, achievements, certifications or results.
- Do not mix another person's engineering experience or projects into this candidate's profile.
- Keep missing mandatory skills visible in the internal evaluation; do not claim them in the application.
- Keep personal documents, generated files, and credentials in locally excluded private directories.

## 2. Analyze each job description independently
Extract the employer, exact role, location, mandatory and optional qualifications, technologies, responsibilities, language/eligibility requirements and application reference. Match each requirement to specific verified facts. Reuse only the *visual format*, not the MEMS-specific wording, from the user's reviewed Bosch CV and cover letter.

## 3. Tailor CV content
**Reference structure:** Summary → Skills → Professional Experience → Projects → Education → Additional Information.
- Summary: 2–3 concise sentences emphasizing demonstrable fit with the target vacancy.
- Skills: include the relevant verified technologies only; avoid stuffing all known tools into the section.
- Experience: tailor bullets for TATA ELXSI, Nucleonix and other verified roles to the target JD. Use around 3–4 evidence-supported bullets per relevant position, when available. Favor **Action + Technical Method/Tool + Verified Outcome or Purpose**. Do not fabricate impact percentages or metrics. Preserve verified titles, employers and dates.
- Projects: rank *all verified* candidate projects by relevance, individual contribution, evidence quality and JD fit. Choose typically 2–3 of the strongest, maximum 4 only where clearly warranted and readable. Never fill space with unrelated projects. Distinguish individual contributions from team achievements.
- Remove lower-priority content rather than squeezing text to fit.

## 4. Simple, clean, spacious layout — mandatory
- A4, English, professional German-style CV, ideally 1 page if appropriate, at most 2 pages.
- Readable single-column layout, predictable headings and text extraction/reading order; no complex tables, decorative icons or keyword clouds.
- Approximately 10.5–11 pt body and 12–13 pt section headings; balanced 18–22 mm margins when practical.
- Comfortable white space between sections and roles, consistent line spacing, indentation and alignment.
- Aim for 1–2 lines per bullet; avoid dense paragraphs and skills blocks.
- Mostly black text with restrained dark-blue accents if desired.
- No clipping, overlapping text, tiny fonts, excess compression, orphaned headings or awkward wraps.
- Ensure a recruiter can identify the top job-relevant qualifications in a 10–15-second scan.
- **Never prioritize quantity over readability.** When congested, remove less-relevant content first.

## 5. Human-sounding one-page cover letter
Use the user's reviewed Bosch cover-letter layout as a design/tone reference. Write a new role- and employer-specific letter with: (1) credible opening, (2) relevant professional evidence, (3) one or two matching projects, (4) clear potential contribution and (5) brief close and verified availability if relevant. Avoid clichés, generic praise and repeating the CV line by line. Do not list missing optional technologies unnecessarily. Do not invent company research.

## 6. Senior recruiter and ATS review, then rewrite
Perform an independent second pass as a senior technical recruiter hiring for the target position. Assess mandatory requirements, technical evidence, relevant project selection, readable experience bullets, ATS text extraction, keywords used naturally, truthful seniority, language, spelling, layout, CV-letter consistency and human tone. Explain likely shortlist strengths and real reasons for concern. Give a 0–100 alignment estimate only if based on an explicit consistent scoring rubric; label it **an internal heuristic, not an employer ATS score**. Revise both documents after the assessment; recheck every claim against approved fact IDs.

## 7. Deliverables and approval safeguards
For each eligible vacancy: tailored CV PDF, cover letter PDF where useful, requirement-to-fact evidence mapping, recruiter/ATS review report, and layout/quality checklist. Store application documents and evidence in the private local generated folder; version rather than overwrite. Leave submission pending review and keep the existing explicit authorization and confirmed-submission checks. Do not modify already-submitted applications.

## 8. Implementation without paid APIs
Reuse existing CareerOS Python code in `careerpilot/cv/content.py`, `careerpilot/cv/prepare.py`, `careerpilot/cv/pdf.py`, matching, SQLite and ReportLab. The development task is to turn these instructions into tested logic (project ranking, experience selection, evidence traceability, checks for overflow/spacing, and review output). Merely saving this Markdown file does **not** make the app interpret natural-language prompts. Do not require paid APIs, silently initiate subscriptions or assume ChatGPT Plus includes programmatic API access. If no free local AI is available, use deterministic evidence-based drafting and transparently flag review steps that require human judgment.

**Final principle:** The best application is relevant, credible, human, easy to scan, and visually uncluttered—not merely keyword-dense.

## 9. MANDATORY 3-Step Recruiter Review (user's exact rule — enforced in code)
Order per application: verify vacancy open → duplicate check → JD analysis → retrieve Master CV / verified facts → initial draft (saved as `review_spec_initial.json`) → **Steps 1–3** → revise → render & inspect PDFs → final checks → versioned save + report → approval workflow.

1. **Step1_Senior_Recruiter_Review** — "Act as a senior recruiter for this exact company. Analyze my resume against this job description and give me a match score out of 100, the top 5 missing keywords, and the 3 red flags a hiring manager would spot in under 10 seconds." Each keyword is `wording_only` (fact-backed, cite sources) or `not_possessed` (never claimed).
2. **Step2_XYZ_Rewrite** — "Rewrite my experience section to naturally include those keywords and remove the red flags. Use the Google XYZ formula: Accomplish X as measured by Y by doing Z." Y only with verified source; never invented.
3. **Step3_ATS_Hiring_Manager_Review** — "Now act as an ATS filter and a hiring manager reading 200 resumes in one sitting. Scan my new resume and tell me which sections would get skipped, then rewrite them so they actually stop the scroll."

CV section order: Name → Job-specific Role (exact vacancy title) → Professional Summary → Technical Skills → Professional Experience → Projects → Education → Additional Information. Max 2 pages.

Enforcement: `careerpilot/cv/recruiter_review.py` validates the spec's `three_step_review` block during `render-reviewed`; without a pass the application stays `draft` and `approve` refuses. Report: `Three_Step_Review.md` + `three_step_review.json` in the application folder. Score is an internal heuristic, never an employer ATS score.

CareerOS: no read-only CareerOS export/sync exists in this project yet. CareerOS facts can only enter via an exported JSON through `careerpilot import-facts` (duplicate/conflict review by the user). Bachelor subjects = coursework, not professional expertise; pick 3–5 relevant ones.

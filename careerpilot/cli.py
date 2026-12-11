"""Command-line interface.

    python -m careerpilot init          Create folders and the database
    python -m careerpilot status        Show setup status
    python -m careerpilot register-cv   Register your approved Master CV
"""

from __future__ import annotations

import argparse
from pathlib import Path

from careerpilot import __version__
from careerpilot.config import Settings, ensure_directories, load_settings
from careerpilot.database import connect, get_schema_version, init_db
from careerpilot.profile.facts import (
    FactError,
    fact_summary,
    import_facts,
    list_facts,
    load_facts_file,
)
from careerpilot.profile.master_cv import (
    ALLOWED_EXTENSIONS,
    find_master_cv_files,
    get_approved_master_cv,
    register_master_cv,
)


def cmd_init(settings: Settings, _args) -> int:
    ensure_directories(settings)
    init_db(settings.db_path)
    print(f"Database ready:     {settings.db_path}")
    print(f"Master CV folder:   {settings.master_cv_dir}")
    print(f"Generated docs:     {settings.generated_dir}")
    print("Next: copy your approved Master CV into the Master CV folder, then run")
    print("      python -m careerpilot register-cv")
    return 0


def cmd_status(settings: Settings, _args) -> int:
    print(f"CareerPilot AI v{__version__}")
    if not settings.db_path.exists():
        print("Database:   NOT CREATED - run: python -m careerpilot init")
        return 1
    init_db(settings.db_path)  # applies any pending schema upgrade
    conn = connect(settings.db_path)
    try:
        print(f"Database:   {settings.db_path} (schema v{get_schema_version(conn)})")
        files = find_master_cv_files(settings.master_cv_dir)
        print(f"CV files in Master CV folder: {len(files)}")
        approved = get_approved_master_cv(conn)
        if approved:
            print(f"Approved Master CV: {approved['file_name']} (registered {approved['registered_at']})")
        else:
            print("Approved Master CV: none registered yet")
        s = fact_summary(conn)
        print(f"Career facts: {s['total']} (master_cv: {s['master_cv']}, "
              f"user_confirmed: {s['user_confirmed']}, private: {s['private']})")
        open_q = conn.execute(
            "SELECT COUNT(*) FROM open_questions WHERE status = 'open'"
        ).fetchone()[0]
        print(f"Open questions for you: {open_q}")
    finally:
        conn.close()
    return 0


def cmd_register_cv(settings: Settings, args) -> int:
    if not settings.db_path.exists():
        print("Database not created yet - run: python -m careerpilot init")
        return 1
    if args.file:
        path = Path(args.file)
        if not path.is_absolute():
            path = settings.master_cv_dir / path
        if not path.is_file():
            print(f"File not found: {path}")
            return 1
    else:
        files = find_master_cv_files(settings.master_cv_dir)
        if not files:
            exts = ", ".join(sorted(ALLOWED_EXTENSIONS))
            print(f"No CV found in {settings.master_cv_dir} (allowed types: {exts})")
            return 1
        if len(files) > 1:
            print("Several CV files found. Choose one with --file <name>:")
            for f in files:
                print(f"  {f.name}")
            return 1
        path = files[0]

    if path.resolve().parent != settings.master_cv_dir.resolve():
        print(f"Please keep the Master CV inside {settings.master_cv_dir} so it stays private.")
        return 1

    if not args.yes:
        answer = input(f"Is '{path.name}' your approved Master CV? [y/N] ").strip().lower()
        if answer not in ("y", "yes"):
            print("Not registered.")
            return 1

    conn = connect(settings.db_path)
    try:
        cv_id = register_master_cv(conn, path, approved=True)
    finally:
        conn.close()
    print(f"Registered '{path.name}' as approved Master CV (id {cv_id}).")
    return 0


def _open_db(settings: Settings):
    if not settings.db_path.exists():
        print("Database not created yet - run: python -m careerpilot init")
        return None
    init_db(settings.db_path)  # applies any pending schema upgrade
    return connect(settings.db_path)


def cmd_import_facts(settings: Settings, args) -> int:
    path = Path(args.file)
    if not path.is_absolute():
        path = settings.project_root / path
    if not path.is_file():
        print(f"File not found: {path}")
        return 1
    conn = _open_db(settings)
    if conn is None:
        return 1
    try:
        facts = load_facts_file(path)
        if not args.yes:
            answer = input(f"Save {len(facts)} facts as approved? [y/N] ").strip().lower()
            if answer not in ("y", "yes"):
                print("Nothing saved.")
                return 1
        inserted, unchanged = import_facts(conn, facts)
    except (FactError, ValueError) as exc:
        print(f"Import failed, nothing saved: {exc}")
        return 1
    finally:
        conn.close()
    print(f"Saved {inserted} new facts ({unchanged} already present).")
    return 0


def cmd_facts(settings: Settings, args) -> int:
    conn = _open_db(settings)
    if conn is None:
        return 1
    try:
        rows = list_facts(conn, include_private=not args.public_only)
        for r in rows:
            flags = r["source"] + (", PRIVATE" if r["is_private"] else "")
            heading = f" [{r['heading']}]" if r["heading"] else ""
            print(f"{r['fact_key']} | {r['category']}{heading} | {flags}\n    {r['content']}")
        s = fact_summary(conn)
        print(f"\nTotal: {s['total']} | master_cv: {s['master_cv']} | "
              f"user_confirmed: {s['user_confirmed']} | private: {s['private']}")
    finally:
        conn.close()
    return 0


def cmd_questions(settings: Settings, args) -> int:
    conn = _open_db(settings)
    if conn is None:
        return 1
    try:
        sql = "SELECT id, question, context, status FROM open_questions"
        if not args.all:
            sql += " WHERE status = 'open'"
        rows = conn.execute(sql + " ORDER BY id").fetchall()
    finally:
        conn.close()
    for r in rows:
        print(f"Q{r['id']} [{r['status']}] ({r['context']})\n    {r['question']}")
    print(f"\n{len(rows)} question(s) shown.")
    return 0


# ---------------------------------------------------------------- Phase 2: jobs
def cmd_careers_find(settings: Settings, args) -> int:
    """Find the official careers page / job feed of every company in the target list."""
    import csv
    import json
    from careerpilot.jobs.careers_finder import (PoliteFetcher, load_results, run_finder,
                                                 save_results, seed_to_record, summary)
    from careerpilot.jobs.discovery import FOUND_SOURCES_FILE

    targets = settings.private_dir / "company_targets"
    csv_path = Path(args.csv) if args.csv else next(iter(sorted(targets.glob("*.csv"))), None)
    if csv_path is None or not csv_path.is_file():
        print(f"Company list not found (looked in {targets}). Use --csv FILE.")
        return 1
    with open(csv_path, encoding="utf-8-sig", newline="") as fh:
        names = [r["company_name"].strip() for r in csv.DictReader(fh) if r.get("company_name")]
    if args.only:
        wanted = [o.lower() for o in args.only]
        names = [n for n in names if any(w in n.lower() for w in wanted)]
    out_path = settings.project_root / FOUND_SOURCES_FILE
    # verified seeds are taken as given (no crawling)
    results = load_results(out_path)
    for seed_file in sorted(targets.glob("verified_source_seeds_*.json")):
        for seed in json.loads(seed_file.read_text(encoding="utf-8")):
            rec = seed_to_record(seed)
            if rec and (args.refresh or rec["name"] not in results):
                results[rec["name"]] = rec
    save_results(out_path, results)
    done_names = [n for n in names if n not in results or args.refresh] if not args.refresh else names
    print(f"{len(names)} companies in {csv_path.name}; checking {len(done_names)} "
          f"(others were checked recently or come from the verified seeds file).")
    fetcher = args._fetcher or PoliteFetcher(min_interval=1.5)
    results = run_finder(names, out_path, fetcher=fetcher, workers=args.workers,
                         refresh=args.refresh, limit=args.limit,
                         progress=lambda d, t: print(f"  {d}/{t} checked", flush=True))
    print("\nResult:", ", ".join(f"{k} {v}" for k, v in summary(results).items()))
    usable = [r for r in results.values() if r["confidence"] == "verified"]
    print(f"{len(usable)} companies now have a verified job source; `search` reads them automatically.")
    print(f"Saved: {out_path}")
    return 0


def cmd_search(settings: Settings, args) -> int:
    from careerpilot.jobs.connectors.http import HttpClient
    from careerpilot.jobs.discovery import load_search_config, run_discovery, with_found_sources

    if not settings.search_config.is_file():
        print(f"Search configuration not found: {settings.search_config}")
        return 1
    config = load_search_config(settings.search_config)
    conn = _open_db(settings)
    if conn is None:
        return 1
    try:
        http = args._http or HttpClient(
            cache_dir=None if args.no_cache else settings.data_dir / "cache",
            cache_ttl=float(config.get("cache_hours", 6)) * 3600)
        # Show saved evidence immediately; these are not newly verified vacancies.
        _print_search_matches(conn, label="SAVED MATCHES (not freshly verified)", limit=args.limit)
        config = with_found_sources(config, settings.project_root)
        names = args.source or [n for n, c in config.get("sources", {}).items() if c.get("enabled")]
        # Stable precedence: local imports, compact employer feeds, expensive searches.
        order = {n: i for i, n in enumerate(("manual", "alerts", "links", "greenhouse",
                                             "personio", "smartrecruiters", "bundesagentur",
                                             "jsonld", "workday"))}
        names = sorted(dict.fromkeys(names), key=lambda n: order.get(n, 50))
        overrides = {}
        if not args.full:
            overrides = {n: {"max_seconds": 90} for n in names
                         if n in ("greenhouse", "personio", "smartrecruiters", "bundesagentur", "workday")}
            if "bundesagentur" in overrides:
                overrides["bundesagentur"].update(generated_query_budget=10, max_searches=40)
            print("QUICK SEARCH: limited source sweep; search --full checks the broader plan. "
                  "Time budgets are soft: an in-flight request/retry can finish afterward.", flush=True)
        else:
            print("FULL SEARCH: broader configured sweep; slow sources may take several minutes.", flush=True)
        def show_source(report, ids):
            state = (f"ERROR: {report.error}" if report.error else
                     f"{report.fetched} fetched, {report.new} new, {report.duplicates} existing")
            print(f"[{report.source}] {state} ({report.seconds:.1f}s)", flush=True)
            if report.note:
                print(f"  PARTIAL: {report.note}", flush=True)
            if ids:
                _print_search_matches(conn, ids, label=f"MATCHES FROM {report.source}", limit=args.limit)
        reports, touched = run_discovery(conn, config, http, settings.project_root,
                                         only=names, overrides=overrides, on_source=show_source)
    finally:
        conn.close()
    if not reports:
        print("No sources enabled. Enable sources in config/search.toml.")
        return 1
    failed = False
    for r in reports:
        if r.skipped:
            print(f"{r.source:16} SKIPPED: {r.skipped}")
        elif r.error:
            failed = True
            print(f"{r.source:16} ERROR: {r.error}")
        else:
            extra = f", {r.outside_europe} outside Europe skipped" if r.outside_europe else ""
            print(f"{r.source:16} fetched {r.fetched}, relevant {r.relevant}, new {r.new}, "
                  f"duplicates {r.duplicates}{extra}")
        if r.note:
            print(f"  PARTIAL: {r.note}")
    print(f"Scored {len(set(touched))} job(s). Full saved list: python -m careerpilot shortlist")
    return 1 if failed and not touched else 0


def _print_search_matches(conn, ids=None, *, label: str, limit: int = 10) -> None:
    """Display saved/scored evidence, without asserting current employer availability."""
    from careerpilot.jobs.ranking import rank_rows
    sql = ("SELECT j.*, m.score, m.details, m.category FROM jobs j "
           "JOIN job_matches m ON m.job_id=j.id WHERE m.category IN ('A','B','C') "
           "AND j.job_type IN ('internship','master_thesis','werkstudent') "
           "AND NOT EXISTS (SELECT 1 FROM applications a WHERE a.job_id=j.id "
           "AND a.status='submitted')")
    params = []
    if ids is not None:
        params = sorted(set(ids))
        if not params:
            return
        sql += " AND j.id IN (" + ",".join("?" for _ in params) + ")"
    all_ranked = rank_rows(conn.execute(sql, params).fetchall())
    eligible = [x for x in all_ranked if x.fresh.age_max_h is not None
                and 0 <= x.fresh.age_max_h <= 30 * 24
                and (x.deadline_days is None or x.deadline_days >= 0)]
    recent = [x for x in eligible if x.fresh.age_max_h <= 7 * 24]
    ranked = recent or eligible
    window = "0-7 days" if recent else "8-30 days fallback"
    print(f"\n{label}: {len(ranked)} preliminary dated matches ({window})", flush=True)
    omitted = len(all_ranked) - len(ranked)
    if omitted:
        print(f"  {omitted} other saved records outside this preview; "
              "older/unknown dates remain available in shortlist.", flush=True)
    for x in ranked[:max(1, limit)]:
        r = x.row
        print(f"  {r['id']:>5} {r['category']} {r['score']:>3} {r['job_type']:13} "
              f"{_short(r['title'], 58)} | {_short(r['company'], 28)} | "
              f"published {r['posted_at'] or 'unknown'} | {r['record_status']}", flush=True)
    if ranked:
        print("  Preliminary matches: confirm full requirements, current posting and "
              "application destination before preparing an application.", flush=True)


def _short(text: str | None, width: int) -> str:
    text = (text or "-").replace("\n", " ")
    return text if len(text) <= width else text[: width - 3] + "..."


def cmd_shortlist(settings: Settings, args) -> int:
    import json

    from careerpilot.matching.profile import facts_hash

    conn = _open_db(settings)
    if conn is None:
        return 1
    try:
        current = facts_hash(conn)
        sql = ("SELECT j.*, m.score, m.details, m.facts_hash, m.category FROM jobs j "
               "JOIN job_matches m ON m.job_id = j.id WHERE m.score >= ?")
        params: list = [args.min_score]
        if args.type:
            sql += " AND j.job_type = ?"
            params.append(args.type)
        if args.country:
            sql += " AND j.country = ?"
            params.append(args.country.upper())
        all_rows = conn.execute(sql + " ORDER BY m.score DESC, j.posted_at DESC",
                                params).fetchall()
    finally:
        conn.close()

    def lang_status(r):
        return json.loads(r["details"]).get("language", {}).get("status", "ok")

    from careerpilot.jobs.ranking import rank_rows

    if args.new_24h:
        all_rows = [x.row for x in rank_rows(all_rows) if x.fresh.priority == "P1"]

    def ordered(rows):   # category > job type > score + freshness + deadline (ranking.py)
        return [x.row for x in rank_rows(rows)]

    if args.show_language_mismatch:
        rows = [r for r in all_rows if lang_status(r) == "fluent_german_mandatory"]
        sections = [("LANGUAGE MISMATCH - fluent German explicitly mandatory (category D)",
                     ordered(rows)[: args.limit])]
    else:
        wanted = args.category or ["A", "B", "C"]
        sections = []
        for cat in wanted:
            rows = ordered([r for r in all_rows if (r["category"] or "C") == cat])
            sections.append((f"CATEGORY {cat} - {CATEGORY_NAMES[cat]} ({len(rows)} jobs)",
                             rows[: args.limit]))
    hidden_d = sum(1 for r in all_rows if r["category"] == "D")

    if not any(rows for _, rows in sections):
        print("No scored jobs match. Run: python -m careerpilot search")
    stale = False
    for title, rows in sections:
        if not rows:
            continue
        print(f"\n{title}")
        print(f"{'#':>3} {'Score':>5} {'ID':>5}  {'Type':13} {'Title':40} {'Company':20} "
              f"{'Discipline':24} {'German':7} {'Record':10} Missing")
        for i, r in enumerate(rows, 1):
            d = json.loads(r["details"])
            mark = "*" if r["facts_hash"] != current else " "
            stale |= mark == "*"
            german = _LANG_LABEL.get(d.get("language", {}).get("status", "ok"), "?")
            disc = (d.get("disciplines") or ["-"])[0]
            print(f"{i:>3} {r['score']:>4}{mark} {r['id']:>5}  {r['job_type']:13} "
                  f"{_short(r['title'], 40):40} {_short(r['company'], 20):20} "
                  f"{_short(disc, 24):24} {german:7} {(r['record_status'] or '?'):10} "
                  f"{len(d.get('missing_mandatory', [])):>7}")
    if stale:
        print("* scored with older facts - run: python -m careerpilot rescore")
    print("\nCategory is decided by rules (mandatory skills, education, language, eligibility);"
          " the score only ranks jobs inside a category.")
    print("German: ok = no requirement above B1 | DE-text = posting in German | B2 = good "
          "German | C1+ = fluent required | C1+MUST = mandatory")
    print("Missing = mandatory skills not in your verified facts | Details: job <ID>")
    if hidden_d and not args.category and not args.show_language_mismatch:
        print(f"\n{hidden_d} job(s) in category D (unsuitable) are hidden. "
              "Show them: python -m careerpilot shortlist --category D")
    return 0


CATEGORY_NAMES = {"A": "Strong match", "B": "Good match", "C": "Stretch opportunity",
                  "D": "Unsuitable"}


_LANG_LABEL = {"ok": "ok", "posting_in_german": "DE-text", "good_german": "B2",
               "fluent_german": "C1+", "fluent_german_mandatory": "C1+MUST"}


def cmd_job(settings: Settings, args) -> int:
    import json

    conn = _open_db(settings)
    if conn is None:
        return 1
    try:
        job = conn.execute("SELECT * FROM jobs WHERE id = ?", (args.id,)).fetchone()
        match = conn.execute("SELECT * FROM job_matches WHERE job_id = ?", (args.id,)).fetchone()
        sightings = conn.execute("SELECT source, url, first_seen, last_seen FROM job_sightings "
                                 "WHERE job_id = ? ORDER BY first_seen", (args.id,)).fetchall()
    finally:
        conn.close()
    if job is None:
        print(f"No job with ID {args.id}")
        return 1
    print(f"{job['title']}\n{job['company']} | {job['location'] or '-'} ({job['country'] or '?'})")
    print(f"Type: {job['job_type']} | Employment: {job['employment_type'] or '-'} | "
          f"Posted: {job['posted_at'] or '-'} | Deadline: {job['deadline'] or '-'}")
    from careerpilot.jobs.freshness import freshness, sqlite_utc_to_iso, to_berlin
    fresh = freshness(job["posted_at"], job["posted_precision"])
    print(f"Record: {job['record_status'] or '?'}"
          + (f" ({job['record_note']})" if job["record_note"] else ""))
    print("Dates (Europe/Berlin):")
    print(f"  Original publication: {to_berlin(job['posted_at'], job['posted_precision'])}"
          f"  [{job['date_source'] or 'no source evidence'}]")
    print(f"  Freshness: {fresh.priority} | age {fresh.label}"
          + (f" | {fresh.note}" if fresh.note else ""))
    if job["republished_at"]:
        print(f"  Re-published: {to_berlin(job['republished_at'])} (does NOT count as new)")
    if job["source_updated_at"]:
        print(f"  Updated at source: {to_berlin(job['source_updated_at'])} "
              "(does NOT count as new)")
    print(f"  Discovered by CareerPilot: {to_berlin(sqlite_utc_to_iso(job['discovered_at']))}")
    print(f"URL: {job['url'] or '-'}\nApply: {job['apply_url'] or job['url'] or '-'}")
    print("Sources:")
    for s in sightings:
        print(f"  - {s['source']}: {s['url'] or '(no URL)'} | discovered {s['first_seen']} "
              f"| last seen {s['last_seen']}")
        if s["source"] == "adzuna":
            from careerpilot.jobs.connectors.adzuna import ATTRIBUTION
            site = ATTRIBUTION.get((job["country"] or "de").lower(), "https://www.adzuna.de")
            print(f"    Job listing via Adzuna - {site}")
    if match is None:
        print("\nNot scored yet - run: python -m careerpilot rescore")
        return 0
    d = json.loads(match["details"])
    cat = d.get("category", "?")
    print(f"\nCATEGORY {cat} - {CATEGORY_NAMES.get(cat, '?')}")
    for reason in d.get("category_reasons", []):
        print(f"  - {reason}")
    print(f"Disciplines: {', '.join(d.get('disciplines') or ['-'])}")
    edu = d.get("education") or {}
    print(f"Education: {edu.get('fit', '?')} - {edu.get('reason', '')}")
    print(f"\nSCORE (ranks within the category): {match['score']}/100")
    for part, p in d["breakdown"].items():
        print(f"  {part:16} {p['points']:>5}/{p['max']:<3} {p['reason']}")
    for p in d["penalties"]:
        print(f"  {'penalty':16} {p['points']:>5}     {p['reason']}")
    print("\nMatched (evidence = your approved fact IDs):")
    for m in d["matched"] or [{"skill": "-", "credit": 0, "evidence": [], "note": ""}]:
        note = f" ({m['note']})" if m["note"] else ""
        kind = f" [{m['kind']}]" if m.get("kind") else ""
        print(f"  + {m['skill']}{note}{kind}  facts: {', '.join(m['evidence'])}")
    print("\nMANDATORY requirements not in your verified facts:")
    for u in d.get("missing_mandatory") or ["-"]:
        print(f"  ? {u}")
    others = [u for u in d["unknown"] if u not in (d.get("missing_mandatory") or [])]
    print("Nice-to-have / task skills not in your verified facts:")
    for u in others or ["-"]:
        print(f"  ? {u}")
    print("(Do not claim any of these without confirming them first.)")
    lang = d.get("language") or {}
    if lang.get("status") in ("fluent_german", "fluent_german_mandatory"):
        print(f"\nLANGUAGE MISMATCH: posting requires {lang['required']} German, "
              f"your verified level is {lang['yours']}.")
        print(f"  Posting says: \"{lang.get('evidence', '')}\"")
        if lang["status"] == "fluent_german_mandatory":
            print("  The requirement is stated as mandatory - hidden from the default shortlist.")
    print("\nFlags to check:")
    for f in d["flags"] or ["-"]:
        print(f"  ! {f}")
    if args.full and job["description"]:
        print(f"\nDESCRIPTION\n{job['description']}")
    return 0


def cmd_rescore(settings: Settings, _args) -> int:
    from careerpilot.jobs.store import update_record_status
    from careerpilot.matching.scorer import score_jobs

    conn = _open_db(settings)
    if conn is None:
        return 1
    try:
        with conn:
            for (job_id,) in conn.execute("SELECT id FROM jobs").fetchall():
                update_record_status(conn, job_id)
        n = score_jobs(conn)
    finally:
        conn.close()
    print(f"Re-scored {n} job(s) with your current approved facts "
          "(record statuses refreshed).")
    return 0


def _top_jobs(conn, n: int, diverse: bool = False) -> list:
    """Best jobs: category A before B before C (D excluded); thesis/internship/Werkstudent
    before full-time; then score. diverse=True picks round-robin across disciplines so the
    list is not dominated by one field."""
    import json

    from careerpilot.jobs.ranking import rank_rows
    rows = conn.execute("SELECT j.*, m.score, m.details, m.category FROM jobs j "
                        "JOIN job_matches m ON m.job_id = j.id WHERE m.category IN "
                        "('A', 'B', 'C')").fetchall()
    ranked = rank_rows(rows)                      # category > type > score+freshness
    order = {x.row["id"]: i for i, x in enumerate(ranked)}
    rows = [x.row for x in ranked]
    if not diverse:
        return rows[:n]
    buckets: dict[str, list] = {}
    for r in rows:
        disc = (json.loads(r["details"]).get("disciplines") or ["Other"])[0]
        buckets.setdefault(disc, []).append(r)
    # round-robin within each category, so an A job is never pushed below a B job
    out: list = []
    groups = [(cat, ft) for cat in ("A", "B", "C") for ft in (False, True)]
    for cat, ft in groups:          # priority types before full-time inside each category
        queues = [[r for r in b if r["category"] == cat and
                   (r["job_type"] == "full_time") == ft] for b in buckets.values()]
        queues = sorted((q for q in queues if q), key=lambda q: order[q[0]["id"]])
        while queues and len(out) < n:
            for q in list(queues):
                if len(out) >= n:
                    break
                out.append(q.pop(0))
                if not q:
                    queues.remove(q)
    return out


def cmd_sources(settings: Settings, args) -> int:
    from careerpilot.jobs.discovery import enabled_sources, load_search_config
    from careerpilot.jobs.sources import SOURCES, classify, jobs_per_source, last_runs

    config = load_search_config(settings.search_config) if settings.search_config.is_file() \
        else {}
    conn = _open_db(settings)
    if conn is None:
        return 1
    try:
        ok, last = last_runs(conn)
        enabled = set(enabled_sources(config))
        rows = []
        for info in SOURCES:
            category = classify(info, enabled, ok)
            run_ok = ok.get(info.connector or "")
            run_last = last.get(info.connector or "")
            error = run_last["error"] if run_last is not None and not run_last["ok"] else ""
            rows.append((info, category, run_ok, error, jobs_per_source(conn, info)))
        imports = {name: ok.get(name) for name in ("alerts", "links", "manual")}
        top = _top_jobs(conn, args.top, diverse=True)
        total_jobs = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    finally:
        conn.close()

    print("SOURCE COVERAGE REPORT")
    print(f"{'Source':52} {'Category':36} {'Last successful sync':20} {'Jobs':>5}")
    for info, category, run_ok, error, n in rows:
        sync = run_ok["finished_at"] if run_ok is not None else "-"
        print(f"{_short(info.name, 52):52} {category:36} {sync:20} {n:>5}")
        if error:
            print(f"{'':52} last run FAILED: {_short(error, 80)}")
    counts: dict[str, int] = {}
    for _, category, *_ in rows:
        counts[category] = counts.get(category, 0) + 1
    print(f"\nTotal configured sources: {len(rows)}")
    for category in ("live (verified)", "connector built, not yet verified",
                     "connector built, disabled", "alerts / manual import",
                     "requires authorization", "unsupported"):
        print(f"  {category:36} {counts.get(category, 0)}")
    print("Import routes (alert emails / links / manual text), last processed: " + ", ".join(
        f"{k} {v['finished_at'] if v is not None else 'never'}" for k, v in imports.items()))
    print(f"Unique jobs in database: {total_jobs}")

    import json
    print(f"\nTOP {len(top)} SUITABLE OPPORTUNITIES (category A > B > C, spread across "
          "disciplines; thesis / internship / Werkstudent first)")
    print(f"{'#':>3} Cat {'Score':>5}  {'Type':13} {'Title':46} {'Company':22} "
          f"{'Discipline':26} {'Record':10} ID")
    for i, r in enumerate(top, 1):
        disc = (json.loads(r["details"]).get("disciplines") or ["-"])[0]
        print(f"{i:>3}  {r['category']}  {r['score']:>5}  {r['job_type']:13} "
              f"{_short(r['title'], 46):46} {_short(r['company'], 22):22} "
              f"{_short(disc, 26):26} {r['record_status'] or '?':10} {r['id']}")
    return 0


def cmd_daily(settings: Settings, args) -> int:
    """One unattended-ready discovery run: all enabled sources, log file, summary.

    Never creates or changes applications. Scheduling is NOT set up automatically.
    """
    from datetime import datetime

    from careerpilot.jobs.connectors.http import HttpClient
    from careerpilot.jobs.discovery import load_search_config, run_discovery

    config = load_search_config(settings.search_config)
    conn = _open_db(settings)
    if conn is None:
        return 1
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    log_dir = settings.data_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    try:
        http = args._http or HttpClient(cache_dir=settings.data_dir / "cache",
                                        cache_ttl=float(config.get("cache_hours", 6)) * 3600)
        reports, touched = run_discovery(conn, config, http, settings.project_root)
        new_ids = []
        lines = [f"CareerPilot daily discovery {stamp}"]
        for r in reports:
            lines.append(f"{r.source:16} " + (f"ERROR: {r.error}" if r.error else
                         f"fetched {r.fetched}, relevant {r.relevant}, new {r.new}, "
                         f"updated {r.duplicates}" + (f"  [PARTIAL: {r.note}]" if r.note else "")))
        if touched:
            marks = ",".join("?" * len(set(touched)))
            new_ids = [row[0] for row in conn.execute(
                f"SELECT id FROM jobs WHERE id IN ({marks}) AND discovered_at >= "
                "datetime('now', '-1 day')", sorted(set(touched)))]
        top_new = [r for r in _top_jobs(conn, 10_000) if r["id"] in set(new_ids)][:10]
        lines.append(f"New jobs in the last 24 h: {len(new_ids)}")
        for r in top_new:
            lines.append(f"  {r['score']:>3} {r['job_type']:13} {r['title'][:60]} | "
                         f"{r['company'][:30]} | id {r['id']}")
    finally:
        conn.close()
    text = "\n".join(lines)
    (log_dir / f"daily-{stamp}.log").write_text(text + "\n", encoding="utf-8")
    print(text)
    print(f"Log written to {log_dir / f'daily-{stamp}.log'}")
    failed = [r for r in reports if r.error]
    return 1 if failed and len(failed) == len(reports) else 0


_DASH_LANG = {"ok": "", "posting_in_german": "DE-text", "good_german": "B2",
              "fluent_german": "C1+", "fluent_german_mandatory": "C1+MUST"}


def cmd_dashboard(settings: Settings, args) -> int:
    from careerpilot.jobs.freshness import to_berlin
    from careerpilot.jobs.ranking import rank_rows

    conn = _open_db(settings)
    if conn is None:
        return 1
    try:
        cats = args.category or ["A", "B", "C"]
        rows = conn.execute(
            "SELECT j.*, m.score, m.details, m.category, "
            "(SELECT COUNT(*) FROM cv_versions c WHERE c.job_id = j.id) AS cv_count, "
            "(SELECT status FROM applications a WHERE a.job_id = j.id ORDER BY a.id DESC "
            " LIMIT 1) AS app_status FROM jobs j JOIN job_matches m ON m.job_id = j.id "
            f"WHERE m.category IN ({','.join('?' * len(cats))})", cats).fetchall()
    finally:
        conn.close()
    ranked = rank_rows(rows)
    if args.new_24h:
        ranked = [x for x in ranked if x.fresh.priority == "P1"]
        title = "NEW JOBS — LAST 24 HOURS (P1: certainly published within 24 h)"
    elif args.priority:
        ranked = [x for x in ranked if x.fresh.priority in args.priority]
        title = f"JOBS WITH FRESHNESS {', '.join(args.priority)}"
    else:
        title = "JOB DASHBOARD"
    print(f"{title} - {len(ranked)} job(s), categories {', '.join(cats)}; "
          "times in Europe/Berlin\n")
    print(f"{'ID':>5} {'Fresh':7} {'Posted (original)':22} {'Age':>10} Cat {'Score':>5} "
          f"{'Flags':16} {'Deadline':12} {'CV':12} {'Application':12} Title / Company")
    for x in ranked[: args.limit]:
        r, d = x.row, x.details
        flags = []
        if r["job_type"] == "full_time":
            flags.append("FUTURE")
        lang = _DASH_LANG.get(d.get("language", {}).get("status", "ok"), "")
        if lang:
            flags.append(lang)
        if (d.get("education") or {}).get("fit") in ("partial", "no"):
            flags.append("EDU?")
        if r["record_status"] == "incomplete":
            flags.append("INCOMPLETE")
        if x.deadline_days is None:
            deadline = "-"
        elif x.deadline_days < 0:
            deadline = "passed"
        else:
            deadline = f"{r['deadline']}"
        posted = to_berlin(r["posted_at"], r["posted_precision"]).replace(" (date only)", " (date)")
        cv = "prepared" if r["cv_count"] else "not prepared"
        print(f"{r['id']:>5} {x.fresh.priority:7} {posted:22} {x.fresh.label:>10}  "
              f"{r['category']}  {r['score']:>5} {_short(' '.join(flags) or '-', 16):16} "
              f"{deadline:12} {cv:12} {(r['app_status'] or 'none'):12} "
              f"{_short(r['title'], 44)} | {_short(r['company'], 24)}")
    print("\nFresh: P1 0-24 h | P2 24-48 h | P3 2-7 d | P4 8-14 d | P5 > 14 d | Unknown = no "
          "reliable posting date. Date-only sources count the oldest possible age.")
    print("Ranking: category first, then job type, then score + freshness/deadline bonus.")
    return 0


def cmd_terms(settings: Settings, args) -> int:
    from careerpilot.matching.disciplines import BY_KEY, relevance
    from careerpilot.matching.profile import build_profile

    conn = _open_db(settings)
    if conn is None:
        return 1
    try:
        rel = relevance(build_profile(conn))
        terms = conn.execute("SELECT * FROM search_terms ORDER BY origin, status, hits DESC, "
                             "results DESC, term").fetchall()
        employers = conn.execute("SELECT * FROM watch_employers ORDER BY good_jobs DESC"
                                 ).fetchall()
    finally:
        conn.close()
    print("DISCIPLINES (from your approved facts)")
    for key, (level, reasons) in rel.items():
        print(f"  {level:9} {BY_KEY[key].name:42} {'; '.join(reasons) or '-'}")
    print(f"\nSEARCH TERMS ({len(terms)})  origin / status / runs / results / A-B hits")
    for t in terms[: args.limit]:
        print(f"  {t['origin']:9} {t['status']:7} {t['runs']:>3} {t['results']:>5} "
              f"{t['hits']:>4}  {t['term']}")
    if len(terms) > args.limit:
        print(f"  ... {len(terms) - args.limit} more (use --limit)")
    print(f"\nEMPLOYERS ADDED BY EXPANSION ({len(employers)})")
    for e in employers:
        print(f"  {e['status']:7} {e['good_jobs']:>3} good jobs  {e['name']}")
    return 0


def cmd_scan(settings: Settings, args) -> int:
    """Frequent fresh-jobs scan (designed for every 4 hours; NOT scheduled automatically).

    - asks sources only for postings published within `fresh_published_within_days`
    - uses a smaller generated-term budget
    - skips online sources searched successfully less than `min_hours_between_runs` ago
    - reuses cached HTTP responses
    """
    from datetime import datetime

    from careerpilot.jobs.connectors.http import HttpClient
    from careerpilot.jobs.discovery import load_search_config, run_discovery
    from careerpilot.jobs.ranking import rank_rows

    config = load_search_config(settings.search_config)
    sched = config.get("schedule") or {}
    min_gap = float(sched.get("min_hours_between_runs", 3.5))
    overrides = {"bundesagentur": {
        "published_within_days": int(sched.get("fresh_published_within_days", 1)),
        "generated_query_budget": int(sched.get("fresh_query_budget", 30))}}
    conn = _open_db(settings)
    if conn is None:
        return 1
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    try:
        http = args._http or HttpClient(cache_dir=settings.data_dir / "cache",
                                        cache_ttl=min_gap * 3600)
        reports, touched = run_discovery(conn, config, http, settings.project_root,
                                         overrides=overrides,
                                         min_interval_hours=None if args.force else min_gap)
        rows = conn.execute("SELECT j.*, m.score, m.details, m.category FROM jobs j JOIN "
                            "job_matches m ON m.job_id = j.id WHERE m.category IN "
                            "('A','B','C')").fetchall()
    finally:
        conn.close()
    lines = [f"CareerPilot fresh-jobs scan {stamp}"]
    for r in reports:
        state = (f"SKIPPED: {r.skipped}" if r.skipped else f"ERROR: {r.error}" if r.error
                 else f"fetched {r.fetched}, relevant {r.relevant}, new {r.new}, "
                      f"updated {r.duplicates}"
                      + (f"  [PARTIAL: {r.note}]" if r.note else ""))
        lines.append(f"{r.source:16} {state}")
    p1 = [x for x in rank_rows(rows) if x.fresh.priority == "P1"]
    lines.append(f"New jobs - last 24 hours (P1, categories A-C): {len(p1)}")
    for x in p1[:15]:
        lines.append(f"  {x.row['category']} {x.row['score']:>3} {x.fresh.label:>8}  "
                     f"{x.row['title'][:55]} | {x.row['company'][:28]} | id {x.row['id']}")
    text = "\n".join(lines)
    log_dir = settings.data_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / f"scan-{stamp}.log").write_text(text + "\n", encoding="utf-8")
    print(text)
    failed = [r for r in reports if r.error]
    return 1 if failed and len(failed) == len(reports) else 0


def _cv_settings(settings: Settings) -> dict:
    import tomllib
    path = settings.project_root / "config" / "cv.toml"
    return tomllib.load(open(path, "rb")) if path.is_file() else {}


def _greenhouse_boards(settings: Settings) -> dict:
    from careerpilot.jobs.discovery import load_search_config
    if not settings.search_config.is_file():
        return {}
    cfg = load_search_config(settings.search_config)
    return {b["company"]: b["token"] for b in
            cfg.get("sources", {}).get("greenhouse", {}).get("boards", [])}


def cmd_live(settings: Settings, args) -> int:
    from careerpilot.jobs.liveness import check_live
    conn = _open_db(settings)
    if conn is None:
        return 1
    try:
        boards, worst = _greenhouse_boards(settings), 0
        for job_id in args.job_ids:
            job = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if job is None:
                print(f"job {job_id}: not found")
                worst = 1
                continue
            live = check_live(job, boards)
            print(f"job {job_id}: {live.verdict.upper():7} {job['title'][:60]} | {job['company']}")
            print(f"    {live.evidence}")
            if live.apply_url:
                print(f"    apply: {live.apply_url}")
            worst = max(worst, 0 if live.verdict == "live" else 1)
    finally:
        conn.close()
    return worst


def cmd_prepare(settings: Settings, args) -> int:
    """Prepare tailored CV + cover letter for review. Never submits."""
    from careerpilot.cv.prepare import PrepareError, prepare_application
    from careerpilot.jobs.liveness import check_live
    from careerpilot.jobs.ranking import rank_rows

    cfg = _cv_settings(settings)
    conn = _open_db(settings)
    if conn is None:
        return 1
    try:
        if args.p1:
            q = cfg.get("queue", {})
            cats = q.get("categories", ["A", "B"])
            rows = conn.execute(
                "SELECT j.*, m.score, m.details, m.category FROM jobs j JOIN job_matches m ON "
                f"m.job_id = j.id WHERE m.category IN ({','.join('?' * len(cats))}) AND "
                "m.score >= ? AND NOT EXISTS (SELECT 1 FROM cv_versions c WHERE c.job_id = j.id)",
                [*cats, int(q.get("min_score", 75))]).fetchall()
            ids = [x.row["id"] for x in rank_rows(rows)
                   if x.fresh.priority in q.get("priorities", ["P1"])][: args.limit]
            if not ids:
                print("No new high-quality P1 matches without a prepared CV.")
                return 0
        else:
            ids = args.job_ids
        ok = 0
        boards = _greenhouse_boards(settings)
        for job_id in ids:
            job = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if job is not None and not args.confirmed_live:
                live = check_live(job, boards)
                if live.verdict != "live":
                    print(f"job {job_id}: NOT prepared - posting {live.verdict.upper()}: "
                          f"{live.evidence}")
                    if live.verdict == "unknown":
                        print("    Open the employer page; if it is open, re-run with "
                              "--confirmed-live")
                    continue
                print(f"job {job_id}: LIVE - {live.evidence}")
            try:
                p = prepare_application(conn, job_id, cfg, settings.generated_dir)
            except PrepareError as exc:
                print(f"job {job_id}: NOT prepared - {exc}")
                continue
            ok += 1
            print(f"job {job_id}: prepared ({p.cv_pages}-page CV"
                  f"{', cover letter' if p.letter_path else ''}) -> {p.folder}")
    finally:
        conn.close()
    print(f"{ok} application package(s) prepared as DRAFTS for your review. Nothing was "
          "submitted. Review wording before use: python -m careerpilot queue")
    return 0 if ok or not ids else 1


def cmd_queue(settings: Settings, args) -> int:
    from careerpilot.jobs.ranking import rank_row

    conn = _open_db(settings)
    if conn is None:
        return 1
    try:
        rows = conn.execute(
            "SELECT a.id AS app_id, a.status AS app_status, a.approved_by_user, j.*, m.score, "
            "m.details, m.category, c.file_path AS cv_path, l.file_path AS letter_path "
            "FROM applications a JOIN jobs j ON j.id = a.job_id "
            "LEFT JOIN job_matches m ON m.job_id = j.id "
            "LEFT JOIN cv_versions c ON c.id = a.cv_version_id "
            "LEFT JOIN cover_letters l ON l.id = a.cover_letter_id ORDER BY a.id").fetchall()
    finally:
        conn.close()
    print(f"APPLICATION QUEUE ({len(rows)}) - nothing is submitted automatically\n")
    for r in rows:
        x = rank_row(r)
        print(f"#{r['app_id']} [{r['app_status']}] job {r['id']} | {r['category']} "
              f"{r['score']} | {x.fresh.priority} {x.fresh.label} | {r['title'][:60]} | "
              f"{r['company'][:30]}")
        print(f"    CV: {r['cv_path'] or '-'}")
        print(f"    Cover letter: {r['letter_path'] or '-'}")
        print(f"    Apply via: {r['apply_url'] or r['url'] or '-'}")
    return 0


def cmd_render_reviewed(settings: Settings, args) -> int:
    from careerpilot.cv.reviewed import ReviewError, render_reviewed

    conn = _open_db(settings)
    if conn is None:
        return 1
    try:
        out = render_reviewed(conn, args.job_id, Path(args.spec), _cv_settings(settings),
                              settings.generated_dir)
    except ReviewError as exc:
        print(f"NOT rendered: {exc}")
        return 1
    finally:
        conn.close()
    print(f"Reviewed CV ({out['pages']} page(s)): {out['cv']}")
    print(f"Reviewed cover letter: {out['letter'] or '-'}")
    for m in out.get("motivation") or []:
        print(f"  motivation (not a fact - needs your OK): {m[:110]}")
    if out.get("review_passed"):
        print(f"3-step recruiter review: PASSED - report {out['report']}")
        print("Status: awaiting your approval - nothing has been submitted.")
    else:
        print(f"3-step recruiter review: NOT passed - {out.get('review_error')}")
        print("Status: DRAFT - not ready for approval. Nothing has been submitted.")
    return 0


def cmd_approve(settings: Settings, args) -> int:
    """Record the user's approval of a prepared application. Does NOT submit anything."""
    conn = _open_db(settings)
    if conn is None:
        return 1
    try:
        app = conn.execute(
            "SELECT a.*, j.title, j.company, c.file_path AS cv, l.file_path AS letter "
            "FROM applications a JOIN jobs j ON j.id = a.job_id "
            "LEFT JOIN cv_versions c ON c.id = a.cv_version_id "
            "LEFT JOIN cover_letters l ON l.id = a.cover_letter_id "
            "WHERE a.job_id = ? ORDER BY a.id DESC LIMIT 1", (args.job_id,)).fetchone()
        if app is None:
            print(f"No prepared application for job {args.job_id}.")
            return 1
        if app["status"] != "awaiting_approval":
            print(f"Application #{app['id']} is '{app['status']}' - nothing changed.")
            return 1
        missing = [p for p in (app["cv"], app["letter"]) if p and not Path(p).is_file()]
        if not app["cv"] or missing:
            print(f"Cannot approve: document file missing {missing or ['CV']}")
            return 1
        from careerpilot.cv.recruiter_review import review_passed
        if not review_passed(app["cv"]):
            print("Cannot approve: the mandatory 3-step recruiter review has not passed "
                  f"for {Path(app['cv']).name}.")
            return 1
        with conn:
            conn.execute("UPDATE applications SET status = 'approved', approved_by_user = 1, "
                         "notes = ?, updated_at = datetime('now') WHERE id = ?",
                         (f"Approved by user (approved documents: CV {Path(app['cv']).name}"
                          + (f", letter {Path(app['letter']).name}" if app["letter"] else "")
                          + "). NOT submitted - the user submits.", app["id"]))
    finally:
        conn.close()
    print(f"Application #{app['id']} APPROVED: {app['title']} | {app['company']}")
    print(f"  CV: {app['cv']}\n  Cover letter: {app['letter'] or '-'}")
    print("Nothing was submitted. CareerPilot does not send applications.")
    return 0


DOC_TYPES = {"transcript": False, "enrollment_certificate": False, "exam_regulations": False,
             "residence_permit": True, "work_permit": True, "passport": True, "id_card": True,
             "other": False}


def cmd_docs(settings: Settings, args) -> int:
    import hashlib
    import shutil

    conn = _open_db(settings)
    if conn is None:
        return 1
    try:
        if args.action == "add":
            src = Path(args.path)
            if not src.is_file():
                print(f"File not found: {src}")
                return 1
            dest_dir = settings.private_dir / "documents" / args.doc_type
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / src.name
            if src.resolve() != dest.resolve():
                shutil.copy2(src, dest)
            sha = hashlib.sha256(dest.read_bytes()).hexdigest()
            with conn:
                conn.execute("INSERT OR IGNORE INTO user_documents (doc_type, file_path, sha256, "
                             "sensitive, description) VALUES (?, ?, ?, ?, ?)",
                             (args.doc_type, str(dest), sha, int(DOC_TYPES[args.doc_type]),
                              args.description))
            print(f"Stored {args.doc_type}: {dest}"
                  + (" (SENSITIVE: uploaded only with separate approval per run)"
                     if DOC_TYPES[args.doc_type] else ""))
        rows = conn.execute("SELECT * FROM user_documents ORDER BY doc_type").fetchall()
    finally:
        conn.close()
    print(f"\nDOCUMENTS VAULT ({len(rows)})")
    for r in rows:
        print(f"  {r['doc_type']:24} {'SENSITIVE' if r['sensitive'] else '':10} {r['file_path']}")
    missing = [t for t in ("transcript", "enrollment_certificate", "exam_regulations")
               if t not in {r["doc_type"] for r in rows}]
    if missing:
        print("Often requested but not stored yet: " + ", ".join(missing))
    return 0


def cmd_answers(settings: Settings, args) -> int:
    conn = _open_db(settings)
    if conn is None:
        return 1
    try:
        if args.action == "set":
            with conn:
                conn.execute("INSERT INTO form_answers (key, value, sensitive) VALUES (?, ?, ?) "
                             "ON CONFLICT (key) DO UPDATE SET value = excluded.value, "
                             "sensitive = excluded.sensitive, approved_at = datetime('now')",
                             (args.key, args.value, int(args.sensitive)))
            print(f"Saved your answer for '{args.key}'.")
        rows = conn.execute("SELECT * FROM form_answers ORDER BY key").fetchall()
    finally:
        conn.close()
    print(f"\nFORM ANSWERS YOU PROVIDED ({len(rows)})")
    for r in rows:
        shown = "*** (sensitive)" if r["sensitive"] else r["value"]
        print(f"  {r['key']:20} {shown}")
    return 0


def cmd_apply(settings: Settings, args) -> int:
    """Application-form automation (inspect / fill / submit) - see apply/engine.py."""
    from playwright.sync_api import sync_playwright

    from careerpilot.apply.engine import ApplyError, run

    location = _cv_settings(settings).get("cv", {}).get("location", "Bremen, Germany")
    conn = _open_db(settings)
    if conn is None:
        return 1
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=not args.show)
            try:
                result = run(conn, args.job_id, args.mode, location=location,
                             evidence_root=settings.private_dir / "applications",
                             browser=browser, url=args.url,
                             approved_sensitive=set(args.approve_sensitive or []),
                             accept_declarations=args.accept_declarations,
                             authorization=args.authorize)
            finally:
                browser.close()
    except ApplyError as exc:
        print(f"NOT started: {exc}")
        return 1
    finally:
        conn.close()
    print(f"{args.mode.upper()} job {args.job_id}: {result.outcome}"
          + (f" - {result.stop_reason}" if result.stop_reason else ""))
    for w in result.warnings:
        print(f"  warning: {w}")
    for p in result.pages:
        print(f"\nPage {p['page']}: {p['url']}")
        for f in p["fields"]:
            req = "*" if f["required"] else " "
            print(f"  {req} {(f['label'] or f['name'])[:40]:40} {f['kind']:9} {f['status']:15} "
                  f"{(f['value'] or f['note'])[:70]}")
    if result.confirmation:
        print(f"\nCONFIRMATION: {result.confirmation}")
    print(f"\nEvidence and review report: {result.evidence_dir}")
    if result.outcome == "ready_for_review":
        print(f"Review the screenshots. To submit, run: apply submit {args.job_id} "
              f"--authorize \"SUBMIT JOB {args.job_id}\" (same options)")
    return 0 if result.outcome in ("inspected", "ready_for_review", "submitted_confirmed") \
        else 1


def cmd_sheet(settings: Settings, args) -> int:
    from careerpilot.apply.manual import ManualError, build_sheet

    location = _cv_settings(settings).get("cv", {}).get("location", "Bremen, Germany")
    conn = _open_db(settings)
    if conn is None:
        return 1
    try:
        last = conn.execute(
            "SELECT t.stop_reason FROM application_attempts t JOIN applications a ON "
            "a.id = t.application_id WHERE a.job_id = ? AND t.outcome IN ('stopped','error') "
            "ORDER BY t.id DESC LIMIT 1", (args.job_id,)).fetchone()
        cv = conn.execute("SELECT c.file_path FROM applications a JOIN cv_versions c ON "
                          "c.id = a.cv_version_id WHERE a.job_id = ? ORDER BY a.id DESC",
                          (args.job_id,)).fetchone()
        out_dir = Path(cv[0]).parent if cv else settings.generated_dir / f"job{args.job_id}"
        sheet = build_sheet(conn, args.job_id, location, out_dir,
                            last[0] if last else None)
    except ManualError as exc:
        print(f"NOT created: {exc}")
        return 1
    finally:
        conn.close()
    print(sheet.text)
    print(f"Saved: {sheet.path}")
    return 0


def cmd_record_submission(settings: Settings, args) -> int:
    from careerpilot.apply.manual import ManualError, record_submission

    conn = _open_db(settings)
    if conn is None:
        return 1
    try:
        out = record_submission(conn, args.job_id, confirmation=args.confirmation,
                                confirmation_file=Path(args.confirmation_file)
                                if args.confirmation_file else None,
                                at=args.at, via=args.via, extra_docs=args.extra_doc or [],
                                evidence_root=settings.private_dir / "applications")
    except ManualError as exc:
        print(f"NOT recorded: {exc}")
        return 1
    finally:
        conn.close()
    from careerpilot.jobs.freshness import to_berlin
    print(f"Recorded as SUBMITTED (manually by you) at {to_berlin(out['submitted_at'])}")
    print("Documents: " + ", ".join(f"{k} {v[:12]}" for k, v in out["documents"].items()))
    print(f"Evidence: {out['evidence']}")
    return 0


def cmd_remove_source(settings: Settings, args) -> int:
    from careerpilot.jobs.store import remove_source

    conn = _open_db(settings)
    if conn is None:
        return 1
    try:
        if not args.yes:
            answer = input(f"Remove all data obtained from '{args.source}'? [y/N] ").strip()
            if answer.lower() not in ("y", "yes"):
                print("Nothing removed.")
                return 1
        sightings, jobs = remove_source(conn, args.source)
    finally:
        conn.close()
    print(f"Removed {sightings} sighting(s) and {jobs} job(s) found only via '{args.source}'. "
          "Your career facts and Master CV are not affected.")
    return 0


def cmd_networking(settings: Settings, args) -> int:
    """Manual LinkedIn networking queue. Never contacts LinkedIn."""
    from datetime import date
    from careerpilot import networking as nw

    conn = _open_db(settings)
    if conn is None:
        return 1
    try:
        nw.ensure_table(conn)
        if args.nw_action == "add":
            targets = {r[0] for r in conn.execute("SELECT name FROM watch_employers")}
            cid = nw.add_contact(
                conn, name=args.name, employer=args.employer, title=args.title,
                profile_url=args.url, category=args.category, source_evidence=args.source,
                location=args.location, related_job_id=args.job, target_companies=targets,
                verified_on=str(date.today()))
            row = conn.execute("SELECT * FROM contacts WHERE id=?", (cid,)).fetchone()
            apps = nw.company_application_status(conn, args.employer)
            print(f"Contact #{cid} added: score {row['score']} ({nw.priority(row['score'])}) - "
                  f"{row['score_reason']}")
            for a in apps:
                print(f"  note: application at this company: {a}")
            applied = None
            if args.job:
                j = conn.execute("SELECT j.title, a.status FROM jobs j LEFT JOIN applications a "
                                 "ON a.job_id = j.id WHERE j.id = ? ORDER BY a.id DESC",
                                 (args.job,)).fetchone()
                if j and j["status"] == "submitted":
                    applied = j["title"]
            note = nw.draft_note(args.name.split()[0], args.employer, args.category,
                                 applied_title=applied)
            nw.set_note(conn, cid, note)
            print(f"Draft note ({len(note)} chars): {note}")
        elif args.nw_action == "list":
            for r in nw.manual_queue(conn) if args.queue else conn.execute(
                    "SELECT * FROM contacts ORDER BY score DESC, id"):
                print(f"#{r['id']} [{r['state']}] {r['score']} {r['name']} | {r['title']} | "
                      f"{r['employer']}\n    {r['profile_url']}\n    note: {r['note'] or '-'}")
        elif args.nw_action == "note":
            nw.set_note(conn, args.id, args.text)
            print("Note saved.")
        elif args.nw_action == "status":
            nw.set_state(conn, args.id, args.state, args.confirmation)
            print(f"Contact #{args.id} -> {args.state}")
        elif args.nw_action == "report":
            rows = conn.execute("SELECT * FROM contacts ORDER BY score DESC").fetchall()
            out = settings.private_dir / "linkedin" / f"networking_report_{date.today()}.md"
            out.parent.mkdir(parents=True, exist_ok=True)
            lines = [f"# CareerPilot - Daily LinkedIn Networking Report {date.today()}", "",
                     f"Contacts: {len(rows)}; awaiting manual sending: "
                     f"{sum(r['state'] in ('shortlisted', 'awaiting_approval', 'ready_manual') for r in rows)}; "
                     f"confirmed requests sent: {sum(r['state'] == 'request_sent' for r in rows)}; "
                     "additional costs: 0.", ""]
            for r in rows:
                lines += [f"## {r['name']} - {r['title']}, {r['employer']} ({r['state']})",
                          f"- Score {r['score']} ({nw.priority(r['score'])}): {r['score_reason']}",
                          f"- Profile: {r['profile_url']}", f"- Evidence: {r['source_evidence']}",
                          f"- Note: {r['note'] or '-'}", ""]
            out.write_text("\n".join(lines), encoding="utf-8")
            print(f"Report saved: {out}")
    except nw.NetworkingError as e:
        print(f"Not done: {e}")
        return 1
    finally:
        conn.close()
    return 0


def cmd_linkedin(settings: Settings, args) -> int:
    from careerpilot.linkedin import (LinkedInError, add_item, approve_post, list_items,
                                      publish_post, set_status, whoami)
    token_file = settings.private_dir / "linkedin" / "token.txt"

    conn = _open_db(settings)
    if conn is None:
        return 1
    try:
        if args.li_action == "add":
            item = add_item(conn, args.kind, args.title, Path(args.file) if args.file else None,
                            args.job, args.contact, args.date)
            print(f"LinkedIn item #{item} saved as 'awaiting_review'. Nothing was posted or sent.")
        elif args.li_action == "status":
            set_status(conn, args.id, args.status, args.confirmation, args.reply)
            print(f"LinkedIn item #{args.id} -> {args.status}")
        elif args.li_action == "approve":
            text = approve_post(conn, args.id)
            print(f"Post #{args.id} APPROVED with exactly this text ({len(text)} characters):")
            print("-" * 60)
            print(text)
            print("-" * 60)
            print("Not published yet. Publish with: python -m careerpilot linkedin publish "
                  f"{args.id} --confirm-publish")
        elif args.li_action == "whoami":
            me = whoami(token_file)
            print(f"Connected to LinkedIn as: {me['name']} ({me['person_urn']})")
        elif args.li_action == "publish":
            if not args.confirm_publish:
                print("Add --confirm-publish to publish this approved post publicly.")
                return 1
            urn = publish_post(conn, args.id, token_file)
            print(f"Published post #{args.id}: https://www.linkedin.com/feed/update/{urn}/")
        else:
            rows = list_items(conn, args.status)
            if not rows:
                print("No LinkedIn items.")
            for r in rows:
                extra = f" | job {r['job_id']}" if r["job_id"] else ""
                extra += f" | {r['contact']}" if r["contact"] else ""
                print(f"#{r['id']:<3} {r['planned_for'] or '':10} {r['kind']:8} "
                      f"{r['status']:17} {r['title']}{extra}")
                if r["file_path"]:
                    print(f"      {r['file_path']}")
    except LinkedInError as exc:
        print(f"Error: {exc}")
        return 1
    finally:
        conn.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="careerpilot", description="CareerPilot AI")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="create folders and the database").set_defaults(func=cmd_init)
    sub.add_parser("status", help="show setup status").set_defaults(func=cmd_status)

    reg = sub.add_parser("register-cv", help="register your approved Master CV")
    reg.add_argument("--file", help="CV file name inside the Master CV folder")
    reg.add_argument("--yes", action="store_true", help="skip the confirmation prompt")
    reg.set_defaults(func=cmd_register_cv)

    imp = sub.add_parser("import-facts", help="save approved career facts from a JSON file")
    imp.add_argument("file", help="e.g. private/career_facts.json")
    imp.add_argument("--yes", action="store_true", help="skip the confirmation prompt")
    imp.set_defaults(func=cmd_import_facts)

    fac = sub.add_parser("facts", help="list saved career facts")
    fac.add_argument("--public-only", action="store_true", help="hide private facts")
    fac.set_defaults(func=cmd_facts)

    que = sub.add_parser("questions", help="list questions the system needs you to answer")
    que.add_argument("--all", action="store_true", help="include answered/dismissed questions")
    que.set_defaults(func=cmd_questions)

    sea = sub.add_parser("search", help="discover jobs from the enabled sources")
    sea.add_argument("--source", action="append",
                     help="only this source (repeatable), e.g. --source manual")
    sea.add_argument("--no-cache", action="store_true", help="ignore cached responses")
    sea.add_argument("--full", action="store_true", help="run the full configured source sweep instead of quick search")
    sea.add_argument("--limit", type=int, default=10, help="maximum matches displayed per source (does not limit stored jobs)")
    sea.set_defaults(func=cmd_search)

    cf = sub.add_parser("careers-find", help="find the official careers page / job feed of the "
                                             "companies in private/company_targets (robots.txt respected)")
    cf.add_argument("--csv", help="company list (default: the first CSV in private/company_targets)")
    cf.add_argument("--only", action="append", help="only companies whose name contains this (repeatable)")
    cf.add_argument("--limit", type=int, help="check at most N companies in this run")
    cf.add_argument("--workers", type=int, default=8)
    cf.add_argument("--refresh", action="store_true", help="re-check companies even if checked recently")
    cf.set_defaults(func=cmd_careers_find)

    sho = sub.add_parser("shortlist", help="ranked list of scored jobs")
    sho.add_argument("--min-score", type=int, default=0)
    sho.add_argument("--type", choices=["internship", "master_thesis", "werkstudent", "full_time"])
    sho.add_argument("--country", help="ISO code, e.g. DE")
    sho.add_argument("--limit", type=int, default=25)
    sho.add_argument("--category", action="append", choices=["A", "B", "C", "D"],
                     help="only these categories (repeatable); default A, B, C")
    sho.add_argument("--new-24h", action="store_true",
                     help="only jobs certainly published within the last 24 hours (P1)")
    sho.add_argument("--show-language-mismatch", action="store_true",
                     help="list only the jobs hidden because fluent German is mandatory")
    sho.set_defaults(func=cmd_shortlist)

    job = sub.add_parser("job", help="explain the score of one job")
    job.add_argument("id", type=int)
    job.add_argument("--full", action="store_true", help="also print the description")
    job.set_defaults(func=cmd_job)

    sub.add_parser("rescore", help="re-score all jobs with current facts").set_defaults(
        func=cmd_rescore)

    src = sub.add_parser("sources", help="source coverage report + top opportunities")
    src.add_argument("--top", type=int, default=20)
    src.set_defaults(func=cmd_sources)

    sub.add_parser("daily", help="one full discovery run with a log file (for scheduling)"
                   ).set_defaults(func=cmd_daily)

    prep = sub.add_parser("prepare", help="tailored CV + cover letter drafts for review "
                                          "(never submits)")
    prep.add_argument("job_ids", type=int, nargs="*")
    prep.add_argument("--p1", action="store_true",
                      help="all high-quality P1 matches without a prepared CV")
    prep.add_argument("--limit", type=int, default=5)
    prep.add_argument("--confirmed-live", action="store_true",
                      help="you opened the employer page and the posting is open")
    lv = sub.add_parser("live", help="is the posting still open on the employer's own system?")
    lv.add_argument("job_ids", type=int, nargs="+")
    lv.set_defaults(func=cmd_live)
    prep.set_defaults(func=cmd_prepare)

    rr = sub.add_parser("render-reviewed", help="render reviewed CV/cover letter from a "
                                                 "checked JSON spec")
    rr.add_argument("job_id", type=int)
    rr.add_argument("spec", help="path to the reviewed spec JSON")
    rr.set_defaults(func=cmd_render_reviewed)

    apv = sub.add_parser("approve", help="record your approval of a prepared application "
                                         "(does not submit)")
    apv.add_argument("job_id", type=int)
    apv.set_defaults(func=cmd_approve)

    ap = sub.add_parser("apply", help="application-form automation: inspect | fill | submit")
    ap.add_argument("mode", choices=["inspect", "fill", "submit"])
    ap.add_argument("job_id", type=int)
    ap.add_argument("--url", help="override the application URL")
    ap.add_argument("--show", action="store_true", help="show the browser window")
    ap.add_argument("--accept-declarations", action="store_true",
                    help="tick required declarations (privacy consent ...) - your acceptance")
    ap.add_argument("--approve-sensitive", action="append",
                    help="allow one sensitive item for this run, e.g. residence_permit")
    ap.add_argument("--authorize", help='exact phrase "SUBMIT JOB <id>" (submit mode only)')
    ap.set_defaults(func=cmd_apply)

    dc = sub.add_parser("docs", help="application documents vault (transcript, ...)")
    dc.add_argument("action", choices=["list", "add"])
    dc.add_argument("doc_type", nargs="?", choices=sorted(DOC_TYPES))
    dc.add_argument("path", nargs="?")
    dc.add_argument("--description")
    dc.set_defaults(func=cmd_docs)

    an = sub.add_parser("answers", help="personal information you provide for forms")
    an.add_argument("action", choices=["list", "set"])
    an.add_argument("key", nargs="?")
    an.add_argument("value", nargs="?")
    an.add_argument("--sensitive", action="store_true")
    an.set_defaults(func=cmd_answers)

    sh = sub.add_parser("sheet", help="manual-submission sheet for an approved application")
    sh.add_argument("job_id", type=int)
    sh.set_defaults(func=cmd_sheet)

    rs = sub.add_parser("record-submission", help="record that YOU submitted an application "
                                                  "(confirmation evidence required)")
    rs.add_argument("job_id", type=int)
    rs.add_argument("--confirmation", help="confirmation text / reference you received")
    rs.add_argument("--confirmation-file", help="saved confirmation e-mail (.eml) or screenshot")
    rs.add_argument("--at", help='submission time "YYYY-MM-DD HH:MM" (Berlin), default: now')
    rs.add_argument("--via", default="employer website", help="e.g. SmartRecruiters")
    rs.add_argument("--extra-doc", action="append",
                    help="other vault document you uploaded, e.g. transcript")
    rs.set_defaults(func=cmd_record_submission)

    sub.add_parser("queue", help="application queue (prepared, awaiting your approval)"
                   ).set_defaults(func=cmd_queue)

    scn = sub.add_parser("scan", help="fresh-jobs scan for frequent runs (every 4 h; not "
                                      "scheduled automatically)")
    scn.add_argument("--force", action="store_true", help="ignore the minimum interval")
    scn.set_defaults(func=cmd_scan)

    dash = sub.add_parser("dashboard", help="jobs with freshness, deadline, CV/application status")
    dash.add_argument("--new-24h", action="store_true",
                      help='filter "New Jobs - Last 24 Hours" (P1)')
    dash.add_argument("--priority", action="append",
                      choices=["P1", "P2", "P3", "P4", "P5", "Unknown"])
    dash.add_argument("--category", action="append", choices=["A", "B", "C", "D"])
    dash.add_argument("--limit", type=int, default=40)
    dash.set_defaults(func=cmd_dashboard)

    trm = sub.add_parser("terms", help="disciplines, generated search terms, watched employers")
    trm.add_argument("--limit", type=int, default=60)
    trm.set_defaults(func=cmd_terms)

    rem = sub.add_parser("remove-source", help="delete all job data obtained from one source")
    rem.add_argument("source", help="e.g. adzuna")
    rem.add_argument("--yes", action="store_true")
    rem.set_defaults(func=cmd_remove_source)

    li = sub.add_parser("linkedin", help="LinkedIn drafts: posts, comments, outreach (manual "
                        "publishing only)")
    lis = li.add_subparsers(dest="li_action", required=True)
    la = lis.add_parser("add", help="register a draft for review")
    la.add_argument("kind", choices=["post", "comment", "outreach", "profile"])
    la.add_argument("title")
    la.add_argument("--file", help="markdown draft, e.g. private/linkedin/posts/....md")
    la.add_argument("--job", type=int, help="related job ID (outreach)")
    la.add_argument("--contact", help="contact name/role as stated in the posting")
    la.add_argument("--date", help="planned date YYYY-MM-DD")
    ls_ = lis.add_parser("list", help="show drafts and their status")
    ls_.add_argument("--status")
    lst = lis.add_parser("status", help="change status; 'published_sent' needs --confirmation")
    lst.add_argument("id", type=int)
    lst.add_argument("status", choices=["draft", "awaiting_review", "approved", "published_sent",
                                        "failed", "needs_information"])
    lst.add_argument("--confirmation", help="your confirmation that you posted/sent it")
    lst.add_argument("--reply", help="reply you received")
    lap = lis.add_parser("approve", help="approve the exact text of a post (no publishing)")
    lap.add_argument("id", type=int)
    lis.add_parser("whoami", help="check the LinkedIn connection (official API)")
    lpb = lis.add_parser("publish", help="publish an APPROVED post via LinkedIn's official API")
    lpb.add_argument("id", type=int)
    lpb.add_argument("--confirm-publish", action="store_true")
    li.set_defaults(func=cmd_linkedin)
    nwp = sub.add_parser("networking", help="LinkedIn contacts: score, duplicate-check, draft "
                         "notes, MANUAL sending queue (never contacts LinkedIn)")
    nws = nwp.add_subparsers(dest="nw_action", required=True)
    na = nws.add_parser("add", help="add a contact you found (real profile URL required)")
    na.add_argument("name")
    na.add_argument("--employer", required=True)
    na.add_argument("--title", required=True)
    na.add_argument("--url", required=True, help="linkedin.com/in/... profile link")
    na.add_argument("--category", choices=["A", "B", "C"], required=True,
                    help="A recruiter, B hiring manager, C engineer/alumnus")
    na.add_argument("--source", required=True, help="where you saw them, e.g. 'hiring team box on job X'")
    na.add_argument("--location")
    na.add_argument("--job", type=int, help="related job ID")
    nl = nws.add_parser("list")
    nl.add_argument("--queue", action="store_true", help="only contacts awaiting manual sending")
    nn = nws.add_parser("note", help="replace a contact's note (max 200 chars)")
    nn.add_argument("id", type=int)
    nn.add_argument("text")
    nst = nws.add_parser("status", help="change state; request_sent/message_sent need --confirmation")
    nst.add_argument("id", type=int)
    nst.add_argument("state")
    nst.add_argument("--confirmation")
    nws.add_parser("report", help="write the daily networking report to private/linkedin")
    nwp.set_defaults(func=cmd_networking)
    return parser


def main(argv: list[str] | None = None, settings: Settings | None = None, http=None) -> int:
    args = build_parser().parse_args(argv)
    args._http = http  # tests inject a fake HTTP client; None => real client
    args._fetcher = None  # tests inject a fake page fetcher for careers-find
    return args.func(settings or load_settings(), args)

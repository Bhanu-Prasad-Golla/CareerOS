"""usage: bench_after2.py <root> <work> <label> <interval|default> <passes>
Real connector.fetch() on the same 20 searches, DB copy, cold cache per pass, state carried between passes."""
import json, shutil, sqlite3, sys, time
from pathlib import Path
root, work, label, interval, passes = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4], int(sys.argv[5])
sys.path.insert(0, str(root))
from careerpilot.jobs.connectors.http import HttpClient
from careerpilot.jobs.discovery import (load_search_config, build_connector, with_found_sources, make_relevance,
        known_bundesagentur_jobs, _apply_min_interval)
from careerpilot.jobs.models import EUROPE, infer_country
from careerpilot.jobs.store import save_job
from careerpilot.jobs.planner import plan_queries, watched_employers
from careerpilot.matching.profile import build_profile
from careerpilot.matching.scorer import score_jobs
from careerpilot.matching.taxonomy import detect_skills
work.mkdir(parents=True, exist_ok=True)
copy = work / f"bench_copy_{label}.db"
if copy.exists(): copy.unlink()
s = sqlite3.connect(f"file:{(root/'data'/'careerpilot.db').as_posix()}?mode=ro", uri=True); d = sqlite3.connect(copy); s.backup(d); s.close(); d.close()
conn = sqlite3.connect(copy); conn.row_factory = sqlite3.Row
cfg = with_found_sources(load_search_config(root/"config"/"search.toml"), root)
profile = build_profile(conn); relevant = make_relevance(profile)
gen = plan_queries(conn, profile, 150); watch = watched_employers(conn); conn.commit()
state = {}; results = []
for n in range(1, passes + 1):
    extra = dict(generated_queries=gen, watch_employers=watch, known_jobs=known_bundesagentur_jobs(conn, state))
    if interval != "default": extra["min_interval"] = float(interval)
    cache = work / f"cache_{label}_{n}"; shutil.rmtree(cache, ignore_errors=True)
    http = HttpClient(cache_dir=cache)
    c = build_connector("bundesagentur", cfg, http, root, relevant, extra); _apply_min_interval(c, http)
    allq = c.searches(); idx = sorted({round(i*(len(allq)-1)/19) for i in range(20)}); sample = [allq[i] for i in idx]; c.searches = lambda: sample
    stop = {"why": None}; orig = http._record
    def rec(host, seconds, status=None, timeout=False, error=False, orig=orig, c=c, stop=stop):
        orig(host, seconds, status, timeout, error)
        if status == 429 or (status and status >= 500) or timeout or error:
            stop["why"] = f"status={status} timeout={timeout} error={error}"; c._deadline = time.monotonic() - 1
    http._record = rec
    t0 = time.perf_counter(); jobs = c.fetch(); fetch_s = time.perf_counter() - t0
    t0 = time.perf_counter(); new = dup = 0; touched = []
    for j in jobs:
        if not relevant(j): continue
        ctry = infer_country(j.location, j.country)
        if ctry and ctry not in EUROPE: continue
        jid, is_new = save_job(conn, j, detect_skills(f"{j.title}\n{j.description}")); new += is_new; dup += not is_new; touched.append(jid)
    conn.commit(); save_s = time.perf_counter() - t0
    t0 = time.perf_counter(); score_jobs(conn, sorted(set(touched)), profile); score_s = time.perf_counter() - t0
    state.update(c.detail_dates)
    r = dict(pass_no=n, connector_fetch_s=round(fetch_s,1), save_s=round(save_s,2), score_s=round(score_s,2),
             total_s=round(fetch_s+save_s+score_s,1), http=http.stats_snapshot().get("rest.arbeitsagentur.de"),
             counters=c.counters, notes=c.notes, relevant_saved=len(touched), new=new, dup=dup, stopped_by_guard=stop["why"])
    results.append(r); print(json.dumps(r), flush=True)
    if stop["why"]: print("EXPERIMENT STOPPED:", stop["why"]); break
(work/f"bench_{label}.json").write_text(json.dumps(dict(label=label, interval=interval, passes=results), indent=1), encoding="utf-8")

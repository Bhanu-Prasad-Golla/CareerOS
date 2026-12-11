"""Behavioral regressions for incremental and explicitly limited search."""
import threading

from careerpilot.cli import main
from careerpilot.jobs.connectors.base import Connector
from careerpilot.jobs.connectors.company_boards import SmartRecruitersConnector
from careerpilot.jobs.discovery import run_discovery
from tests.fakes import FakeHttp
from tests.test_performance import make_env, CONFIG, GH_URL, GH_JOBS, fake


def test_early_source_is_scored_before_slow_source_finishes(tmp_path):
    settings, conn = make_env(tmp_path)
    released = threading.Event()
    class SlowHttp(FakeHttp):
        def get_json(self, url, params=None, headers=None):
            if url == GH_URL:
                assert released.wait(3), 'fast-source progress was withheld by a slow source'
            return super().get_json(url, params, headers)
    callbacks = []
    def progress(report, ids):
        callbacks.append(report.source)
        if report.source == 'manual':
            assert ids
            assert conn.execute('SELECT COUNT(*) FROM job_matches').fetchone()[0] > 0
            released.set()
    reports, _ = run_discovery(conn, CONFIG, SlowHttp({GH_URL: GH_JOBS}),
                              settings.project_root, only=['manual', 'greenhouse'],
                              on_source=progress)
    assert callbacks == ['manual', 'greenhouse']
    assert all(r.error is None for r in reports)


def test_streaming_and_nonstreaming_keep_identical_jobs_and_scores(tmp_path):
    snapshots = []
    for mode in ('stream', 'batch'):
        settings, conn = make_env(tmp_path / mode)
        run_discovery(conn, CONFIG, fake(), settings.project_root,
                      on_source=(lambda report, ids: None) if mode == 'stream' else None)
        snapshots.append([tuple(r) for r in conn.execute(
            'SELECT j.title,j.company,j.description,m.score,m.category FROM jobs j '
            'JOIN job_matches m ON j.id=m.job_id ORDER BY j.id')])
    assert snapshots[0] == snapshots[1]


def test_quick_search_has_explicit_partial_coverage_and_full_search_retains_plan(tmp_path, capsys):
    from tests.test_performance import BA, BA_DETAIL, ba_listing
    counts = []
    for full in (False, True):
        settings, conn = make_env(tmp_path / str(full))
        config_dir = settings.project_root / 'config'
        config_dir.mkdir()
        queries = ','.join('"query' + str(i) + '"' for i in range(55))
        (config_dir / 'search.toml').write_text(
            '[sources.bundesagentur]\nenabled=true\noffer_types=["job"]\nqueries=['
            + queries + ']\n', encoding='utf-8')
        from datetime import date
        listing = ba_listing()
        listing['ergebnisliste'][0]['datumErsteVeroeffentlichung'] = date.today().isoformat()
        h = FakeHttp({BA + '/pc/v6/jobs': listing, BA + '/pc/v4/jobdetails/': BA_DETAIL})
        assert main(['search'] + (['--full'] if full else []), settings=settings, http=h) == 0
        counts.append(sum('/pc/v6/jobs' in c[0] for c in h.calls))
        output = capsys.readouterr().out
        assert 'Praktikum FPGA' in output
        assert ('PARTIAL:' in output) is (not full)
        row = conn.execute('SELECT ok,error FROM source_runs').fetchone()
        assert row['ok'] == int(full)
    assert counts == [40, 55]


def test_saved_matches_print_before_first_online_request(tmp_path, capsys):
    settings, conn = make_env(tmp_path)
    from datetime import date
    inbox_file = settings.project_root / 'private' / 'job_inbox' / 'fpga.txt'
    text = inbox_file.read_text(encoding='utf-8')
    inbox_file.write_text('Posted: ' + date.today().isoformat() + '\n' + text, encoding='utf-8')
    run_discovery(conn, CONFIG, fake(), settings.project_root, only=['manual'])
    cfg = settings.project_root / 'config'
    cfg.mkdir()
    (cfg / 'search.toml').write_text(
        '[sources.greenhouse]\nenabled=true\nboards=[{token="exampleco",company="ExampleCo"}]\n',
        encoding='utf-8')
    class CheckHttp(FakeHttp):
        def get_json(self, *args, **kwargs):
            output = capsys.readouterr().out
            assert 'SAVED MATCHES (not freshly verified)' in output
            assert 'FPGA Working Student' in output
            return super().get_json(*args, **kwargs)
    assert main(['search'], settings=settings, http=CheckHttp({GH_URL: GH_JOBS})) == 0


def test_budget_starts_when_worker_begins(monkeypatch):
    from careerpilot.jobs.connectors import base
    now = [0.0]
    monkeypatch.setattr(base.time, 'monotonic', lambda: now[0])
    class Dummy(Connector):
        def fetch(self):
            return []
    source = Dummy(None, {'max_seconds': 10})
    now[0] = 100.0  # time spent in the executor queue
    source.start_fetch()
    assert not source.over_budget()
    now[0] = 110.0
    assert source.over_budget()


def test_workday_stops_inside_tenant_query_loop_when_budget_expires():
    from careerpilot.jobs.connectors.workday import WorkdayConnector
    class TimedHttp(FakeHttp):
        def post_json(self, *args, **kwargs):
            result = super().post_json(*args, **kwargs)
            source.over_budget = lambda: True
            return result
    url = 'https://example.wd3.myworkdayjobs.com/wday/cxs/example/Jobs'
    http = TimedHttp({url + '/jobs': {'total': 0, 'jobPostings': []}})
    source = WorkdayConnector(http, {'tenants': [{'base': url, 'company': 'Example',
                                 'facets': {'country': ['de']}}],
                                 'queries': ['Internship', 'Masterarbeit', 'Praktikum']})
    assert source.fetch() == []
    assert len(http.calls) == 1
    assert any('time budget' in note for note in source.notes)


def test_smartrecruiters_retains_listings_when_one_detail_fails():
    url = 'https://api.smartrecruiters.com/v1/companies/Example/postings'
    http = FakeHttp({url: {'totalFound': 1, 'content': [
        {'id': '1', 'name': 'FPGA Internship', 'location': {'country': 'de'}}]}})
    # Do not let the broad listing prefix accidentally serve a detail request.
    original = http.get_json
    def get_json(target, *args, **kwargs):
        if target.endswith('/1'):
            raise OSError('detail temporarily unavailable')
        return original(target, *args, **kwargs)
    http.get_json = get_json
    source = SmartRecruitersConnector(http, {'companies': [{'id': 'Example', 'company': 'Example'}]})
    assert len(source.fetch()) == 1
    assert source.counters['details_failed'] == 1
    assert source.notes


def test_preview_prefers_recent_and_keeps_old_unknown_out_of_queue(tmp_path, capsys):
    from datetime import datetime, timedelta, timezone
    from careerpilot.cli import _print_search_matches
    from careerpilot.jobs.store import save_job
    from careerpilot.jobs.models import RawJob
    from careerpilot.matching.scorer import score_jobs
    settings, conn = make_env(tmp_path)
    now = datetime.now(timezone.utc)
    ids = {}
    for label, days in [('Recent',2), ('Fallback',12), ('Old',60), ('Unknown',None), ('FullTime',2)]:
        posted = (now-timedelta(days=days)).isoformat() if days is not None else None
        job = RawJob(source='manual', title='FPGA Internship ' + label,
                     company=label, description='VHDL Python C', country='DE',
                     job_type='full_time' if label == 'FullTime' else 'internship',
                     posted_at=posted, date_source='test:publication' if posted else None)
        ids[label], _ = save_job(conn, job, ['vhdl','python'])
    score_jobs(conn, list(ids.values()))
    _print_search_matches(conn, label='TEST')
    output = capsys.readouterr().out
    assert 'FPGA Internship Recent' in output
    assert 'FPGA Internship FullTime' not in output
    assert 'FPGA Internship Fallback' not in output
    assert 'FPGA Internship Old' not in output and 'FPGA Internship Unknown' not in output
    _print_search_matches(conn, [ids['Fallback'],ids['Old'],ids['Unknown']], label='FALLBACK')
    output = capsys.readouterr().out
    assert '8-30 days fallback' in output and 'FPGA Internship Fallback' in output
    assert 'FPGA Internship Old' not in output and 'FPGA Internship Unknown' not in output
    assert 'FPGA Internship FullTime' not in output
    assert conn.execute('SELECT COUNT(*) FROM jobs').fetchone()[0] == 5

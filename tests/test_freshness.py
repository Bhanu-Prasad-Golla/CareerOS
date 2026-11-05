"""Freshness, posting-date verification and freshness-aware ranking."""

from datetime import datetime, timedelta, timezone

import pytest

from careerpilot.cli import main
from careerpilot.jobs.connectors.bundesagentur import parse_bundesagentur
from careerpilot.jobs.discovery import run_discovery
from careerpilot.jobs.freshness import (
    day_bounds_utc,
    deadline_status,
    freshness,
    parse_timestamp,
    to_berlin,
)
from careerpilot.jobs.models import RawJob
from careerpilot.jobs.ranking import rank_rows
from careerpilot.jobs.store import save_job
from tests.fakes import FakeHttp

UTC = timezone.utc
NOW = datetime(2026, 11, 3, 21, 0, tzinfo=UTC)          # 22:00 in Berlin (CET, UTC+1)


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- parsing / time zones
@pytest.mark.parametrize("value, expected", [
    ("2026-11-03T10:00:00Z", ("2026-11-03T10:00:00Z", "datetime")),
    ("2026-11-03T12:00:00+02:00", ("2026-11-03T10:00:00Z", "datetime")),
    ("2026-11-03T11:00:00.776", ("2026-11-03T10:00:00Z", "datetime")),    # naive = Berlin CET
    ("2026-07-01T12:00:00", ("2026-07-01T10:00:00Z", "datetime")),        # naive = Berlin CEST
    ("2026-11-03", ("2026-11-03", "date")),
    ("Tue, 03 Nov 2026 10:00:00 GMT", ("2026-11-03T10:00:00Z", "datetime")),
    (1793700000000, ("2026-11-03T10:00:00Z", "datetime")),                # epoch ms
    ("", (None, None)), (None, (None, None)), ("soon", (None, None)),
    ("2026-02-30", (None, None)),
])
def test_parse_timestamp(value, expected):
    assert parse_timestamp(value) == expected


def test_display_in_berlin_time_with_dst():
    assert to_berlin("2026-07-01T10:00:00Z") == "2026-07-01 12:00 CEST"
    assert to_berlin("2026-11-03T10:00:00Z") == "2026-11-03 11:00 CET"
    assert to_berlin("2026-11-03", "date") == "2026-11-03 (date only)"
    assert to_berlin(None) == "unknown"


def test_berlin_day_bounds_across_dst_changes():
    s, e = day_bounds_utc("2026-03-29")                   # spring forward: 23-hour day
    assert (e - s) == timedelta(hours=23) and s.hour == 23
    s, e = day_bounds_utc("2026-10-25")                   # fall back: 25-hour day
    assert (e - s) == timedelta(hours=25) and s.hour == 22


# ---------------------------------------------------------------- priorities & boundaries
@pytest.mark.parametrize("age, priority", [
    (timedelta(0), "P1"), (timedelta(hours=24), "P1"),
    (timedelta(hours=24, seconds=1), "P2"), (timedelta(hours=48), "P2"),
    (timedelta(hours=48, seconds=1), "P3"), (timedelta(days=7), "P3"),
    (timedelta(days=7, seconds=1), "P4"), (timedelta(days=14), "P4"),
    (timedelta(days=14, seconds=1), "P5"), (timedelta(days=90), "P5"),
])
def test_priority_boundaries_for_exact_timestamps(age, priority):
    assert freshness(iso(NOW - age), "datetime", NOW).priority == priority


def test_missing_date_is_unknown_not_guessed():
    f = freshness(None, None, NOW)
    assert (f.priority, f.label, f.note) == ("Unknown", "unknown", "Posting date unknown")


def test_future_timestamps_are_unreliable_but_small_skew_tolerated():
    assert freshness(iso(NOW + timedelta(hours=2)), "datetime", NOW).priority == "Unknown"
    skew = freshness(iso(NOW + timedelta(minutes=5)), "datetime", NOW)
    assert skew.priority == "P1" and skew.age_max_h == 0
    assert freshness("2026-11-05", "date", NOW).priority == "Unknown"


def test_date_only_today_is_p1_yesterday_is_conservatively_p2():
    today = freshness("2026-11-03", "date", NOW)            # Berlin 22:00 on Nov 3
    assert today.priority == "P1" and today.age_min_h == 0 and today.age_max_h == 22
    yesterday = freshness("2026-11-02", "date", NOW)
    assert yesterday.priority == "P2"                        # could be up to 46 h old


def test_date_only_near_berlin_midnight():
    just_before = datetime(2026, 11, 3, 22, 59, tzinfo=UTC)  # 23:59 Berlin, same day
    assert freshness("2026-11-03", "date", just_before).priority == "P1"
    just_after = datetime(2026, 11, 3, 23, 10, tzinfo=UTC)   # 00:10 Berlin, next day
    f = freshness("2026-11-03", "date", just_after)
    assert f.priority == "P2" and f.age_max_h > 24           # not proven within 24 h


# ---------------------------------------------------------------- reposts / evidence
def test_bundesagentur_repost_keeps_original_publication_date():
    item = {"stellenangebotsTitel": "Praktikum Elektrotechnik", "firma": "Ex GmbH",
            "referenznummer": "1", "datumErsteVeroeffentlichung": "2026-10-01",
            "veroeffentlichungszeitraum": {"von": "2026-11-03"},
            "aenderungsdatum": "2026-11-03T08:08:26.776"}
    job = parse_bundesagentur({"ergebnisliste": [item]})[0]
    assert job.posted_at == "2026-10-01" and job.republished_at == "2026-11-03"
    assert job.date_source == "bundesagentur:datumErsteVeroeffentlichung"
    assert freshness("2026-10-01", "date", NOW).priority == "P5"     # NOT new


def _job(**kw):
    base = dict(source="bundesagentur", title="Praktikum Elektrotechnik", company="Ex GmbH",
                location="Bremen", url=None)
    base.update(kw)
    return RawJob(**base)


def test_store_normalises_and_keeps_dates_separate(conn):
    jid, _ = save_job(conn, _job(posted_at="2026-11-03T11:00:00", date_source="x:created",
                                 source_updated_at="2026-11-03T12:00:00",
                                 republished_at="2026-11-03"), [])
    row = conn.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
    assert (row["posted_at"], row["posted_precision"], row["date_source"]) == (
        "2026-11-03T10:00:00Z", "datetime", "x:created")
    assert row["source_updated_at"] == "2026-11-03T11:00:00Z"
    assert row["republished_at"] == "2026-11-03"


def test_merge_keeps_earliest_original_date(conn):
    jid, _ = save_job(conn, _job(source="a", posted_at="2026-11-03T08:00:00Z",
                                 date_source="a:x"), [])
    save_job(conn, _job(source="b", posted_at="2026-10-20", date_source="b:y"), [])  # older
    save_job(conn, _job(source="c", posted_at="2026-11-03T20:00:00Z",
                        date_source="c:z"), [])                                      # repost
    row = conn.execute("SELECT posted_at, date_source FROM jobs WHERE id=?", (jid,)).fetchone()
    assert tuple(row) == ("2026-10-20", "b:y")


def test_merge_prefers_precise_timestamp_on_same_day(conn):
    jid, _ = save_job(conn, _job(source="a", posted_at="2026-11-03", date_source="a:d"), [])
    save_job(conn, _job(source="b", posted_at="2026-11-03T09:30:00Z", date_source="b:t"), [])
    row = conn.execute("SELECT posted_at, posted_precision FROM jobs WHERE id=?",
                       (jid,)).fetchone()
    assert tuple(row) == ("2026-11-03T09:30:00Z", "datetime")


def test_update_date_never_becomes_publication_date(conn):
    jid, _ = save_job(conn, _job(source_updated_at="2026-11-03T20:00:00Z"), [])
    row = conn.execute("SELECT posted_at FROM jobs WHERE id=?", (jid,)).fetchone()
    assert row[0] is None


# ---------------------------------------------------------------- ranking
def _row(i, category, score, posted, job_type="internship", deadline=None):
    return {"id": i, "category": category, "score": score, "posted_at": posted,
            "posted_precision": "datetime" if posted and "T" in posted else "date",
            "deadline": deadline, "job_type": job_type, "details": "{}"}


def test_fresh_job_never_outranks_better_category():
    rows = [_row(1, "C", 99, iso(NOW - timedelta(hours=1))),     # brand new, stretch
            _row(2, "A", 60, iso(NOW - timedelta(days=30)))]     # old, strong
    assert [x.row["id"] for x in rank_rows(rows, NOW)] == [2, 1]


def test_freshness_reorders_only_within_category_and_is_bounded():
    rows = [_row(1, "A", 85, iso(NOW - timedelta(days=30))),     # P5: 85
            _row(2, "A", 80, iso(NOW - timedelta(hours=3))),     # P1: 80 + 10 = 90
            _row(3, "A", 96, iso(NOW - timedelta(days=30)))]     # P5: 96 beats fresh 90
    assert [x.row["id"] for x in rank_rows(rows, NOW)] == [3, 2, 1]


def test_deadline_bonus_and_passed_deadline():
    assert deadline_status("2026-11-08", NOW) == (5, 5)    # until end of Nov 8, Berlin
    assert deadline_status("2026-11-15", NOW)[1] == 2
    days, bonus = deadline_status("2026-11-01", NOW)
    assert days < 0 and bonus == 0
    assert deadline_status(None, NOW) == (None, 0)


def test_priority_types_stay_before_full_time_within_category():
    rows = [_row(1, "A", 95, iso(NOW - timedelta(hours=1)), job_type="full_time"),
            _row(2, "A", 70, iso(NOW - timedelta(days=20)), job_type="werkstudent")]
    assert [x.row["id"] for x in rank_rows(rows, NOW)] == [2, 1]


# ---------------------------------------------------------------- scan & dashboard
def test_scan_overrides_and_minimum_interval(conn, settings):
    http = FakeHttp({"https://rest.arbeitsagentur.de/": {"ergebnisliste": []}})
    cfg = {"sources": {"bundesagentur": {"enabled": True, "queries": ["Praktikum"],
                                         "offer_types": ["job"]}}}
    reports, _ = run_discovery(conn, cfg, http, settings.project_root,
                               overrides={"bundesagentur": {"published_within_days": 1}},
                               min_interval_hours=3.5)
    assert reports[0].error is None and http.calls[0][1]["veroeffentlichtseit"] == 1
    calls = len(http.calls)
    reports, _ = run_discovery(conn, cfg, http, settings.project_root, min_interval_hours=3.5)
    assert reports[0].skipped and len(http.calls) == calls          # no new requests


def test_dashboard_new_24h_filter(settings, conn, capsys):
    from datetime import datetime as dt
    from careerpilot.matching.scorer import score_jobs
    now = dt.now(UTC)
    fresh, _ = save_job(conn, _job(title="Praktikum Elektrotechnik Neu",
                                   posted_at=iso(now - timedelta(hours=2)),
                                   date_source="t"), [])
    old, _ = save_job(conn, _job(title="Praktikum Elektrotechnik Alt", location="Ulm",
                                 posted_at=iso(now - timedelta(days=10)),
                                 date_source="t"), [])
    nodate, _ = save_job(conn, _job(title="Praktikum Elektrotechnik X", location="Kiel"), [])
    conn.commit()
    score_jobs(conn)
    conn.execute("UPDATE job_matches SET category = 'B'")
    conn.commit()
    capsys.readouterr()
    assert main(["dashboard", "--new-24h"], settings=settings) == 0
    out = capsys.readouterr().out
    assert "NEW JOBS — LAST 24 HOURS" in out and "Neu" in out
    assert "Alt" not in out and "Elektrotechnik X" not in out
    main(["dashboard", "--priority", "Unknown"], settings=settings)
    out = capsys.readouterr().out
    assert "Elektrotechnik X" in out and "not prepared" in out and "none" in out

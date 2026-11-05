import json

from careerpilot.jobs.liveness import check_live


class _R:
    def __init__(self, status, body):
        self.status, self._b = status, body

    def read(self):
        return self._b


def _job(**kw):
    base = {"source": "bundesagentur", "external_id": "x-1-S", "url": "", "title": "T",
            "company": "Some GmbH"}
    return {**base, **kw}


def test_smartrecruiters_inactive_is_closed_and_active_is_live():
    job = _job(source="smartrecruiters", external_id="123",
               url="https://jobs.smartrecruiters.com/BoschGroup/123-x")
    closed = check_live(job, opener=lambda r, timeout: _R(200, b'{"active": false}'))
    assert closed.verdict == "closed"
    live = check_live(job, opener=lambda r, timeout: _R(200, b'{"active": true, "applyUrl": "u"}'))
    assert live.verdict == "live" and live.apply_url == "u"


def test_bmw_job_must_be_in_bmw_feed_not_only_on_job_board():
    title = "Praktikant Fahrzeugfunktionen und Datenanalyse (w/m/x)"
    feed = ("<rss><item><title><![CDATA[Praktikant Fahrzeugfunktionen und Datenanalyse (w/m/x) "
            "(München, BY, DE, 80809)]]></title><link>https://jobs.bmwgroup.com/job/1/?x=1"
            "</link></item></rss>").encode()

    def opener(req, timeout, feed=feed):
        if "arbeitsagentur" in req.full_url:
            return _R(200, json.dumps({"stellenangebotsTitel": title}).encode())
        return _R(200, feed)

    job = _job(company="BMW AG", title=title)
    res = check_live(job, opener=opener)
    assert res.verdict == "live" and res.apply_url == "https://jobs.bmwgroup.com/job/1/"
    empty = check_live(job, opener=lambda r, timeout: _R(200, json.dumps(
        {"stellenangebotsTitel": title}).encode()) if "arbeitsagentur" in r.full_url
        else _R(200, b"<rss></rss>"))
    assert empty.verdict == "closed"


def test_job_board_only_is_unknown_and_missing_listing_is_closed():
    on_board = check_live(_job(), opener=lambda r, timeout: _R(200, b'{"stellenangebotsTitel": "T"}'))
    assert on_board.verdict == "unknown"
    gone = check_live(_job(), opener=lambda r, timeout: _R(200, b"{}"))
    assert gone.verdict == "closed"

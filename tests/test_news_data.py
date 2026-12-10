"""Offline tests for publication dates, source isolation and last-success fallback."""

import copy
import json
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

import requests

import news_data as news


NOW = datetime(2026, 12, 10, 16, 0, tzinfo=timezone.utc)
FED_URL = "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261209a.htm"
RSS = f"""<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0"><channel>
<item><title>Federal Reserve issues FOMC statement</title><link>{FED_URL}</link>
<description><![CDATA[<p>FOMC statement</p>]]></description>
<pubDate>Wed, 09 Dec 2026 19:00:00 GMT</pubDate></item>
<item><title>Implementation Note</title><link>{FED_URL.replace('a.htm','a1.htm')}</link>
<pubDate>Wed, 09 Dec 2026 19:00:00 GMT</pubDate></item>
<item><title>Undated announcement</title><link>{FED_URL}?bad=1</link></item>
<item><title>Fake source</title><link>https://federalreserve.gov.evil.test/a</link>
<pubDate>Wed, 09 Dec 2026 19:00:00 GMT</pubDate></item>
</channel></rss>"""


def article(day="2026-12-09T19:00:00+00:00", url=FED_URL):
    return news._article("Decisión de la Fed", "Comunicado oficial del FOMC.", "Fed", url,
                         datetime.fromisoformat(day), "Estados Unidos")


class ParserTests(unittest.TestCase):
    def test_rss_keeps_original_aware_date_and_skips_duplicate_note(self):
        articles = news.parse_fed_rss(RSS)["articles"]
        self.assertEqual(len(articles), 1)
        self.assertEqual(articles[0]["published_at"], "2026-12-09T19:00:00+00:00")
        self.assertEqual(articles[0]["category"], "Tasas de interés")
        self.assertNotIn("change_bp", articles[0])

    def test_rss_does_not_invent_timezone(self):
        ambiguous = RSS.replace("19:00:00 GMT", "19:00:00")
        self.assertEqual(news.parse_fed_rss(ambiguous)["articles"], [])

    def test_explicit_fed_rate_change_and_fraction_are_extracted(self):
        text = """<html><p>The Committee decided to raise the target range for the
        federal funds rate by 1/4 percentage point to 4 to 4-1/4 percent.</p></html>"""
        decision = news.extract_fed_decision(text)
        self.assertEqual(decision["change_bp"], 25)
        self.assertEqual(decision["actual_upper_pct"], 4.25)
        self.assertIn("25 pb", decision["title"])
        self.assertNotIn("consensus", decision)

    def test_fed_cut_and_hold_have_correct_sign(self):
        cut = news.extract_fed_decision("<p>The Committee decided to lower the target range for the federal funds rate by 1/2 percentage point to 4-1/2 to 4-3/4 percent.</p>")
        hold = news.extract_fed_decision("<p>The Committee decided to maintain the target range for the federal funds rate at 4-1/4 to 4-1/2 percent.</p>")
        self.assertEqual(cut["change_bp"], -50)
        self.assertEqual(hold["change_bp"], 0)
        self.assertEqual(hold["actual_lower_pct"], 4.25)

    def test_unicode_mixed_fractions_are_not_concatenated(self):
        decision = news.extract_fed_decision("<p>The Committee decided to maintain the target range for the federal funds rate at 4¼ to 4½ percent.</p>")
        self.assertEqual(decision["actual_lower_pct"], 4.25)
        self.assertEqual(decision["actual_upper_pct"], 4.5)

    def test_forecast_or_incomplete_sentence_is_not_a_decision(self):
        self.assertEqual(news.extract_fed_decision("<p>Participants expected a rate of 4.25 percent.</p>"), {})
        self.assertEqual(news.extract_fed_decision("<p>The Committee decided to maintain the target range for the federal funds rate.</p>"), {})

    def test_fed_calendar_uses_end_day_and_explicit_year(self):
        fixture = """<html><h4>2024 FOMC Meetings</h4><div class="fomc-meeting">
        <div class="fomc-meeting__month">Apr/May</div><div class="fomc-meeting__date">30-1*</div>
        </div><h4>2027 FOMC Meetings</h4><div class="fomc-meeting">
        <div class="fomc-meeting__month">January</div><div class="fomc-meeting__date">26–27</div>
        </div></html>"""
        events = news.parse_fed_calendar(fixture)["events"]
        self.assertEqual([event["event_date"] for event in events], ["2024-05-01", "2027-01-27"])
        self.assertTrue(all(not event["time_known"] and "event_at" not in event for event in events))

    def test_bcch_calendar_two_day_meetings_and_footer(self):
        fixture = """<html><h2>Calendario de Política Monetaria 2026</h2>
        <h3>Reuniones de Política Monetaria (RPM) 2026</h3><ul>
        <li>26 y 27 de enero</li><li>15 de diciembre</li></ul>
        <h3>Informes de Política Monetaria (IPoM) 2026</h3><ul><li>16 de diciembre</li></ul>
        <h2>Calendario de Política Monetaria 2027</h2>
        <h3>Reuniones de Política Monetaria (RPM) 2027</h3><ul><li>Lunes 25 y martes 26 de enero</li></ul>
        <h3>Enlaces</h3><ul><li>25 de marzo</li><li>Biblioteca</li></ul></html>"""
        events = news.parse_bcch_calendar(fixture)["events"]
        self.assertEqual([event["event_date"] for event in events], ["2026-01-27", "2026-12-15", "2026-12-16", "2027-01-26"])
        self.assertEqual(events[2]["category"], "Proyecciones")
        self.assertTrue(all(not event["time_known"] for event in events))

    def test_bcch_news_card_dates_and_relevance(self):
        fixture = """<html><section><article><p>Prensa</p><h3>Imacec octubre 2026</h3>
        <p>01 diciembre 2026</p><a href="/web/banco-central/contenido/-/detalle/prensa/imacec">Ver más</a></article>
        <article><p>Prensa</p><h3>Banco Central lanza campaña de Navidad</h3><p>09 diciembre 2026</p>
        <a href="/web/banco-central/contenido/-/detalle/prensa/campana">Ver más</a></article></section></html>"""
        items = news.parse_bcch_news(fixture)["articles"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "Imacec octubre 2026")
        self.assertEqual(items[0]["published_at"], "2026-12-01T00:00:00-03:00")
        self.assertFalse(items[0]["time_known"])
        self.assertEqual(items[0]["category"], "Actividad")

    def test_bcch_summary_extracts_reported_value_without_adding_consensus(self):
        fixture = """<html><main><p>El Banco Central publicó la encuesta de expectativas de las empresas correspondiente al trimestre móvil.</p>
        <p>Las medianas de las expectativas de inflación de las empresas a 12 y 24 meses se mantienen en 4% y 3,5% respectivamente.</p></main></html>"""
        summary = news.extract_bcch_summary(fixture)
        self.assertIn("4% y 3,5%", summary["summary"])
        self.assertNotIn("consenso del mercado", summary["summary"])
        self.assertEqual(summary["summary_kind"], "Extracto de fuente oficial")

    def test_bls_ics_timezone_folded_lines_and_unknown_time(self):
        fixture = """BEGIN:VCALENDAR
BEGIN:VEVENT
DTSTART;TZID=US/Eastern:20261210T083000
SUMMARY:Consumer Price Index
  - November 2026
URL:https://www.bls.gov/news.release/cpi.htm
END:VEVENT
BEGIN:VEVENT
DTSTART:20261211T083000
SUMMARY:Producer Price Index
END:VEVENT
BEGIN:VEVENT
DTSTART;VALUE=DATE:20261215
SUMMARY:Employment Situation
END:VEVENT
BEGIN:VEVENT
DTSTART:20261216T133000Z
SUMMARY:Job Openings and Labor Turnover
END:VEVENT
END:VCALENDAR"""
        events = news.parse_bls_calendar(fixture)["events"]
        self.assertEqual(len(events), 4)
        self.assertEqual(events[0]["event_at"], "2026-12-10T10:30:00-03:00")
        self.assertFalse(events[1]["time_known"])
        self.assertNotIn("event_at", events[1])
        self.assertFalse(events[2]["time_known"])
        self.assertEqual(events[3]["event_at"], "2026-12-16T10:30:00-03:00")


class FilteringTests(unittest.TestCase):
    def test_week_and_month_use_chile_not_utc(self):
        self.assertEqual(news.get_period_bounds("Esta semana", "2026-12-07T01:00:00+00:00"),
                         (date(2026, 11, 30), date(2026, 12, 6)))
        self.assertEqual(news.get_period_bounds("Este mes", "2026-12-01T01:00:00+00:00"),
                         (date(2026, 11, 1), date(2026, 11, 30)))
        self.assertEqual(news.get_period_bounds("Últimos 7 días", NOW),
                         (date(2026, 12, 4), date(2026, 12, 10)))

    def test_filters_inclusive_local_day_and_country_without_mutating(self):
        items = [article("2026-12-10T01:00:00+00:00"), article("2026-12-10T12:00:00+00:00", FED_URL + "?v=2")]
        original = copy.deepcopy(items)
        result = news.filter_articles(items, date(2026, 12, 9), date(2026, 12, 9), "Estados Unidos")
        self.assertEqual(len(result), 1)
        self.assertEqual(items, original)
        self.assertEqual(news.filter_articles(items, date(2026, 12, 9), date(2026, 12, 10), "Chile"), [])

    def test_future_news_and_duplicate_tracking_urls_are_removed(self):
        items = [article(), article(url=FED_URL + "?utm_source=test#top"),
                 article("2026-12-11T19:00:00+00:00", FED_URL + "?future=1")]
        result = news._deduplicate_articles(items, NOW)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["url"], FED_URL)


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.source = news._Source("fed_news", "Fed", news.FED_RSS_URL, news.parse_fed_rss)
        self.payload = {"articles": [article()], "events": []}
        self.patch_cache = patch.object(news, "CACHE_DIR", self.directory / "cache")
        self.patch_snapshot = patch.object(news, "SNAPSHOT_PATH", self.directory / "snapshot.json")
        self.patch_cache.start()
        self.patch_snapshot.start()

    def tearDown(self):
        self.patch_cache.stop()
        self.patch_snapshot.stop()
        self.temp.cleanup()

    def test_success_is_atomic_and_error_preserves_last_success(self):
        with patch.object(news, "_fetch", return_value=self.payload):
            _, initial = news._load_source(self.source, True, NOW)
        self.assertEqual(initial["status"], "fresh")
        previous_bytes = (news.CACHE_DIR / "fed_news.json").read_bytes()
        later = datetime(2026, 12, 11, 16, tzinfo=timezone.utc)
        with patch.object(news, "_fetch", side_effect=requests.Timeout):
            payload, status = news._load_source(self.source, True, later)
        self.assertEqual(status["status"], "cache")
        self.assertTrue(status["stale"])
        self.assertEqual(status["fetched_at"], NOW.isoformat())
        self.assertEqual(status["checked_at"], later.isoformat())
        self.assertEqual(payload["articles"][0]["published_at"], self.payload["articles"][0]["published_at"])
        self.assertEqual((news.CACHE_DIR / "fed_news.json").read_bytes(), previous_bytes)
        self.assertEqual(list(news.CACHE_DIR.glob("*.tmp")), [])

    def test_recent_cache_avoids_download_and_is_not_claimed_fresh(self):
        news._write_cache(news.CACHE_DIR / "fed_news.json", {"version": 1, "fetched_at": NOW.isoformat(), "payload": self.payload})
        with patch.object(news, "_fetch") as fetch:
            _, status = news._load_source(self.source, False, NOW)
        fetch.assert_not_called()
        self.assertEqual(status["status"], "cache")
        self.assertFalse(status["stale"])

    def test_broken_cache_does_not_hide_source_failure(self):
        news.CACHE_DIR.mkdir()
        (news.CACHE_DIR / "fed_news.json").write_text("{broken", encoding="utf-8")
        with patch.object(news, "_fetch", side_effect=requests.Timeout):
            payload, status = news._load_source(self.source, True, NOW)
        self.assertEqual(payload, {"articles": [], "events": []})
        self.assertEqual(status["status"], "error")
        self.assertIsNone(status["fetched_at"])

    def test_structurally_invalid_cache_is_ignored(self):
        news._write_cache(news.CACHE_DIR / "fed_news.json", {
            "version": 1, "fetched_at": NOW.isoformat(),
            "payload": {"articles": ["broken"], "events": []},
        })
        with patch.object(news, "_fetch", return_value=self.payload) as fetch:
            payload, status = news._load_source(self.source, False, NOW)
        fetch.assert_called_once()
        self.assertEqual(status["status"], "fresh")
        self.assertEqual(payload, self.payload)

    def test_bundled_snapshot_is_labelled_and_cannot_leak_future_verification(self):
        snapshot = {"sources": {"fed_news": {"verified_on": "2026-12-10", "payload": self.payload}}}
        news.SNAPSHOT_PATH.write_text(json.dumps(snapshot), encoding="utf-8")
        with patch.object(news, "_fetch", side_effect=requests.Timeout):
            payload, status = news._load_source(self.source, True, NOW)
            _, earlier = news._load_source(self.source, True, datetime(2026, 12, 9, tzinfo=timezone.utc))
        self.assertEqual(len(payload["articles"]), 1)
        self.assertEqual(status["fallback_origin"], "bundled_snapshot")
        self.assertTrue(status["stale"])
        self.assertIsNone(status["fetched_at"])
        self.assertEqual(status["verified_on"], "2026-12-10")
        self.assertEqual(earlier["status"], "error")

    def test_atomic_write_failure_keeps_previous_file(self):
        path = news.CACHE_DIR / "test.json"
        news._write_cache(path, {"old": True})
        with patch.object(news.os, "replace", side_effect=OSError("test failure")):
            with self.assertRaises(OSError):
                news._write_cache(path, {"new": True})
        self.assertEqual(json.loads(path.read_text()), {"old": True})
        self.assertEqual(list(news.CACHE_DIR.glob("*.tmp")), [])

    def test_one_unavailable_source_does_not_abort_other_sources(self):
        good = self.source
        bad = news._Source("unavailable", "Unavailable", news.BLS_CALENDAR_URL, news.parse_bls_calendar)
        def fake_fetch(spec, now):
            if spec.id == "unavailable":
                raise requests.Timeout()
            return self.payload
        with patch.object(news, "SOURCES", (good, bad)), patch.object(news, "_fetch", side_effect=fake_fetch):
            result = news.load_news_context(True, NOW)
        self.assertEqual(len(result["articles"]), 1)
        self.assertEqual([s["status"] for s in result["source_status"]], ["fresh", "error"])
        self.assertEqual(result["source_status"][0]["article_count"], 1)


if __name__ == "__main__":
    unittest.main()

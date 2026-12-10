import unittest
from datetime import date, datetime, timezone

import pandas as pd

from context_tools import (expectations_at_cutoff, filter_news, local_date,
                           period_bounds, probability_comparison, probabilities_at_cutoff,
                           publication_bound, validate_probability_csv)
from reporting import build_html_report, csv_bytes, safe_url


def observation(period, horizon="IPC diciembre", target="2026-12", publication=None, precision="day", **extra):
    return {"id": f"{period}-{horizon}", "source_id": "eee_ipc", "survey": "EEE", "indicator": "IPC",
            "survey_period": period, "horizon": horizon, "target_period": target,
            "publication_date": publication or period + "-10", "publication_precision": precision, **extra}


class CutoffTests(unittest.TestCase):
    def test_news_order_normalizes_timezones(self):
        articles = [{"published_at": "2026-12-09T17:00:00Z", "country": "Chile", "title": "Earlier"},
                    {"published_at": "2026-12-09T15:00:00-03:00", "country": "Chile", "title": "Later"}]
        result = filter_news(articles, date(2026, 12, 9), date(2026, 12, 9))
        self.assertEqual([r["title"] for r in result], ["Later", "Earlier"])

    def test_news_uses_chile_day_and_inclusive_filters(self):
        # 02:00 UTC = 23:00 del día anterior en Santiago en diciembre.
        articles = [{"published_at": "2026-12-10T02:00:00Z", "country": "Chile", "title": "A"},
                    {"published_at": "2026-12-10T15:00:00Z", "country": "Chile", "title": "B"}]
        got = filter_news(articles, date(2026, 12, 9), date(2026, 12, 9))
        self.assertEqual([a["title"] for a in got], ["A"])
        self.assertEqual(local_date("invalid"), None)
        self.assertEqual(period_bounds("Esta semana", date(2026, 12, 10)), (date(2026, 12, 7), date(2026, 12, 10)))

    def test_month_precision_cannot_be_used_as_first_day(self):
        item = observation("2026-10", publication="2026-10", precision="month")
        self.assertEqual(publication_bound(item), date(2026, 10, 31))
        payload = {"history": [item], "observations": []}
        self.assertEqual(expectations_at_cutoff(payload, date(2026, 10, 9), date(2026, 12, 10)), [])

    def test_historical_cut_keeps_whole_latest_edition_and_no_discontinued_horizon(self):
        old = observation("2026-10", horizon="IPC diciembre 2026")
        prior = observation("2026-11", horizon="IPC diciembre 2027", target="2027-12")
        future = observation("2026-12", horizon="IPC diciembre 2027", target="2027-12")
        payload = {"history": [old, prior, future], "observations": [future]}
        got = expectations_at_cutoff(payload, date(2026, 11, 20), date(2026, 12, 10))
        self.assertEqual([x["id"] for x in got], [prior["id"]])

    def test_current_month_precision_is_explicitly_allowed_only_for_today(self):
        item = observation("2026-12", publication="2026-12", precision="month")
        payload = {"observations": [item], "history": [item]}
        self.assertEqual(expectations_at_cutoff(payload, date(2026, 12, 10), date(2026, 12, 10)), [item])
        self.assertEqual(expectations_at_cutoff(payload, date(2026, 12, 9), date(2026, 12, 10)), [])


class ProbabilityTests(unittest.TestCase):
    def csv(self, rows):
        return "meeting_date,as_of,target_lower,target_upper,probability,source_url\n" + rows

    def test_valid_two_captures_compare_same_meeting_in_percentage_points(self):
        data = self.csv("2027-01-27,2026-12-09T10:00:00-03:00,4,4.25,70,https://example.org/source\n"
                        "2027-01-27,2026-12-09T10:00:00-03:00,4.25,4.5,30,https://example.org/source\n"
                        "2027-01-27,2026-12-10T10:00:00-03:00,4,4.25,60,https://example.org/source\n"
                        "2027-01-27,2026-12-10T10:00:00-03:00,4.25,4.5,40,https://example.org/source\n")
        frame = validate_probability_csv(data)
        result = probability_comparison(frame, "2027-01-27")
        self.assertEqual(result["Cambio (pp)"].tolist(), [-10, 10])

    def test_unknown_hour_invalid_total_and_nonfinite_rejected(self):
        cases = ["2027-01-27,2026-12-09,4,4.25,100,https://example.org/source\n",
                 "2027-01-27,2026-12-09T10:00:00Z,4,4.25,80,https://example.org/source\n",
                 "2027-01-27,2026-12-09T10:00:00Z,4,inf,100,https://example.org/source\n"]
        for row in cases:
            with self.subTest(row=row), self.assertRaises(ValueError):
                validate_probability_csv(self.csv(row))

    def test_overlapping_ranges_and_duplicate_rows_rejected(self):
        for upper, low in [(4.5, 4.25), (4.25, 4)]:
            with self.subTest(upper=upper, low=low), self.assertRaises(ValueError):
                validate_probability_csv(self.csv(
                    f"2027-01-27,2026-12-09T10:00:00Z,4,{upper},50,https://example.org/source\n"
                    f"2027-01-27,2026-12-09T10:00:00Z,{low},4.5,50,https://example.org/source\n"))

    def test_an_omitted_range_is_not_zero(self):
        frame = validate_probability_csv(self.csv(
            "2027-01-27,2026-12-09T10:00:00Z,4,4.25,100,https://example.org/source\n"
            "2027-01-27,2026-12-10T10:00:00Z,4.25,4.5,100,https://example.org/source\n"))
        result = probability_comparison(frame, "2027-01-27")
        self.assertTrue(result["Cambio (pp)"].isna().all())

    def test_future_capture_rejected_and_historical_cutoff_preserves_chile_date(self):
        now = datetime(2026, 12, 10, 20, tzinfo=timezone.utc)
        with self.assertRaisesRegex(ValueError, "futuro"):
            validate_probability_csv(self.csv("2027-01-27,2027-01-20T10:00:00Z,4,4.25,100,https://example.org/source\n"), now=now)
        data = self.csv("2027-01-27,2026-12-10T02:00:00Z,4,4.25,100,https://example.org/source\n"
                        "2027-01-27,2026-12-10T03:01:00Z,4.25,4.5,100,https://example.org/source\n")
        frame = validate_probability_csv(data, now=now)
        selected = probabilities_at_cutoff(frame, date(2026, 12, 9), now=now)
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected.iloc[0]["target_lower"], 4)

    def test_meeting_day_uses_new_york(self):
        now = datetime(2027, 1, 29, tzinfo=timezone.utc)
        # 00:30 UTC del día siguiente es 19:30 en Nueva York, aún día reunión.
        frame = validate_probability_csv(self.csv("2027-01-27,2027-01-28T00:30:00Z,4,4.25,100,https://example.org/source\n"), now=now)
        self.assertEqual(len(frame), 1)


class ExportTests(unittest.TestCase):
    def test_html_preserves_selected_cut_and_escapes_untrusted_fields(self):
        frame = pd.DataFrame({"Dato": ["<script>alert(1)</script>"], "Valor": [None]})
        result = build_html_report("Corte <histórico>", [{"title": "Noticias", "table": frame,
                                   "text": "<img src=x onerror=alert(1)>",
                                   "links": [{"url": "javascript:alert(1)", "label": "malicioso"}]}],
                                   {"Corte": "2026-10-30", "Filtro": '"><script>'}).decode()
        self.assertIn("2026-10-30", result)
        self.assertIn("&lt;script&gt;", result)
        self.assertNotIn("<script>", result)
        self.assertNotIn("javascript:", result)
        self.assertIn("N/D", result)
        self.assertIsNone(safe_url("data:text/html,hello"))

    def test_csv_prevents_formula_execution_without_modifying_numeric_returns(self):
        frame = pd.DataFrame({"Fuente": ["=HYPERLINK(1)", "normal"], "Retorno": [-1.25, 0.0]})
        result = csv_bytes(frame).decode("utf-8-sig")
        self.assertIn("'=HYPERLINK(1)", result)
        self.assertIn("-1,25", result)
        self.assertEqual(frame.iloc[0, 0], "=HYPERLINK(1)")


if __name__ == "__main__":
    unittest.main()

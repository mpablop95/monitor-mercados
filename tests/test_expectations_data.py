"""Pruebas offline sobre revisiones, fechas, ausencia y recuperación de datos."""

from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch
import json

import requests

import expectations_data as exp


def table(dates, rows):
    head = "".join(f"<th>{date}</th>" for date in dates)
    body = "".join(
        '<tr><td><input data-serie="' + code + '"></td><td><a href="?idSerie=' + code + '">'
        + label + "</a></td>" + "".join(f"<td>{value}</td>" for value in values) + "</tr>"
        for code, label, values in rows
    )
    return f'<html><table id="grilla"><tr><th></th><th>Serie</th>{head}</tr>{body}</table></html>'


def observation(**changes):
    result = {
        "id": "example", "source_id": "eee_ipc", "survey": "EEE", "series_id": "F089.IPC.VAR.11.M",
        "survey_period": "2026-11", "indicator": "IPC", "horizon": "El mes siguiente",
        "target_period": "2026-12", "target_comparable": True, "unit": "% mensual",
        "value": 0.2, "publication_date": "2026-11-10", "publication_precision": "day",
        "source_url": "https://si3.bcentral.cl/official", "source": "BCCh", "kind": "Encuesta",
    }
    result.update(changes)
    return result


class ParseTests(TestCase):
    def test_official_decimal_format_missing_values_and_zero(self):
        document = table(["Nov.2026", "Dic.2026"], [
            ("F089.TCN.PRE.13.M", "Dentro de 2 meses", ["", "1.030"]),
            ("F089.TCN.PRE.14.M", "Dentro de 11 meses", ["950,50", "0"]),
        ])
        rows = exp.parse_bde_table(document, exp.TABLES[2], "https://si3.bcentral.cl/", "2026-12-10T12:00:00Z")
        self.assertEqual(len(rows), 3)
        self.assertEqual([row["value"] for row in rows], [1030, 950.5, 0])
        self.assertEqual(rows[0]["target_period"], "2027-02")
        self.assertEqual(rows[0]["unit"], "CLP/USD")

    def test_monthly_and_yearly_inflation_remain_distinct(self):
        document = table(["Dic.2026"], [
            ("F089.IPC.VAR.11.M", "En el mes", ["0,0"]),
            ("F089.IPC.V12.2027.M", "Diciembre 2027 (12 meses)", ["3,2"]),
        ])
        rows = exp.parse_bde_table(document, exp.TABLES[0], "https://si3.bcentral.cl/", "2026-12-10T12:00:00Z")
        self.assertEqual([row["unit"] for row in rows], ["% mensual", "% interanual"])
        self.assertEqual([row["target_period"] for row in rows], ["2026-12", "2027-12"])

    def test_future_or_not_yet_published_values_are_excluded(self):
        document = table(["Nov.2026", "Dic.2026", "Ene.2027"], [
            ("F089.IPC.VAR.11.M", "En el mes", ["0,4", "0,0", "0,3"]),
        ])
        rows = exp.parse_bde_table(document, exp.TABLES[0], "https://si3.bcentral.cl/", "2026-12-10T11:29:00Z")
        self.assertEqual([row["survey_period"] for row in rows], ["2026-11"])

    def test_eof_does_not_guess_month_of_next_ipc(self):
        document = table(["07.Ene.2026", "10.Dic.2026"], [
            ("F089.EOF.VII.MA.D", "Inflación (var. IPC en %). Próximo IPC a publicar", ["0,1", "-0,1"]),
        ])
        rows = exp.parse_bde_table(document, exp.TABLES[4], "https://si3.bcentral.cl/", "2026-12-10T12:00:00Z")
        self.assertEqual(len(rows), 2)
        self.assertFalse(any(row["target_comparable"] for row in rows))
        self.assertEqual(rows[-1]["unit"], "% mensual")

    def test_challenge_or_misaligned_columns_fail_instead_of_empty_success(self):
        with self.assertRaises(exp.SourceFormatError):
            exp.parse_bde_table('<html><script src="/Incapsula_Resource"></script></html>', exp.TABLES[0], "https://si3.bcentral.cl/")
        document = table(["Nov.2026", "Dic.2026"], [("F089.IPC.VAR.11.M", "En el mes", ["0,1"])])
        with self.assertRaises(exp.SourceFormatError):
            exp.parse_bde_table(document, exp.TABLES[0], "https://si3.bcentral.cl/")

    def test_invalid_numeric_format_does_not_silently_disappear(self):
        document = table(["Nov.2026"], [("F089.IPC.VAR.11.M", "En el mes", ["dato no válido"])])
        with self.assertRaises(exp.SourceFormatError):
            exp.parse_bde_table(document, exp.TABLES[0], "https://si3.bcentral.cl/")


class RevisionTests(TestCase):
    def test_same_target_is_compared_even_when_horizon_label_changed(self):
        prior = observation(value=0.1)
        latest = observation(id="new", survey_period="2026-12", publication_date="2026-12-10", value=0.3, horizon="En el mes")
        rows = exp.add_previous_values([latest, prior])
        self.assertEqual(rows[0]["previous_value"], 0.1)
        self.assertEqual(rows[0]["change"], 0.2)
        self.assertEqual(rows[0]["change_unit"], "pp")
        self.assertNotIn("change", latest)  # Sin mutar la entrada compartida.

    def test_rolling_horizons_cannot_compare_different_targets(self):
        prior = observation(value=3.5, target_period="2027-10", unit="% interanual", horizon="En 11 meses")
        latest = observation(id="new", survey_period="2026-12", publication_date="2026-12-10", value=3.3,
                             target_period="2027-11", unit="% interanual", horizon="En 11 meses")
        self.assertIsNone(exp.add_previous_values([prior, latest])[1]["change"])

    def test_previous_means_previous_edition_not_an_arbitrary_old_forecast(self):
        older = observation(survey_period="2026-10", publication_date="2026-10", value=0.4)
        prior = observation(id="prior", target_period="2026-11")
        latest = observation(id="new", survey_period="2026-12", publication_date="2026-12-10", value=0.3)
        self.assertIsNone(exp.add_previous_values([older, prior, latest])[2]["change"])

    def test_units_and_conflicting_duplicate_horizons_are_not_mixed(self):
        prior = observation(value=0.2, unit="% interanual")
        latest = observation(id="new", survey_period="2026-12", publication_date="2026-12-10", value=0.3)
        self.assertIsNone(exp.add_previous_values([prior, latest])[1]["change"])
        duplicate = observation(id="duplicate", value=0.1)
        other = observation(id="other", value=0.2)
        self.assertIsNone(exp.add_previous_values([duplicate, other, latest])[-1]["change"])


class PriorAndSurpriseTests(TestCase):
    def test_strict_prior_time_does_not_use_eee_published_after_ipc(self):
        prior = observation(value=0.1)
        after = observation(id="after", publication_date="2026-12-10", published_at="2026-12-10T08:30:00-03:00", value=0.5)
        result = exp.select_prior_expectation([prior, after], "2026-12-08T08:00:00-03:00", "IPC", "2026-12")
        self.assertEqual(result["id"], "example")
        self.assertIsNone(exp.select_prior_expectation([after], "2026-12-10T08:30:00-03:00", "IPC", "2026-12"))

    def test_unknown_hour_is_conservative_and_month_is_not_fake_day(self):
        day = observation(publication_date="2026-11-10")
        self.assertIsNone(exp.select_prior_expectation([day], "2026-11-10T15:00:00-03:00", "IPC", "2026-12"))
        self.assertIsNotNone(exp.select_prior_expectation([day], "2026-11-11T00:00:00-03:00", "IPC", "2026-12"))
        month = observation(publication_date="2026-11", publication_precision="month")
        self.assertIsNone(exp.select_prior_expectation([month], "2026-11-15T12:00:00-03:00", "IPC", "2026-12"))
        self.assertIsNotNone(exp.select_prior_expectation([month], "2026-12-01T00:00:00-03:00", "IPC", "2026-12"))

    def test_exact_target_and_nonambiguous_units_required(self):
        row = observation()
        self.assertIsNone(exp.select_prior_expectation([row], "2026-12-20", "IPC", "2026-11"))
        other = observation(id="annual", unit="% interanual")
        self.assertIsNone(exp.select_prior_expectation([row, other], "2026-12-20", "IPC", "2026-12"))

    def test_difference_units_missing_and_nonfinite(self):
        self.assertEqual(exp.compare_surprise(4.75, 4.5, "%"), {"difference": 0.25, "unit": "pp"})
        self.assertEqual(exp.compare_surprise(25, 0, "pb"), {"difference": 25, "unit": "pb"})
        self.assertEqual(exp.compare_surprise(1000, 990, "CLP/USD"), {"difference": 10, "unit": "CLP/USD"})
        self.assertIsNone(exp.compare_surprise(None, 0, "%")["difference"])
        self.assertIsNone(exp.compare_surprise(float("nan"), 0, "%")["difference"])
        self.assertIsNone(exp.compare_surprise(True, 0, "%")["difference"])


class RecoveryTests(TestCase):
    def test_new_year_fetch_keeps_prior_year_history_and_corrects_existing_values(self):
        old = observation(id="old", survey_period="2026-12", value=0.2)
        corrected = observation(id="old", survey_period="2026-12", value=0.3)
        new = observation(id="new", survey_period="2027-01", value=0.4)
        obsolete = observation(id="obsolete", survey_period="2024-11")
        previous = {"observations": [old, obsolete], "checked_at": "2026-12-10T15:00:00Z"}
        fetched = {"observations": [corrected, new], "checked_at": "2027-01-10T15:00:00Z"}
        result = exp._merge_history(previous, fetched, exp._now("2027-01-10T15:00:00Z"))
        self.assertEqual({row["id"]: row["value"] for row in result["observations"]}, {"old": 0.3, "new": 0.4})

    def test_error_keeps_last_good_data_and_does_not_rewrite_cache(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "cache.json"
            old = {"observations": [observation()], "checked_at": "2026-11-10T15:00:00Z", "source_url": "https://si3.bcentral.cl/"}
            exp._atomic_write(path, {"schema_version": 1, "sources": {"eee_ipc": old}})
            original = path.read_bytes()
            with patch.object(exp, "_cache_path", return_value=path), patch.object(exp, "SNAPSHOT_PATH", Path(directory) / "none"), \
                    patch.object(exp, "TABLES", exp.TABLES[:1]), patch.object(exp, "_fetch_source", side_effect=requests.Timeout("timeout")):
                result = exp.load_expectations(True, "2026-12-10T15:00:00Z")
            self.assertEqual(result["observations"][0]["value"], 0.2)
            self.assertEqual(result["source_status"][0]["status"], "cached")
            self.assertIn("falló", result["source_status"][0]["message"])
            self.assertEqual(path.read_bytes(), original)

    def test_corrupt_cache_uses_snapshot_and_snapshot_never_claims_live(self):
        with TemporaryDirectory() as directory:
            path, seed = Path(directory) / "cache.json", Path(directory) / "seed.json"
            path.write_text("{broken", encoding="utf-8")
            entry = {"observations": [observation()], "checked_at": "2026-11-10T15:00:00Z"}
            exp._atomic_write(seed, {"schema_version": 1, "sources": {"eee_ipc": entry}})
            with patch.object(exp, "_cache_path", return_value=path), patch.object(exp, "SNAPSHOT_PATH", seed), \
                    patch.object(exp, "TABLES", exp.TABLES[:1]), patch.object(exp, "_fetch_source", side_effect=exp.SourceFormatError("blocked")):
                result = exp.load_expectations(True, "2026-12-10T15:00:00Z")
            self.assertEqual(result["source_status"][0]["origin"], "snapshot")
            self.assertEqual(result["source_status"][0]["status"], "cached")
            self.assertIsNone(result["source_status"][0]["last_success_at"])
            self.assertTrue(result["source_status"][0]["stale"])
            self.assertEqual(result["observations"][0]["publication_date"], "2026-11-10")

    def test_success_is_saved_and_second_call_uses_cache(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "cache.json"
            entry = {"observations": [observation()], "checked_at": "2026-12-10T15:00:00+00:00"}
            with patch.object(exp, "_cache_path", return_value=path), patch.object(exp, "SNAPSHOT_PATH", Path(directory) / "none"), \
                    patch.object(exp, "TABLES", exp.TABLES[:1]), patch.object(exp, "_fetch_source", return_value=entry) as fetch:
                first = exp.load_expectations(True, "2026-12-10T15:00:00Z")
                second = exp.load_expectations(False, "2026-12-10T16:00:00Z")
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(first["source_status"][0]["status"], "ok")
            self.assertEqual(second["source_status"][0]["status"], "cached")
            self.assertFalse(second["source_status"][0]["stale"])
            self.assertEqual(exp._read_json(path)["sources"]["eee_ipc"]["observations"][0]["value"], 0.2)
            self.assertEqual(list(Path(directory).iterdir()), [path])

    def test_dispersion_only_enriches_matching_real_median(self):
        row = observation(value=0.2)
        key = "EEE|2026-11|F089.IPC.VAR.11.M"
        seed = {"dispersion": {key: {"value": 0.3, "p10": 0.1, "p90": 0.4, "source_url": "https://www.bcentral.cl/pdf"}}}
        exp._enrich_verified_dispersion([row], seed)
        self.assertNotIn("p10", row)
        seed["dispersion"][key]["value"] = 0.2
        exp._enrich_verified_dispersion([row], seed)
        self.assertEqual(row["p10"], 0.1)


if __name__ == "__main__":
    main()

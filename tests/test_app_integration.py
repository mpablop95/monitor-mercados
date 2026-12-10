"""Recorridos offline de la UI real; todos los datos son fixtures sintéticos.

Además de las excepciones de Streamlit, se comprueba st.error porque la app
captura excepciones por pestaña. Ninguna prueba depende de la red o de una API.
"""
from __future__ import annotations

import copy
from datetime import date, datetime, timedelta
import json
import logging
from pathlib import Path
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import streamlit as st
from streamlit.dataframe_util import convert_arrow_bytes_to_pandas_df
from streamlit.testing.v1 import AppTest

import expectations_data
import news_data
import sp_data


ROOT = Path(__file__).resolve().parents[1]
CUTOFF = date(2025, 1, 17)
TABS = ["Monitor de mercados", "Multifondos: diario", "Multifondos: mensual",
        "Multifondos: anual", "Noticias y expectativas", "Comparar AFP"]


def market_fixture() -> dict:
    """Cuotas, UF y retornos coherentes, con un fondo y una referencia ausentes."""
    days = pd.bdate_range("2024-12-31", "2025-01-20")
    step = np.arange(len(days), dtype=float)
    uf = pd.Series(100.0 * 1.0001 ** step, index=days)
    vc, pat = {}, {}
    nominal = pd.DataFrame(np.nan, index=days[1:], columns=sp_data.FONDOS)
    real = nominal.copy()
    for fund, daily in zip("ABCD", (0.002, -0.001, 0.0005, 0.0002)):
        base = 100.0 * (1.0 + daily) ** step
        vc[fund] = pd.DataFrame({"AFP Uno": base, "AFP Dos": base * 1.5}, index=days)
        pat[fund] = vc[fund] * 1000.0
        nominal[fund] = daily * 100.0
        real[fund] = ((1.0 + daily) / uf.div(uf.shift(1)).iloc[1:] - 1.0) * 100.0
    series = {
        "UF ($)": uf,
        "USD/CLP Spot": pd.Series(900.0 + step, index=days),
        "Dólar Observado (BCCh)": pd.Series(901.0 + step, index=days),
        "DXY (Dólar Global)": pd.Series(100.0 + step * 0.1, index=days),
        "Cobre COMEX (US$/lb)": pd.Series(4.0 + step * 0.01, index=days),
        "Petróleo WTI (US$/bbl)": pd.Series(70.0 + step * 0.2, index=days),
        "S&P IPSA (Chile)": pd.Series(20000.0 + step * 10., index=days),
        "MSCI ACWI (Mundo Total)": pd.Series(100.0 + step, index=days),
        "VIX (Vol. Acciones)": pd.Series(dtype=float),
        "MOVE (Vol. Bonos EE.UU.)": pd.Series(90.0 + step * 0.1, index=days),
        "US 2Y": pd.Series(4.0 + step * 0.01, index=days),
        "US 10Y": pd.Series(4.2 + step * 0.01, index=days),
        "Chile BTU 10Y (UF)": pd.Series(2.0 + step * 0.01, index=days),
        "Chile BTP 10Y (Pesos)": pd.Series(5.0 + step * 0.01, index=days),
    }
    # Valor centinela posterior al corte: no debe llegar a las tarjetas ni tablas.
    series["USD/CLP Spot"].iloc[-1] = 123456.0
    meta = {key: {"label": key, "source": "Fixture sintético de prueba",
                  "source_url": "https://www.bcentral.cl/", "kind": "fixture"}
            for key in series}
    meta["S&P IPSA (Chile)"].update(label="ECH en CLP (proxy, no nivel IPSA)", kind="proxy", is_proxy=True)
    return {
        "dias_habiles": days, "piv_vc": vc, "piv_pat": pat,
        "ret_nom_diario": nominal, "ret_uf_diario": real, "bcch": {},
        "series_mercado": series, "series_metadata": meta, "source_errors": [],
        "fetched_at": "2025-01-21T12:00:00+00:00", "metodologia": sp_data.METODOLOGIA_AGREGADO,
    }


def empty_market_fixture() -> dict:
    empty = pd.DatetimeIndex([])
    return {"dias_habiles": empty, "piv_vc": {}, "piv_pat": {}, "series_mercado": {},
            "bcch": {}, "ret_nom_diario": pd.DataFrame(index=empty, columns=sp_data.FONDOS, dtype=float),
            "ret_uf_diario": pd.DataFrame(index=empty, columns=sp_data.FONDOS, dtype=float),
            "fetched_at": "2025-01-21T12:00:00+00:00", "source_errors": []}


def news_fixture() -> dict:
    def article(title, day):
        return {"title": title, "published_at": f"{day}T18:00:00+00:00",
                "source": "Fed", "country": "Estados Unidos", "category": "Política monetaria",
                "summary": "Texto sintético de una prueba offline.", "relevance": "Alta",
                "channels": ["Tasas de interés"], "time_known": True,
                "url": "https://www.federalreserve.gov/newsevents.htm"}
    future_event = datetime.now(ZoneInfo("America/Santiago")).date() + timedelta(days=3)
    return {
        "articles": [article("NOTICIA_PREVIA_DE_PRUEBA", "2025-01-14"),
                     article("NOTICIA_ANTERIOR_DEL_MES", "2025-01-07"),
                     article("NOTICIA_FUTURA_NO_DEBE_APARECER", "2025-01-20")],
        "events": [{"title": "EVENTO_SINTETICO_DE_AGENDA", "event_date": future_event.isoformat(),
                    "time_known": False, "source": "Fed", "country": "Estados Unidos",
                    "url": "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"}],
        "source_status": [{"source": "Fed (fixture)", "status": "fresh", "stale": False,
                           "fetched_at": "2025-01-21T12:00:00+00:00",
                           "checked_at": "2025-01-21T12:00:00+00:00"}],
    }


def expectations_fixture() -> dict:
    def observation(day, value, indicator="IPC prueba", precision="day"):
        return {"survey": "EEE", "indicator": indicator, "horizon": "Diciembre de 2025",
                "target_period": "2025-12", "target_comparable": True, "value": value,
                "unit": "%", "publication_date": day, "publication_precision": precision,
                "previous_value": None, "previous_publication_date": None, "change": None,
                "source_url": "https://www.bcentral.cl/areas/encuestas-economicas"}
    past = observation("2025-01-08", 3.2)
    current = observation("2025-01-15", 3.3)
    current.update(previous_value=3.2, previous_publication_date="2025-01-08", change=0.1)
    future = observation("2025-01-20", 9.9)
    eof = observation("2025-01-15", 4.5, "TPM prueba")
    eof["survey"] = "EOF"
    return {"observations": [future, eof], "history": [past, current, future, eof],
            "source_status": [{"source": "BCCh (fixture)", "status": "ok",
                               "checked_at": "2025-01-21T12:00:00+00:00"}]}


class AppIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.market = market_fixture()
        self.news = news_fixture()
        self.expectations = expectations_fixture()
        logger = logging.getLogger("streamlit.runtime.scriptrunner_utils.script_run_context")
        self.old_level = logger.level
        logger.setLevel(logging.ERROR)
        self.addCleanup(logger.setLevel, self.old_level)
        st.cache_data.clear()
        self.addCleanup(st.cache_data.clear)
        for name, module, attribute, factory in (
            ("market_loader", sp_data, "cargar_datos_multifondos", lambda **_: copy.deepcopy(self.market)),
            ("news_loader", news_data, "load_news_context", lambda **_: copy.deepcopy(self.news)),
            ("expectations_loader", expectations_data, "load_expectations", lambda **_: copy.deepcopy(self.expectations)),
        ):
            patcher = patch.object(module, attribute, side_effect=factory)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)
        for name, target in (("http", "requests.sessions.Session.request"), ("yahoo", "yfinance.Ticker")):
            patcher = patch(target, side_effect=AssertionError("Una prueba offline intentó consultar la red"))
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)

    def tearDown(self):
        self.http.assert_not_called()
        self.yahoo.assert_not_called()

    def app(self, tab=TABS[0], context=None):
        app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=20)
        app.session_state["analysis_cutoff"] = CUTOFF
        app.session_state["main_tabs"] = tab
        if context:
            app.session_state["context_tabs"] = context
        app.run()
        return app

    def assert_healthy(self, app):
        diagnostics = [item.value for item in app.code]
        self.assertEqual(len(app.exception), 0, repr(list(app.exception)))
        self.assertEqual(len(app.error), 0, repr([item.value for item in app.error] + diagnostics))

    def frame_with(self, app, column):
        return next(item for item in app.dataframe if column in item.value.columns)

    def rendered_frame(self, element):
        arrow = element.proto.arrow_data if hasattr(element.proto, "arrow_data") else element.proto
        return convert_arrow_bytes_to_pandas_df(arrow.styler.display_values)

    def assert_dates_at_most(self, app, cutoff):
        # Fechas de consulta y períodos objetivo de pronósticos pueden ser
        # posteriores: aquí se verifican únicamente observaciones/cierres.
        for element in app.dataframe:
            for column in ("Fecha", "Fecha del dato", "Inicio", "Fin", "Inicio MTD", "Inicio YTD",
                           "Inicio efectivo", "Fin efectivo"):
                if column not in element.value:
                    continue
                for value in element.value[column].dropna():
                    parsed = pd.to_datetime(value, dayfirst="/" in str(value) or (len(str(value)) == 10 and str(value)[2] == "-"))
                    self.assertLessEqual(parsed.date(), cutoff, f"{column}: {value}")

    def test_las_seis_vistas_cargan_sin_excepciones_ni_errores_ocultos(self):
        app = self.app()
        for tab in TABS:
            with self.subTest(vista=tab):
                app.session_state["main_tabs"] = tab
                app.run()
                self.assert_healthy(app)
                if tab.startswith("Multifondos"):
                    self.assertEqual(len(app.metric), 5)
                elif tab == "Comparar AFP":
                    frame = self.frame_with(app, "Nominal (%)").value
                    self.assertEqual(frame["AFP"].tolist(), ["AFP Uno", "AFP Dos"])

    def test_vistas_y_contexto_toleran_fuentes_vacias(self):
        self.market = empty_market_fixture()
        self.news = {"articles": [], "events": [], "source_status": []}
        self.expectations = {"observations": [], "history": [], "source_status": []}
        app = self.app()
        for tab in TABS:
            with self.subTest(vista=tab):
                app.session_state["main_tabs"] = tab
                app.run()
                self.assert_healthy(app)
                if tab == TABS[0]:
                    self.assertEqual(len(app.metric), 7)
                    self.assertTrue(all(item.value == "N/D" for item in app.metric))
                elif tab.startswith("Multifondos") or tab == "Comparar AFP":
                    self.assertGreater(len(app.warning), 0)
        app.session_state["main_tabs"] = "Noticias y expectativas"
        for context in ("Noticias", "Expectativas", "Agenda"):
            with self.subTest(contexto=context):
                app.session_state["context_tabs"] = context
                app.run()
                self.assert_healthy(app)
                self.assertGreater(len(app.info), 0)

    def test_contexto_se_carga_solo_al_abrir_su_vista(self):
        app = self.app("Noticias y expectativas", "Noticias")
        self.assert_healthy(app)
        self.market_loader.assert_not_called()
        self.news_loader.assert_called_once()
        self.expectations_loader.assert_not_called()
        app.session_state["context_tabs"] = "Expectativas"
        app.run()
        self.assert_healthy(app)
        self.expectations_loader.assert_called_once()
        self.market_loader.assert_not_called()
        app.session_state["context_tabs"] = "Agenda"
        app.run()
        self.assert_healthy(app)
        self.news_loader.assert_called_once()  # Reutiliza la consulta de noticias.
        agenda = self.frame_with(app, "Evento").value
        self.assertIn("EVENTO_SINTETICO_DE_AGENDA", agenda["Evento"].tolist())

    def test_corte_historico_no_muestra_cotizaciones_posteriores(self):
        app = self.app()
        self.assert_healthy(app)
        dollar = next(item for item in app.metric if item.label == "USD/CLP")
        expected = self.market["series_mercado"]["USD/CLP Spot"].loc[:str(CUTOFF)].iloc[-1]
        self.assertEqual(dollar.value, f"{expected:,.1f}")
        self.assertNotIn("123,456", dollar.value)
        self.assert_dates_at_most(app, CUTOFF)
        earlier = date(2025, 1, 8)
        app.date_input(key="analysis_cutoff").set_value(earlier)
        app.run()
        self.assert_healthy(app)
        self.assert_dates_at_most(app, earlier)

    def test_dia_historico_no_incluye_filas_posteriores(self):
        app = self.app("Multifondos: diario")
        selected = pd.Timestamp("2025-01-08")
        app.selectbox(key="fund_day").set_value(selected)
        app.run()
        self.assert_healthy(app)
        self.assert_dates_at_most(app, selected.date())
        history = self.frame_with(app, "Fondo A").value
        self.assertEqual(pd.to_datetime(history["Fecha"], dayfirst=True).max(), selected)

    def test_ausencias_se_muestran_nd_en_tarjetas(self):
        app = self.app()
        self.assertEqual(next(item.value for item in app.metric if item.label == "VIX (Acciones)"), "N/D")
        for tab in TABS[1:4]:
            with self.subTest(vista=tab):
                app.session_state["main_tabs"] = tab
                app.run()
                self.assert_healthy(app)
                absent = next(item for item in app.metric if item.label.startswith("Fondo E"))
                self.assertEqual(absent.value, "N/D")
                self.assertIn("N/D", absent.delta)

    def test_comparacion_sin_uf_conserva_nominal_y_muestra_nd_real(self):
        self.market["series_mercado"]["UF ($)"] = pd.Series(dtype=float)
        app = self.app("Comparar AFP")
        self.assert_healthy(app)
        element = self.frame_with(app, "Real UF (%)")
        self.assertTrue(element.value["Nominal (%)"].notna().all())
        self.assertTrue(element.value["Real UF (%)"].isna().all())
        rendered = self.rendered_frame(element)
        self.assertTrue(rendered["Real UF (%)"].eq("N/D").all())

    def test_noticias_semana_mes_excluyen_publicaciones_posteriores(self):
        app = self.app("Noticias y expectativas", "Noticias")
        self.assert_healthy(app)
        text = "\n".join(item.value for item in app.markdown)
        self.assertIn("NOTICIA_PREVIA_DE_PRUEBA", text)
        self.assertNotIn("NOTICIA_ANTERIOR_DEL_MES", text)
        self.assertNotIn("NOTICIA_FUTURA_NO_DEBE_APARECER", text)
        app.selectbox(key="news_period").set_value("Este mes")
        app.run()
        self.assert_healthy(app)
        text = "\n".join(item.value for item in app.markdown)
        self.assertIn("NOTICIA_ANTERIOR_DEL_MES", text)
        self.assertNotIn("NOTICIA_FUTURA_NO_DEBE_APARECER", text)

    def test_expectativas_historicas_y_anterior_ausente(self):
        app = self.app("Noticias y expectativas", "Expectativas")
        self.assert_healthy(app)
        element = self.frame_with(app, "Mediana")
        frame = element.value
        self.assertEqual(frame.loc[frame["Indicador"] == "IPC prueba", "Mediana"].iloc[0], 3.3)
        self.assertNotIn(9.9, frame["Mediana"].tolist())
        missing = frame["Indicador"] == "TPM prueba"
        self.assertTrue(frame.loc[missing, "Anterior comparable"].isna().all())
        rendered = self.rendered_frame(element)
        self.assertTrue(rendered.loc[missing, "Anterior comparable"].eq("N/D").all())
        for chart in app.get("plotly_chart"):
            for trace in json.loads(chart.proto.spec).get("data", []):
                for publication in trace.get("x", []):
                    self.assertLessEqual(pd.Timestamp(publication).date(), CUTOFF)

    def test_grafico_historico_respeta_publicacion_de_precision_mensual(self):
        prior = copy.deepcopy(self.expectations["history"][0])
        prior.update(indicator="A precisión mensual de prueba", publication_date="2024-12",
                     publication_precision="month", value=3.0)
        unknown_day = {**prior, "publication_date": "2025-01", "value": 88.0}
        self.expectations["history"].extend([prior, unknown_day])
        self.expectations["observations"].append(unknown_day)
        app = self.app("Noticias y expectativas", "Expectativas")
        self.assert_healthy(app)
        frame = self.frame_with(app, "Mediana").value
        self.assertEqual(frame.loc[frame["Indicador"] == prior["indicator"], "Mediana"].iloc[0], 3.0)
        # El gráfico debe respetar la misma disponibilidad temporal que la tabla.
        for chart in app.get("plotly_chart"):
            for trace in json.loads(chart.proto.spec).get("data", []):
                for publication in trace.get("x", []):
                    day = pd.Period(publication, freq="M").end_time.date() if len(str(publication)) == 7 else pd.Timestamp(publication).date()
                    self.assertLessEqual(day, CUTOFF, "El gráfico adelanta una publicación cuyo día no se conoce")


if __name__ == "__main__":
    unittest.main()

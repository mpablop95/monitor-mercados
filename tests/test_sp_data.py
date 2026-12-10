import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

import sp_data


class LecturaFondosTest(unittest.TestCase):
    def test_fondos_divergen_y_se_muestra_el_fondo_c(self):
        texto = sp_data._explicacion_simple(
            "Jornada",
            {"A": 1.2, "B": -0.7, "C": 0, "D": 0.2, "E": -0.4},
            {"acwi_pct": -1.1, "dolar_pct": 0.8},
        )
        self.assertIn("A +1.20%, B -0.70%, C 0.00%, D +0.20%, E -0.40%", texto)
        self.assertIn("presionar a la baja la parte accionaria internacional", texto)
        self.assertIn("elevar el valor en pesos de los activos en USD sin cobertura", texto)
        self.assertIn("Para estimar el aporte a cada fondo", texto)

    def test_tasas_de_distintos_mercados_en_sentidos_opuestos(self):
        texto = sp_data._explicacion_simple(
            "Mes", {}, {"btu10_pb": -8, "btp10_pb": 11, "ust10_pb": 0}
        )
        self.assertIn("baja (BTU 10 años) pudo elevar", texto)
        self.assertIn("alza (BTP 10 años) pudo reducir", texto)
        self.assertIn("tasa nominal en USD) 0 pb", texto)

    def test_faltantes_y_cero_visible_no_generan_una_direccion(self):
        texto = sp_data._explicacion_simple(
            "YTD", {"A": None, "B": np.nan, "D": np.inf, "E": -0.001},
            {"acwi_pct": np.inf, "dolar_pct": np.nan, "btu10_pb": None},
        )
        self.assertIn("A s/i, B s/i, C s/i, D s/i, E 0.00%", texto)
        self.assertIn("BTU 10 años (tasa real en UF) s/i", texto)
        self.assertNotIn("Posibles efectos", texto)

    def test_ultimo_dato_repetido_y_rezago_externo(self):
        f0, f1 = pd.Timestamp("2025-01-06"), pd.Timestamp("2025-01-08")
        fechas = pd.to_datetime(["2025-01-03", "2025-01-07", "2025-01-08"])
        bundle = {"series_mercado": {
            "Chile BTU 10Y (UF)": pd.Series([2.5], index=fechas[:1]),
            "Chile BTP 10Y (Pesos)": pd.Series([5.0, 5.0, 5.0], index=fechas),
            "MSCI ACWI (Mundo Total)": pd.Series([100.0, 102.0, 90.0], index=fechas),
        }}
        datos = sp_data._drivers_resumen(f0, f1, bundle)
        self.assertTrue(np.isnan(datos["btu10_pb"]))
        self.assertEqual(datos["btp10_pb"], 0)
        self.assertAlmostEqual(datos["acwi_pct"], 2)

    def test_resumenes_diario_mensual_y_anual(self):
        dias = pd.bdate_range("2024-12-31", "2025-01-17")
        r_uf = pd.DataFrame(0.0, index=dias[1:], columns=sp_data.FONDOS)
        r_uf.loc[dias[-1], ["A", "B"]] = [1.0, -1.0]
        piv_vc = {
            fondo: pd.DataFrame({"AFP": [100.0] * (len(dias) - 1) + [cierre]}, index=dias)
            for fondo, cierre in [("A", 101.0), ("B", 99.0)]
        }
        bundle = {
            "fecha_corte": pd.Timestamp("2025-01-17"),
            "dias_habiles": dias,
            "ret_nom_diario": r_uf,
            "ret_uf_diario": r_uf,
            "piv_vc": piv_vc,
            "piv_pat": {f: pd.DataFrame(100.0, index=dias, columns=["AFP"]) for f in piv_vc},
            "series_mercado": {"UF ($)": pd.Series(100.0, index=dias)},
        }
        for resumen in (
            sp_data.resumen_dia(dias[-1], bundle),
            sp_data.resumen_mes("202501", bundle),
            sp_data.resumen_anual("YTD", bundle),
            sp_data.resumen_anual("2025", bundle),
        ):
            with self.subTest(resumen=resumen["texto"]):
                self.assertIn("A +1.00%, B -1.00%", resumen["texto"])
                self.assertIn("BTU 10 años (tasa real en UF) s/i", resumen["texto"])

        bundle["series_mercado"].clear()
        mensual = sp_data.resumen_mes("202501", bundle)
        self.assertAlmostEqual(mensual["r_nom"]["A"], 1.0)
        self.assertIn("A s/i, B s/i", mensual["texto"])



class CalidadFinancieraTest(unittest.TestCase):
    def serie(self, valores, fechas):
        return pd.Series(valores, index=pd.to_datetime(fechas), dtype=float)

    def bundle(self):
        dias = pd.to_datetime(["2024-12-31", "2025-01-02", "2025-01-03"])
        nominal = pd.DataFrame({"A": [5.0, 1.0]}, index=dias[1:])
        uf = pd.Series([100.0, 101.0, 102.0], index=dias)
        real = (1.0 + nominal / 100.0).div(uf.pct_change(fill_method=None).iloc[1:] + 1.0, axis=0).sub(1.0) * 100.0
        return {
            "fecha_corte": pd.Timestamp("2025-01-03"), "fetched_at": "2025-01-04T12:00:00+00:00",
            "dias_habiles": dias,
            "piv_vc": {"A": pd.DataFrame({"X": [100., 110., 110.], "Y": [100., 100., 110.]}, index=dias)},
            "piv_pat": {"A": pd.DataFrame({"X": [100., 900., 900.], "Y": [100., 100., 100.]}, index=dias)},
            "ret_nom_diario": nominal, "ret_uf_diario": real,
            "series_mercado": {"UF ($)": uf},
        }

    def test_metricas_requieren_cierre_del_periodo_anterior(self):
        serie = self.serie([100, 110], ["2025-01-02", "2025-01-03"])
        m = sp_data.calcular_metricas_serie(serie, fecha_corte="2025-01-03")
        self.assertTrue(np.isnan(m["d_mtd"]))
        self.assertTrue(np.isnan(m["d_ytd"]))
        self.assertAlmostEqual(m["d_dia"], 10.)
        self.assertIsNone(m["fecha_inicio_mes"])
        sola = sp_data.calcular_metricas_serie(serie.iloc[:1], fecha_corte="2025-01-03")
        self.assertTrue(np.isnan(sola["d_dia"]))

    def test_corte_evitar_futuro_y_fechas_reales(self):
        serie = self.serie([100, 120, 126, 300], ["2024-12-31", "2025-01-31", "2025-02-03", "2025-02-04"])
        m = sp_data.calcular_metricas_serie(serie, fecha_corte="2025-02-03")
        self.assertEqual(m["ultimo"], 126.)
        self.assertAlmostEqual(m["d_mtd"], 5.)
        self.assertAlmostEqual(m["d_ytd"], 26.)
        self.assertEqual(m["fecha_inicio_mes"], pd.Timestamp("2025-01-31"))
        self.assertEqual(m["fecha_fin"], pd.Timestamp("2025-02-03"))

    def test_no_tomar_cierre_remoto_o_mes_sin_datos_como_mtd(self):
        antigua = self.serie([100, 110], ["2025-01-10", "2025-02-03"])
        self.assertTrue(np.isnan(sp_data.calcular_metricas_serie(antigua, fecha_corte="2025-02-03")["d_mtd"]))
        vieja = self.serie([100, 110], ["2024-12-31", "2025-01-31"])
        self.assertTrue(np.isnan(sp_data.calcular_metricas_serie(vieja, fecha_corte="2025-02-03")["d_mtd"]))

    def test_tasas_unidades_pb_y_diferenciales(self):
        fechas = ["2024-12-31", "2025-01-02"]
        tasa = sp_data.calcular_metricas_serie(self.serie([4., 4.25], fechas), "pb", "2025-01-02")
        spread = sp_data.calcular_metricas_serie(self.serie([20., 45.], fechas), "pb_directo", "2025-01-02")
        self.assertEqual(tasa["d_ytd"], 25.)
        self.assertEqual(spread["d_ytd"], 25.)

    def test_mes_actual_y_cerrado_dependen_del_corte(self):
        dias = pd.to_datetime(["2025-01-31", "2025-02-03", "2025-02-28"])
        self.assertTrue(sp_data._fechas_mes("202502", dias, "2025-02-28")[2])
        self.assertFalse(sp_data._fechas_mes("202502", dias, "2025-03-01")[2])
        self.assertIsNone(sp_data._fechas_mes("202502", dias[1:], "2025-03-01")[0])

    def test_cortar_es_puro_y_respeta_fecha_de_consulta(self):
        b = self.bundle()
        b["series_metadata"] = {"UF ($)": {"source": "BCCh", "last_observation": "2099-01-01"}}
        recorte = sp_data.cortar_bundle(b, "2025-01-02")
        self.assertEqual(len(b["dias_habiles"]), 3)
        self.assertEqual(len(recorte["dias_habiles"]), 2)
        self.assertEqual(recorte["fetched_at"], b["fetched_at"])
        self.assertEqual(recorte["series_metadata"]["UF ($)"]["last_observation"], "2025-01-02")
        self.assertEqual(b["series_metadata"]["UF ($)"]["last_observation"], "2099-01-01")
        recorte["piv_vc"]["A"].iloc[0, 0] = 999.
        self.assertEqual(b["piv_vc"]["A"].iloc[0, 0], 100.)

    def test_frescura_absoluta_y_fin_de_semana(self):
        s = self.serie([1.], ["2025-01-03"])
        fin_semana = sp_data._metadata_serie("Activo", s, "2025-01-05")
        self.assertEqual(fin_semana["age_business_days"], 0)
        self.assertEqual(fin_semana["status"], "Disponible")
        vieja = sp_data._metadata_serie("Activo", s, "2025-01-13")
        self.assertEqual(vieja["status"], "Atrasado")
        configurable = sp_data._metadata_serie("Activo", s, "2025-01-13", {"tolerance_days": 10})
        self.assertEqual(configurable["status"], "Disponible")
        vacia = sp_data.construir_calidad_datos({"series_mercado": {"Activo": pd.Series(dtype=float)}}, "2025-01-13")
        self.assertEqual(vacia.loc[vacia["Serie"] == "Activo", "Estado"].iloc[0], "Sin datos")

    def test_agregado_cadena_diaria_reconcilia_con_curva(self):
        b = self.bundle()
        r = sp_data.resumen_anual("YTD", b)
        self.assertAlmostEqual(r["r_nom"]["A"], 6.05)
        self.assertAlmostEqual(r["r_uf"]["A"], (1.0605 / 1.02 - 1) * 100)
        self.assertAlmostEqual(r["indice_uf_100"]["A"].iloc[-1] - 100., r["r_uf"]["A"])
        self.assertTrue(r["indice_uf_100"]["B"].isna().all())
        self.assertTrue(np.isnan(r["r_nom"]["B"]))
        self.assertEqual(len(r["lectura_fondos"]), 5)

    def test_hueco_no_se_rellena_con_cero(self):
        b = self.bundle()
        b["ret_uf_diario"].iloc[0, 0] = np.nan
        r = sp_data.resumen_anual("YTD", b)
        self.assertTrue(np.isnan(r["r_uf"]["A"]))
        self.assertTrue(r["indice_uf_100"]["A"].iloc[1:].isna().all())

    def test_uf_ausente_no_es_inflacion_cero(self):
        b = self.bundle()
        b["series_mercado"]["UF ($)"] = b["series_mercado"]["UF ($)"].iloc[1:]
        r = sp_data.resumen_anual("YTD", b)
        self.assertAlmostEqual(r["r_nom"]["A"], 6.05)
        self.assertTrue(np.isnan(r["r_uf"]["A"]))
        self.assertTrue(r["indice_uf_100"]["A"].iloc[1:].isna().all())

    def test_anual_sin_diciembre_no_simula_ytd_completo(self):
        b = self.bundle()
        b["dias_habiles"] = b["dias_habiles"][1:]
        self.assertIsNone(sp_data.resumen_anual("YTD", b))

    def test_periodos_historicos_incompletos_indican_parcial(self):
        b = self.bundle()
        b["fecha_corte"] = pd.Timestamp("2026-01-05")
        mes = sp_data.resumen_mes("202501", b)
        anual = sp_data.resumen_anual("2025", b)
        self.assertEqual(mes["estado_periodo"], "Parcial")
        self.assertEqual(anual["estado_periodo"], "Parcial")
        self.assertIn("Mes parcial", mes["texto"])
        self.assertIn("Año parcial", anual["texto"])
        self.assertIn("parcial", mes["tabla_12m"]["Mes"].iloc[-1])

    def test_tasa_mensual_actual_muestra_fecha_real(self):
        b = {"series_mercado": {"US 10Y": self.serie([4., 4.1], ["2024-12-31", "2025-01-03"])}}
        tabla = sp_data.construir_tablas_mercado(b, "2025-01-06")["tabla_tasas_mensual"]
        self.assertEqual(tabla["Mes"].iloc[0], "ene-25 (al 03-01)")

    def test_comparador_requiere_cierres_exactos_y_no_inventa_afp(self):
        b = self.bundle()
        tabla = sp_data.comparar_afps(b, "A", "2024-12-31", "2025-01-03")
        self.assertEqual(tabla["AFP"].tolist(), ["X", "Y"])
        self.assertTrue(np.allclose(tabla["Nominal (%)"], 10.))
        self.assertTrue(np.allclose(tabla["Real UF (%)"], (1.10 / 1.02 - 1) * 100))
        faltante = sp_data.comparar_afps(b, "A", "2025-01-01", "2025-01-03")
        self.assertTrue(faltante["Nominal (%)"].isna().all())
        self.assertTrue(sp_data.comparar_afps(b, "E", "2024-12-31", "2025-01-03").empty)
        b["series_mercado"].clear()
        sin_uf = sp_data.comparar_afps(b, "A", "2024-12-31", "2025-01-03")
        self.assertTrue(sin_uf["Real UF (%)"].isna().all())
        self.assertTrue(sin_uf["Nominal (%)"].notna().all())

    def test_etiqueta_proxy_visible_y_metadata_al_corte(self):
        clave = "S&P IPSA (Chile)"
        b = {"series_mercado": {clave: self.serie([20000, 21000], ["2025-01-02", "2025-01-03"])},
             "series_metadata": {clave: {"label": "ECH en CLP (proxy, no nivel IPSA)", "kind": "proxy", "source": "Yahoo + BCCh"}}}
        t = sp_data.construir_tablas_mercado(b, "2025-01-02")
        kpi = next(k for k in t["kpis"] if k["clave"] == clave)
        self.assertIn("proxy", kpi["label"])
        self.assertEqual(kpi["metadata"]["last_observation"], "2025-01-02")
        self.assertEqual(t["tabla_benchmarks"]["Fecha"].iloc[0], "2025-01-02")
        self.assertIn("proxy", t["tabla_benchmarks"]["Índice / Activo"].iloc[0])

    def test_proveedor_que_falla_no_detiene_carga_y_pesos_previos(self):
        dias = pd.to_datetime(["2024-12-31", "2025-01-02", "2025-01-03"])
        raw = pd.DataFrame([
            (dias[0], "X", 100., 100.), (dias[0], "Y", 100., 100.),
            (dias[1], "X", 110., 900.), (dias[1], "Y", 100., 100.),
            (dias[2], "X", 110., 900.), (dias[2], "Y", 110., 100.),
        ], columns=["fecha", "afp", "valor_cuota", "patrimonio"])
        def sp(fondo, *_):
            if fondo == "B":
                raise RuntimeError("Caída aislada de proveedor")
            return raw.copy() if fondo == "A" else pd.DataFrame()
        def bc(tabla, *_):
            if tabla == "uf":
                return pd.DataFrame({"fecha": dias, "serie": "Unidad de fomento", "valor": [100., 101., 102.]})
            return pd.DataFrame()
        with patch.object(sp_data, "_descargar_vc_fondo", side_effect=sp), \
             patch.object(sp_data, "_tabla_bcch", side_effect=bc), \
             patch.object(sp_data, "_serie_yf", return_value=pd.Series(dtype=float)), \
             patch.object(sp_data, "TV_AVAILABLE", False):
            b = sp_data.cargar_datos_multifondos()
        self.assertAlmostEqual(b["ret_nom_diario"]["A"].iloc[0], 5.)
        self.assertAlmostEqual(b["ret_nom_diario"]["A"].iloc[1], 1.)
        self.assertTrue(b["ret_nom_diario"]["B"].isna().all())
        self.assertTrue(any(e["series"] == "B" and "Caída" in e["error"] for e in b["source_errors"]))
        self.assertEqual(b["series_metadata"]["Multifondo B (SP)"]["status"], "Sin datos")
        self.assertIn("fetched_at", b)


if __name__ == "__main__":
    unittest.main()

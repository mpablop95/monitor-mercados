"""Módulo liviano de datos públicos para seguimiento general de Multifondos (A–E), tasas y drivers macro.

100% autónomo dentro de esta carpeta (no accede a ninguna carpeta externa ni a datos internos):
  - Superintendencia de Pensiones (SP, web pública): Valores Cuota diarios confirmados (Fondos A–E).
  - Banco Central de Chile (BCCh, web pública BDE): UF, Dólar Observado, TPM, BTP (2Y, 5Y, 10Y) y BTU (2Y, 5Y, 10Y).
  - Yahoo Finance / TradingView: Curva EE. UU. (2Y, 5Y, 10Y, 30Y), bonos Chile (2Y, 5Y, 10Y), MSCI ACWI e IPSA diario.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import io
from pathlib import Path
import re
import time

import numpy as np
import pandas as pd
import requests
import yfinance as yf

try:
    from tvDatafeed import Interval, TvDatafeed

    TV_AVAILABLE = True
except ImportError:
    TV_AVAILABLE = False

FONDOS = ["A", "B", "C", "D", "E"]
APP_DIR = Path(__file__).resolve().parent
CACHE_DIR = APP_DIR / "datos_publicos"
ENCABEZADO = {"User-Agent": "Mozilla/5.0"}

MES_ES = {
    "Ene": 1, "Feb": 2, "Mar": 3, "Abr": 4, "May": 5, "Jun": 6,
    "Jul": 7, "Ago": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dic": 12,
}
MESES_NOMBRES = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]

BCCH_BASE = "https://si3.bcentral.cl"
TABLAS_BCCH = {
    "tpm": "/Siete/ES/Siete/Cuadro/CAP_TASA_INTERES/MN_TASA_INTERES_09/TPM_C1/T12",
    "dolar": "/Siete/ES/Siete/Cuadro/CAP_TIPO_CAMBIO/MN_TIPO_CAMBIO4/DOLAR_OBS_ADO",
    "uf": "/Siete/ES/Siete/Cuadro/CAP_PRECIOS/MN_CAP_PRECIOS/UF_IVP_DIARIO/UF_IVP_DIARIO",
    "tasas_uf": "/Siete/ES/Siete/Cuadro/CAP_DYB/MN_TASA_INTERES_09/TMS_16/T312",
    "tasas_clp": "/Siete/ES/Siete/Cuadro/CAP_DYB/MN_TASA_INTERES_09/TMS_15/T311",
}
SERIES_BCCH = {
    "TPM (%)": ("tpm", "política monetaria"),
    "Dólar observado": ("dolar", "Dólar observado"),
    "UF ($)": ("uf", "fomento"),
    "BTP 2Y (%)": ("tasas_clp", "pesos a 2 años"),
    "BTP 5Y (%)": ("tasas_clp", "pesos a 5 años"),
    "BTP 10Y (%)": ("tasas_clp", "pesos a 10 años"),
    "BTU 2Y (%)": ("tasas_uf", "UF a 2 años"),
    "BTU 5Y (%)": ("tasas_uf", "UF a 5 años"),
    "BTU 10Y (%)": ("tasas_uf", "UF a 10 años"),
}

URL_VALORES_CUOTA = (
    "https://www.spensiones.cl/apps/valoresCuotaFondo/vcfAFPxls.php"
    "?aaaaini={a}&aaaafin={a}&tf={f}&fecconf={hoy}"
)


def mes_mas(periodo: str, k: int) -> str:
    anio, mes = int(periodo[:4]), int(periodo[4:]) + k
    while mes < 1:
        mes += 12
        anio -= 1
    while mes > 12:
        mes -= 12
        anio += 1
    return f"{anio}{mes:02d}"


def lista_meses(desde: str, hasta: str) -> list[str]:
    out, cur = [], desde
    while cur <= hasta:
        out.append(cur)
        cur = mes_mas(cur, 1)
    return out


def nombre_mes(periodo: str) -> str:
    return f"{MESES_NOMBRES[int(periodo[4:]) - 1]}-{periodo[:4]}"


def _es_de_hoy(p: Path) -> bool:
    try:
        return p.exists() and dt.date.fromtimestamp(p.stat().st_mtime) == dt.date.today()
    except Exception:
        return False


def _es_reciente(p: Path, minutos: int = 5) -> bool:
    try:
        return p.exists() and (time.time() - p.stat().st_mtime) < (minutos * 60)
    except Exception:
        return False


def valor_en(serie: pd.Series | None, fecha) -> float:
    if serie is None or serie.empty:
        return np.nan
    s = serie.dropna()
    if s.empty:
        return np.nan
    idx = s.index.searchsorted(pd.Timestamp(fecha), side="right") - 1
    return float(s.iloc[idx]) if idx >= 0 else np.nan


def _numero_sp(x) -> float:
    s = str(x).strip()
    if not s or s.lower() == "nan":
        return np.nan
    return float(s.replace(".", "").replace(",", "."))


def _descargar_vc_fondo(fondo: str, anios: list[int], refrescar: bool = False) -> pd.DataFrame:
    out_dir = CACHE_DIR / "sp" / "valores_cuota"
    out_dir.mkdir(parents=True, exist_ok=True)
    hoy = dt.date.today()
    partes = []

    for a in sorted(set(int(x) for x in anios)):
        destino = out_dir / f"vc_{fondo}_{a}.csv"
        pasado = a < (hoy - dt.timedelta(days=10)).year
        if refrescar or not destino.exists() or (not pasado and not _es_de_hoy(destino)):
            try:
                r = requests.get(
                    URL_VALORES_CUOTA.format(a=a, f=fondo, hoy=hoy.strftime("%Y%m%d")),
                    headers=ENCABEZADO,
                    timeout=45,
                )
                r.encoding = "latin-1"
                lineas = [x.strip() for x in r.text.splitlines() if x.strip()]
                i = next(k for k, x in enumerate(lineas) if x.startswith("Fecha;"))
                afps = [x for x in lineas[i].split(";")[1:] if x]
                filas = []
                for x in lineas[i + 2 :]:
                    c = x.split(";")
                    if not re.match(r"\d{4}-\d{2}-\d{2}$", c[0]):
                        continue
                    for j, afp in enumerate(afps):
                        if 2 + 2 * j < len(c) and c[1 + 2 * j]:
                            filas.append((c[0], afp, _numero_sp(c[1 + 2 * j]), _numero_sp(c[2 + 2 * j])))
                if filas:
                    pd.DataFrame(filas, columns=["fecha", "afp", "valor_cuota", "patrimonio"]).to_csv(
                        destino, index=False
                    )
            except Exception:
                pass
        if destino.exists():
            partes.append(pd.read_csv(destino, parse_dates=["fecha"]))

    if not partes:
        return pd.DataFrame(columns=["fecha", "afp", "valor_cuota", "patrimonio"])
    return pd.concat(partes, ignore_index=True).drop_duplicates(["fecha", "afp"], keep="last")


def _tabla_bcch(nombre_tabla: str, anios: list[int], refrescar: bool = False) -> pd.DataFrame:
    out_dir = CACHE_DIR / "bcch"
    out_dir.mkdir(parents=True, exist_ok=True)
    hoy = dt.date.today()
    partes = []

    for anio in sorted(set(int(x) for x in anios)):
        destino = out_dir / f"{nombre_tabla}_{anio}.csv"
        if refrescar or not destino.exists() or (anio == hoy.year and not _es_de_hoy(destino)):
            try:
                url = (
                    f"{BCCH_BASE}{TABLAS_BCCH[nombre_tabla]}"
                    f"?cbFechaDiaria={anio}&cbFrecuencia=DAILY&cbCalculo=NONE&cbFechaBase="
                )
                r = requests.get(url, headers=ENCABEZADO, timeout=60)
                r.encoding = "utf-8"
                tablas = pd.read_html(io.StringIO(r.text), decimal=",", thousands=".")
                t = max(tablas, key=lambda x: x.shape[1])
                t = t.drop(columns=[c for c in t.columns if str(c).startswith("Sel")]).drop_duplicates(subset=["Serie"])
                filas = []
                for _, fila in t.iterrows():
                    for col in t.columns[1:]:
                        m = re.match(r"(\d{2})\.(\w{3})\.(\d{4})", str(col))
                        v = fila[col]
                        if m and pd.notna(v) and m.group(2) in MES_ES:
                            try:
                                val = float(str(v).replace(",", "."))
                                filas.append((f"{m.group(3)}-{MES_ES[m.group(2)]:02d}-{m.group(1)}", fila["Serie"], val))
                            except ValueError:
                                pass
                if filas:
                    pd.DataFrame(filas, columns=["fecha", "serie", "valor"]).to_csv(destino, index=False)
            except Exception:
                pass
        if destino.exists():
            partes.append(pd.read_csv(destino))

    if not partes:
        return pd.DataFrame(columns=["fecha", "serie", "valor"])
    df = pd.concat(partes, ignore_index=True)
    df["fecha"] = pd.to_datetime(df["fecha"])
    return df


def _serie_yf(clave: str, simbolo: str, desde_anio: int, refrescar: bool = False) -> pd.Series:
    out_dir = CACHE_DIR / "mercado"
    out_dir.mkdir(parents=True, exist_ok=True)
    destino = out_dir / (re.sub(r"[^A-Za-z0-9]", "_", simbolo) + ".csv")

    if refrescar or not _es_reciente(destino, minutos=5):
        try:
            df_y = yf.Ticker(simbolo).history(start=f"{desde_anio - 1}-12-15", interval="1d", auto_adjust=True)
            if df_y is not None and not df_y.empty and "Close" in df_y.columns:
                fechas = pd.to_datetime(df_y.index).tz_localize(None).normalize()
                pd.DataFrame({"fecha": fechas, "valor": df_y["Close"].to_numpy()}).dropna().drop_duplicates(
                    "fecha", keep="last"
                ).to_csv(destino, index=False)
        except Exception:
            pass

    if not destino.exists():
        return pd.Series(dtype=float, name=clave)
    s = pd.read_csv(destino, parse_dates=["fecha"]).set_index("fecha")["valor"].dropna()
    s = s[~s.index.duplicated(keep="last")].sort_index()
    if clave.startswith("UST") and len(s) and s.max() > 20:
        s = s / 10.0
    return s.rename(clave)


def _serie_tv_diaria(clave: str, simbolo: str, exchange: str, n_bars: int = 500, refrescar: bool = False) -> pd.Series:
    out_dir = CACHE_DIR / "mercado"
    out_dir.mkdir(parents=True, exist_ok=True)
    destino = out_dir / f"TV_{exchange}_{simbolo}.csv"

    if TV_AVAILABLE and (refrescar or not _es_reciente(destino, minutos=5)):
        try:
            tv = TvDatafeed()
            df = tv.get_hist(symbol=simbolo, exchange=exchange, interval=Interval.in_daily, n_bars=n_bars)
            if df is not None and not df.empty:
                fechas = pd.to_datetime(df.index).normalize()
                pd.DataFrame({"fecha": fechas, "valor": df["close"].to_numpy()}).dropna().drop_duplicates(
                    "fecha", keep="last"
                ).to_csv(destino, index=False)
        except Exception:
            pass

    if destino.exists():
        s = pd.read_csv(destino, parse_dates=["fecha"]).set_index("fecha")["valor"].dropna().sort_index()
        return s[~s.index.duplicated(keep="last")].rename(clave)
    return pd.Series(dtype=float, name=clave)


def cargar_datos_multifondos(refrescar: bool = False) -> dict:
    """Descarga y organiza retornos públicos de Multifondos A–E, curvas históricas EE.UU./Chile y drivers macro."""
    hoy = dt.date.today()
    anios = [hoy.year - 1, hoy.year]
    min_anio = min(anios)

    vc_raw, bcch_raw, yf_raw, tv_raw = {}, {}, {}, {}
    yf_map = {
        "ACWI": "ACWI",
        "ECH": "ECH",
        "UST5Y_YF": "^FVX",
        "UST10Y_YF": "^TNX",
        "UST30Y_YF": "^TYX",
    }
    tv_map = {
        "IPSA": ("SP_IPSA", "BCS"),
        "US2Y": ("US02Y", "TVC"),
        "US5Y": ("US05Y", "TVC"),
        "US10Y": ("US10Y", "TVC"),
        "US30Y": ("US30Y", "TVC"),
        "CL2Y": ("CL02Y", "TVC"),
        "CL5Y": ("CL05Y", "TVC"),
        "CL10Y": ("CL10Y", "TVC"),
    }

    with ThreadPoolExecutor(max_workers=10) as pool:
        f_vc = {f: pool.submit(_descargar_vc_fondo, f, anios, refrescar) for f in FONDOS}
        f_bc = {tb: pool.submit(_tabla_bcch, tb, anios, refrescar) for tb in TABLAS_BCCH}
        f_yf = {k: pool.submit(_serie_yf, k, sym, min_anio, refrescar) for k, sym in yf_map.items()}
        f_tv = {k: pool.submit(_serie_tv_diaria, k, sym, ex, 520, refrescar) for k, (sym, ex) in tv_map.items()}

        for f, fut in f_vc.items():
            vc_raw[f] = fut.result()
        for tb, fut in f_bc.items():
            bcch_raw[tb] = fut.result()
        for k, fut in f_yf.items():
            yf_raw[k] = fut.result()
        for k, fut in f_tv.items():
            tv_raw[k] = fut.result()

    bcch = {}
    for nombre, (tb, patron) in SERIES_BCCH.items():
        df_tb = bcch_raw.get(tb, pd.DataFrame())
        if not df_tb.empty:
            sub = df_tb[df_tb["serie"].astype(str).str.contains(patron, case=False, regex=False)]
            s = sub.set_index("fecha")["valor"].sort_index()
            bcch[nombre] = s[~s.index.duplicated(keep="last")]
        else:
            bcch[nombre] = pd.Series(dtype=float)

    # IPSA diario con respaldo ECH * Dólar
    ipsa = tv_raw.get("IPSA", pd.Series(dtype=float))
    if len(ipsa) < 100 and not yf_raw["ECH"].empty and not bcch["Dólar observado"].empty:
        fx_al = bcch["Dólar observado"].reindex(yf_raw["ECH"].index, method="ffill").bfill()
        ipsa = (yf_raw["ECH"] * fx_al).dropna().rename("IPSA")

    # Series diarias consolidadas de tasas EE.UU. y Chile (TV con respaldo Yahoo / BCCh)
    tasas_diarias = {
        "US 2Y": tv_raw["US2Y"],
        "US 5Y": tv_raw["US5Y"] if not tv_raw["US5Y"].empty else yf_raw["UST5Y_YF"],
        "US 10Y": tv_raw["US10Y"] if not tv_raw["US10Y"].empty else yf_raw["UST10Y_YF"],
        "US 30Y": tv_raw["US30Y"] if not tv_raw["US30Y"].empty else yf_raw["UST30Y_YF"],
        "Chile BTP 2Y (Pesos)": bcch["BTP 2Y (%)"].combine_first(tv_raw["CL2Y"]),
        "Chile BTP 5Y (Pesos)": bcch["BTP 5Y (%)"].combine_first(tv_raw["CL5Y"]),
        "Chile BTP 10Y (Pesos)": bcch["BTP 10Y (%)"].combine_first(tv_raw["CL10Y"]),
        "Chile BTU 2Y (UF)": bcch["BTU 2Y (%)"],
        "Chile BTU 5Y (UF)": bcch["BTU 5Y (%)"],
        "Chile BTU 10Y (UF)": bcch["BTU 10Y (%)"],
        "Chile TPM": bcch["TPM (%)"],
    }
    # Incorporar el dato más reciente de TradingView al final de BTP si BCCh tiene 1-2 días de rezago
    for pl, k_tv in (("2Y", "CL2Y"), ("5Y", "CL5Y"), ("10Y", "CL10Y")):
        k_btp = f"Chile BTP {pl} (Pesos)"
        if not tv_raw[k_tv].empty:
            s_comb = pd.concat([tasas_diarias[k_btp], tv_raw[k_tv].tail(3)]).sort_index()
            tasas_diarias[k_btp] = s_comb[~s_comb.index.duplicated(keep="first")]

    ust10_ref = tasas_diarias["US 10Y"] if not tasas_diarias["US 10Y"].empty else yf_raw["UST10Y_YF"]

    piv_vc, piv_pat = {}, {}
    for f in FONDOS:
        df_f = vc_raw[f]
        if not df_f.empty:
            piv_vc[f] = df_f.pivot_table(index="fecha", columns="afp", values="valor_cuota").sort_index().ffill()
            piv_pat[f] = df_f.pivot_table(index="fecha", columns="afp", values="patrimonio").sort_index().ffill()

    fechas_comunes = sorted(set.intersection(*(set(piv_vc[f].index) for f in FONDOS if f in piv_vc))) if piv_vc else []
    dias_habiles = []
    for i, fec in enumerate(fechas_comunes):
        if i == 0:
            dias_habiles.append(fec)
            continue
        f_prev = fechas_comunes[i - 1]
        cambio = max(float((piv_vc[f].loc[fec] - piv_vc[f].loc[f_prev]).abs().max()) for f in FONDOS if f in piv_vc)
        if cambio > 1e-6:
            dias_habiles.append(fec)

    dias_idx = pd.DatetimeIndex(dias_habiles)
    uf_s = bcch["UF ($)"]

    ret_nom = pd.DataFrame(index=dias_idx[1:], columns=FONDOS, dtype=float)
    ret_uf = pd.DataFrame(index=dias_idx[1:], columns=FONDOS, dtype=float)
    for f in FONDOS:
        if f not in piv_vc:
            continue
        vc_h = piv_vc[f].reindex(dias_idx)
        pat_h = piv_pat[f].reindex(dias_idx)
        r_afp = vc_h.pct_change(fill_method=None)
        w_prev = pat_h.shift(1)
        r_sys = (r_afp * w_prev).sum(axis=1) / w_prev.sum(axis=1)
        ret_nom[f] = r_sys.iloc[1:] * 100.0

        uf_vals = pd.Series([valor_en(uf_s, d) for d in dias_idx], index=dias_idx)
        r_uf_d = uf_vals.pct_change(fill_method=None).iloc[1:]
        ret_uf[f] = (((1.0 + r_sys.iloc[1:]) / (1.0 + r_uf_d)) - 1.0) * 100.0

    return {
        "piv_vc": piv_vc,
        "piv_pat": piv_pat,
        "dias_habiles": dias_idx,
        "ret_nom_diario": ret_nom,
        "ret_uf_diario": ret_uf,
        "bcch": bcch,
        "tasas_diarias": tasas_diarias,
        "acwi": yf_raw["ACWI"],
        "ust10": ust10_ref,
        "ipsa": ipsa,
    }


def construir_vista_tasas(bundle: dict) -> dict:
    """Construye la tabla resumen fácil de leer, series mensuales (12M) y curvas Hoy vs. Hace 1 Mes."""
    td = bundle["tasas_diarias"]
    hoy_ts = pd.Timestamp(dt.date.today())
    hace_1m = hoy_ts - pd.Timedelta(days=30)
    fin_anio_ant = pd.Timestamp(hoy_ts.year - 1, 12, 31)

    def _stats_tasa(s: pd.Series):
        s = s.dropna().sort_index()
        if len(s) < 2:
            return np.nan, np.nan, np.nan, np.nan
        act = float(s.iloc[-1])
        ant = float(s.iloc[-2])
        m1 = valor_en(s, hace_1m)
        yd = valor_en(s, fin_anio_ant)
        if np.isnan(yd):
            yd = float(s.iloc[0])
        return act, (act - ant) * 100.0, (act - m1) * 100.0, (act - yd) * 100.0

    definicion = [
        ("🇺🇸 EE.UU. Bono 2 Años", "US 2Y", "Expectativa cercana de tasa Fed"),
        ("🇺🇸 EE.UU. Bono 5 Años", "US 5Y", "Tramo medio curva dólar"),
        ("🇺🇸 EE.UU. Bono 10 Años", "US 10Y", "Referencia global renta fija"),
        ("🇺🇸 EE.UU. Bono 30 Años", "US 30Y", "Largo plazo EE.UU."),
        ("🇨🇱 Chile TPM (BCCh)", "Chile TPM", "Tasa de Política Monetaria vigente"),
        ("🇨🇱 Chile Bono Pesos 2Y (BTP)", "Chile BTP 2Y (Pesos)", "Tasa nominal corta local"),
        ("🇨🇱 Chile Bono Pesos 5Y (BTP)", "Chile BTP 5Y (Pesos)", "Tasa nominal media local"),
        ("🇨🇱 Chile Bono Pesos 10Y (BTP)", "Chile BTP 10Y (Pesos)", "Referencia nominal larga Chile"),
        ("🇨🇱 Chile Bono UF 2Y (BTU)", "Chile BTU 2Y (UF)", "Tasa real UF corta"),
        ("🇨🇱 Chile Bono UF 5Y (BTU)", "Chile BTU 5Y (UF)", "Tasa real UF media (Fondos C/D/E)"),
        ("🇨🇱 Chile Bono UF 10Y (BTU)", "Chile BTU 10Y (UF)", "Tasa real UF larga (clave Fondos D/E y RV)"),
    ]

    filas = []
    for etiqueta, clave, lectura in definicion:
        act, d_dia, d_mes, d_ytd = _stats_tasa(td.get(clave, pd.Series(dtype=float)))
        if not np.isnan(act):
            filas.append(
                {
                    "Tasa de Interés": etiqueta,
                    "Nivel Actual": f"{act:.2f}%",
                    "Cambio Día (pb)": round(d_dia, 1),
                    "Cambio 1 Mes (pb)": round(d_mes, 1),
                    "Cambio Año YTD (pb)": round(d_ytd, 1),
                    "Guía rápida": lectura,
                }
            )

    # Agregar 2 filas de diferenciales clave (Spreads)
    s_us10, s_us2 = td.get("US 10Y", pd.Series(dtype=float)).dropna(), td.get("US 2Y", pd.Series(dtype=float)).dropna()
    if len(s_us10) >= 2 and len(s_us2) >= 2:
        j_sp = pd.concat([s_us10.rename("u10"), s_us2.rename("u2")], axis=1).ffill().dropna()
        sp_s = (j_sp["u10"] - j_sp["u2"]) * 100.0
        act_sp = float(sp_s.iloc[-1])
        filas.insert(
            4,
            {
                "Tasa de Interés": "📐 Pendiente EE.UU. (10Y − 2Y)",
                "Nivel Actual": f"{act_sp:+.0f} pb",
                "Cambio Día (pb)": round(float(sp_s.iloc[-1] - sp_s.iloc[-2]), 1),
                "Cambio 1 Mes (pb)": round(float(act_sp - valor_en(sp_s, hace_1m)), 1),
                "Cambio Año YTD (pb)": round(float(act_sp - valor_en(sp_s, fin_anio_ant)), 1),
                "Guía rápida": "Positiva = curva normal; negativa = invertida",
            },
        )

    s_cl10 = td.get("Chile BTP 10Y (Pesos)", pd.Series(dtype=float)).dropna()
    if len(s_cl10) >= 2 and len(s_us10) >= 2:
        j_dif = pd.concat([s_cl10.rename("cl"), s_us10.rename("us")], axis=1).ffill().dropna()
        dif_s = (j_dif["cl"] - j_dif["us"]) * 100.0
        act_dif = float(dif_s.iloc[-1])
        filas.append(
            {
                "Tasa de Interés": "🌎 Diferencial Chile − EE.UU. (10Y)",
                "Nivel Actual": f"{act_dif:+.0f} pb",
                "Cambio Día (pb)": round(float(dif_s.iloc[-1] - dif_s.iloc[-2]), 1),
                "Cambio 1 Mes (pb)": round(float(act_dif - valor_en(dif_s, hace_1m)), 1),
                "Cambio Año YTD (pb)": round(float(act_dif - valor_en(dif_s, fin_anio_ant)), 1),
                "Guía rápida": "Diferencia entre bono 10Y en pesos y Tesoro EE.UU.",
            }
        )

    # Series mensuales (cierre de cada mes de los últimos 13 meses)
    corte_13m = (hoy_ts - pd.DateOffset(months=13)).replace(day=1)

    def _mensualizar(claves: list[str]) -> pd.DataFrame:
        d = pd.DataFrame({k: td[k] for k in claves if k in td and not td[k].empty}).sort_index()
        if d.empty:
            return pd.DataFrame()
        d = d[d.index >= corte_13m].ffill()
        m = d.resample("ME").last().dropna(how="all")
        m.index = [f"{MESES_NOMBRES[x.month - 1]}-{str(x.year)[2:]}" for x in m.index]
        return m

    mensual_us = _mensualizar(["US 2Y", "US 5Y", "US 10Y", "US 30Y"])
    mensual_cl = _mensualizar(["Chile TPM", "Chile BTP 10Y (Pesos)", "Chile BTP 5Y (Pesos)", "Chile BTU 10Y (UF)", "Chile BTU 5Y (UF)"])

    # Curvas por plazo: Hoy vs. Hace 1 Mes
    plazos_us = [("2Y", "US 2Y"), ("5Y", "US 5Y"), ("10Y", "US 10Y"), ("30Y", "US 30Y")]
    curva_us = pd.DataFrame(
        [
            {
                "Plazo": p,
                "Hoy": float(td[k].dropna().iloc[-1]) if not td[k].dropna().empty else np.nan,
                "Hace 1 Mes": valor_en(td[k], hace_1m),
            }
            for p, k in plazos_us
        ]
    )

    plazos_cl = ["2Y", "5Y", "10Y"]
    curva_cl = pd.DataFrame(
        [
            {
                "Plazo": p,
                "BTP Pesos (Hoy)": float(td[f"Chile BTP {p} (Pesos)"].dropna().iloc[-1])
                if not td[f"Chile BTP {p} (Pesos)"].dropna().empty
                else np.nan,
                "BTP Pesos (Hace 1 Mes)": valor_en(td[f"Chile BTP {p} (Pesos)"], hace_1m),
                "BTU UF (Hoy)": float(td[f"Chile BTU {p} (UF)"].dropna().iloc[-1])
                if not td[f"Chile BTU {p} (UF)"].dropna().empty
                else np.nan,
                "BTU UF (Hace 1 Mes)": valor_en(td[f"Chile BTU {p} (UF)"], hace_1m),
            }
            for p in plazos_cl
        ]
    )

    return {
        "tabla_resumen": pd.DataFrame(filas),
        "mensual_us": mensual_us,
        "mensual_cl": mensual_cl,
        "curva_us": curva_us,
        "curva_cl": curva_cl,
    }


def _drivers_tramo(f0: pd.Timestamp, f1: pd.Timestamp, bundle: dict, usar_rezago_ext: bool = False) -> dict:
    f0_ext = f0 - pd.Timedelta(days=1) if usar_rezago_ext else f0
    f1_ext = f1 - pd.Timedelta(days=1) if usar_rezago_ext else f1

    def _pct(s, a, b):
        v0, v1 = valor_en(s, a), valor_en(s, b)
        return ((v1 / v0) - 1.0) * 100.0 if (v0 and not np.isnan(v0) and not np.isnan(v1)) else np.nan

    def _pb(s, a, b):
        v0, v1 = valor_en(s, a), valor_en(s, b)
        return (v1 - v0) * 100.0 if (not np.isnan(v0) and not np.isnan(v1)) else np.nan

    return {
        "acwi_pct": _pct(bundle["acwi"], f0_ext, f1_ext),
        "dolar_pct": _pct(bundle["bcch"]["Dólar observado"], f0, f1),
        "ipsa_pct": _pct(bundle["ipsa"], f0, f1),
        "btu10_pb": _pb(bundle["bcch"]["BTU 10Y (%)"], f0, f1),
        "btp10_pb": _pb(bundle["bcch"]["BTP 10Y (%)"], f0, f1),
        "ust10_pb": _pb(bundle["ust10"], f0_ext, f1_ext),
    }


def _explicacion_simple(etiqueta: str, r_uf: dict[str, float], drv: dict, es_diario: bool = False) -> str:
    ra, re_ = r_uf.get("A", 0.0), r_uf.get("E", 0.0)
    acwi = drv["acwi_pct"]
    fx = drv["dolar_pct"]
    btu = drv["btu10_pb"]
    ust = drv["ust10_pb"]
    nota_t1 = " (cierre internacional previo)" if es_diario else ""

    dir_ab = "avanzaron" if ra >= 0 else "retrocedieron"
    dir_de = "obtuvieron resultados positivos" if re_ >= 0 else "registraron bajas"
    efecto_tasas = (
        "caída en las tasas de interés (mayor valorización de bonos)"
        if (not np.isnan(btu) and btu <= 0)
        else "alza en las tasas de interés (menor valorización de bonos)"
    )

    acwi_str = f"{acwi:+.2f}%" if not np.isnan(acwi) else "s/i"
    fx_str = f"{fx:+.2f}%" if not np.isnan(fx) else "s/i"
    btu_str = f"{btu:+.0f} pb" if not np.isnan(btu) else "s/i"
    ust_str = f"{ust:+.0f} pb" if not np.isnan(ust) else "s/i"

    return (
        f"**Lectura rápida ({etiqueta}):** Los fondos más riesgosos (**A: {ra:+.2f}% UF** / **B: {r_uf.get('B', 0.0):+.2f}% UF**) "
        f"{dir_ab} en línea con las bolsas globales (`MSCI ACWI` {acwi_str}{nota_t1}) y el tipo de cambio (`Dólar` {fx_str}). "
        f"Los fondos más conservadores (**D: {r_uf.get('D', 0.0):+.2f}% UF** / **E: {re_:+.2f}% UF**) {dir_de}, "
        f"explicados por la {efecto_tasas} (`BTU 10Y` {btu_str}; `Tesoro EE.UU. 10Y` {ust_str}{nota_t1})."
    )


def resumen_dia(fecha_sel: pd.Timestamp, bundle: dict) -> dict | None:
    dias = bundle["dias_habiles"]
    pos = dias.get_indexer([pd.Timestamp(fecha_sel)])[0]
    if pos <= 0:
        return None
    f0, f1 = dias[pos - 1], dias[pos]
    r_nom = bundle["ret_nom_diario"].loc[f1].to_dict()
    r_uf = bundle["ret_uf_diario"].loc[f1].to_dict()
    drv = _drivers_tramo(f0, f1, bundle, usar_rezago_ext=True)
    texto = _explicacion_simple(f"{f1:%d-%m-%Y}", r_uf, drv, es_diario=True)
    return {"f0": f0, "f1": f1, "r_nom": r_nom, "r_uf": r_uf, "drivers": drv, "texto": texto}


def _fechas_mes(periodo: str, dias: pd.DatetimeIndex) -> tuple[pd.Timestamp | None, pd.Timestamp | None, bool]:
    p_ant = mes_mas(periodo, -1)
    d_ant = dias[dias.strftime("%Y%m") == p_ant]
    d_mes = dias[dias.strftime("%Y%m") == periodo]
    if len(d_mes) == 0:
        return None, None, False
    f0 = d_ant[-1] if len(d_ant) > 0 else d_mes[0]
    if f0 >= d_mes[-1]:
        return None, None, False
    fin_cal = pd.Timestamp(int(periodo[:4]), int(periodo[4:]), 1) + pd.offsets.MonthEnd(0)
    es_mtd = d_mes[-1] < (fin_cal - pd.Timedelta(days=3))
    return f0, d_mes[-1], es_mtd


def _retornos_tramo(f0: pd.Timestamp, f1: pd.Timestamp, bundle: dict) -> tuple[dict[str, float], dict[str, float]]:
    uf0, uf1 = valor_en(bundle["bcch"]["UF ($)"], f0), valor_en(bundle["bcch"]["UF ($)"], f1)
    duf = (uf1 / uf0 - 1.0) if (uf0 and not np.isnan(uf0) and not np.isnan(uf1)) else 0.0
    r_nom, r_uf = {}, {}
    for f in FONDOS:
        vc_df = bundle["piv_vc"].get(f)
        pat_df = bundle["piv_pat"].get(f)
        if vc_df is None or pat_df is None:
            continue
        v0, v1 = vc_df.asof(f0), vc_df.asof(f1)
        w0 = pat_df.asof(f0)
        ok = v0.notna() & v1.notna() & w0.notna()
        if ok.any():
            rn = float(((v1[ok] / v0[ok] - 1.0) * w0[ok]).sum() / w0[ok].sum())
            r_nom[f] = rn * 100.0
            r_uf[f] = ((1.0 + rn) / (1.0 + duf) - 1.0) * 100.0
    return r_nom, r_uf


def resumen_mes(periodo: str, bundle: dict) -> dict | None:
    dias = bundle["dias_habiles"]
    f0, f1, es_mtd = _fechas_mes(periodo, dias)
    if f0 is None or f1 is None:
        return None
    r_nom, r_uf = _retornos_tramo(f0, f1, bundle)
    drv = _drivers_tramo(f0, f1, bundle, usar_rezago_ext=True)
    etq = f"{nombre_mes(periodo)} (al {f1:%d-%m-%Y})" if es_mtd else nombre_mes(periodo)
    texto = _explicacion_simple(etq, r_uf, drv, es_diario=False)

    per_ult = dias[-1].strftime("%Y%m")
    hist_rows = []
    for p in [mes_mas(per_ult, -k) for k in range(11, -1, -1)]:
        fa, fb, mtd_p = _fechas_mes(p, dias)
        if fa is not None and fb is not None:
            _, ruf_p = _retornos_tramo(fa, fb, bundle)
            fila = {"Mes": f"{nombre_mes(p)}*" if mtd_p else nombre_mes(p)}
            for f in FONDOS:
                fila[f"Fondo {f}"] = round(ruf_p.get(f, np.nan), 2)
            hist_rows.append(fila)

    return {
        "periodo": periodo,
        "f0": f0,
        "f1": f1,
        "es_mtd": es_mtd,
        "r_nom": r_nom,
        "r_uf": r_uf,
        "drivers": drv,
        "texto": texto,
        "tabla_12m": pd.DataFrame(hist_rows),
    }


def resumen_anual(modo: str, bundle: dict) -> dict | None:
    dias = bundle["dias_habiles"]
    if len(dias) < 10:
        return None
    f_ult = dias[-1]
    per_ult = f_ult.strftime("%Y%m")

    if modo == "YTD":
        periodos = lista_meses(f"{f_ult.year}01", per_ult)
        etq = f"Año {f_ult.year} a la fecha (al {f_ult:%d-%m-%Y})"
    elif modo == "12M":
        periodos = [mes_mas(per_ult, -k) for k in range(11, -1, -1)]
        etq = f"Últimos 12 Meses ({nombre_mes(periodos[0])} – {nombre_mes(periodos[-1])})"
    else:
        anio_sel = int(modo)
        periodos = lista_meses(f"{anio_sel}01", f"{anio_sel}12")
        etq = f"Año {anio_sel}"

    tramos = [(_fechas_mes(p, dias), p) for p in periodos]
    tramos = [(t, p) for t, p in tramos if t[0] is not None and t[1] is not None]
    if not tramos:
        return None

    f_inicio = tramos[0][0][0]
    f_fin = tramos[-1][0][1]
    r_nom, r_uf = _retornos_tramo(f_inicio, f_fin, bundle)
    drv = _drivers_tramo(f_inicio, f_fin, bundle, usar_rezago_ext=True)
    texto = _explicacion_simple(etq, r_uf, drv, es_diario=False)

    sub_dias = dias[(dias >= f_inicio) & (dias <= f_fin)]
    ret_uf_sub = bundle["ret_uf_diario"].reindex(sub_dias[1:]).fillna(0.0)
    idx_uf = pd.DataFrame(100.0, index=sub_dias, columns=FONDOS)
    if len(sub_dias) > 1:
        idx_uf.iloc[1:] = (1.0 + ret_uf_sub / 100.0).cumprod().to_numpy() * 100.0

    filas_m = []
    for (fa, fb, mtd_p), p in tramos:
        _, ruf_p = _retornos_tramo(fa, fb, bundle)
        fila = {"Mes": f"{nombre_mes(p)}*" if mtd_p else nombre_mes(p)}
        for f in FONDOS:
            fila[f"Fondo {f}"] = round(ruf_p.get(f, np.nan), 2)
        filas_m.append(fila)

    return {
        "etiqueta": etq,
        "f_inicio": f_inicio,
        "f_fin": f_fin,
        "r_nom": r_nom,
        "r_uf": r_uf,
        "drivers": drv,
        "texto": texto,
        "indice_uf_100": idx_uf,
        "tabla_meses": pd.DataFrame(filas_m),
    }

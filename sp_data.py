"""Motor unificado de datos públicos (SP, BCCh, Yahoo Finance y TradingView) para Mercados y Multifondos (A–E).

100% autónomo y consistente entre todas las pestañas (sin acceso a carpetas externas ni datos internos):
  - Una única serie maestra diaria+vivo por cada activo garantiza que Nivel, Δ Día, Δ MTD y Δ YTD sean idénticos
    en las tarjetas superiores, en las tablas del Monitor de Mercados y en los determinantes de Multifondos.
  - Definiciones estrictas:
      * Δ Día : variación respecto al cierre del día hábil inmediatamente anterior.
      * Δ MTD : variación acumulada en el mes calendario actual (contra el último cierre del mes anterior).
      * Δ YTD : variación acumulada en el año calendario actual (contra el último cierre de diciembre anterior).
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import io
import logging
from pathlib import Path
import re
import time

import numpy as np
import pandas as pd
import requests
import yfinance as yf

try:
    from tvDatafeed import Interval, TvDatafeed

    logging.getLogger("tvDatafeed").setLevel(logging.ERROR)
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
    "Chile TPM": ("tpm", "política monetaria"),
    "Dólar Observado (BCCh)": ("dolar", "Dólar observado"),
    "UF ($)": ("uf", "fomento"),
    "BTP 2Y_BCCH": ("tasas_clp", "pesos a 2 años"),
    "BTP 5Y_BCCH": ("tasas_clp", "pesos a 5 años"),
    "BTP 10Y_BCCH": ("tasas_clp", "pesos a 10 años"),
    "Chile BTU 2Y (UF)": ("tasas_uf", "UF a 2 años"),
    "Chile BTU 5Y (UF)": ("tasas_uf", "UF a 5 años"),
    "Chile BTU 10Y (UF)": ("tasas_uf", "UF a 10 años"),
}

YAHOO_SERIES = {
    "CLP_YF": "CLP=X",
    "DXY (Dólar Global)": "DX-Y.NYB",
    "Cobre COMEX (US$/lb)": "HG=F",
    "Petróleo WTI (US$/bbl)": "CL=F",
    "USD/BRL (Real Brasileño)": "BRL=X",
    "USD/MXN (Peso Mexicano)": "MXN=X",
    "USD/COP (Peso Colombiano)": "COP=X",
    "EUR/USD (Euro)": "EURUSD=X",
    "USD/JPY (Yen Japonés)": "JPY=X",
    "VIX (Vol. Acciones)": "^VIX",
    "MOVE (Vol. Bonos EE.UU.)": "^MOVE",
    "MSCI ACWI (Mundo Total)": "ACWI",
    "Mercados Emergentes (EEM)": "EEM",
    "S&P 500 (EE.UU.)": "^GSPC",
    "Nasdaq (EE.UU.)": "^IXIC",
    "Dow Jones (EE.UU.)": "^DJI",
    "DAX (Alemania)": "^GDAXI",
    "FTSE 100 (Reino Unido)": "^FTSE",
    "Nikkei 225 (Japón)": "^N225",
    "Bovespa (Brasil)": "^BVSP",
    "Chile ETF (ECH, US$)": "ECH",
    "RF Global Grado Inv. (AGG)": "AGG",
    "Deuda Emergente USD (EMB)": "EMB",
    "Bonos High Yield Global (HYG)": "HYG",
    "UST2Y_YF": "2YY=F",
    "UST5Y_YF": "^FVX",
    "UST10Y_YF": "^TNX",
    "UST30Y_YF": "^TYX",
}

TV_SERIES = {
    "USD/CLP Spot": ("USDCLP", "FX_IDC"),
    "S&P IPSA (Chile)": ("SP_IPSA", "BCS"),
    "US 2Y": ("US02Y", "TVC"),
    "US 5Y": ("US05Y", "TVC"),
    "US 10Y": ("US10Y", "TVC"),
    "US 30Y": ("US30Y", "TVC"),
    "CL2Y": ("CL02Y", "TVC"),
    "CL5Y": ("CL05Y", "TVC"),
    "CL10Y": ("CL10Y", "TVC"),
}

# Grupos de determinantes que se muestran en las pestañas Diaria, Mensual (MTD) y Anual (YTD)
# (nombre_serie, etiqueta_corta, es_externo_t1, tipo_unidad)
DETERMINANTES_BOLSAS_FX = [
    ("MSCI ACWI (Mundo Total)", "MSCI ACWI (Acciones Mundo)", True, "pct"),
    ("S&P 500 (EE.UU.)", "S&P 500 (EE. UU.)", True, "pct"),
    ("Nasdaq (EE.UU.)", "Nasdaq (Tecnológicas EE. UU.)", True, "pct"),
    ("Mercados Emergentes (EEM)", "Mercados Emergentes (EEM)", True, "pct"),
    ("DAX (Alemania)", "DAX (Europa / Alemania)", True, "pct"),
    ("Nikkei 225 (Japón)", "Nikkei 225 (Japón)", True, "pct"),
    ("Bovespa (Brasil)", "Bovespa (Brasil)", True, "pct"),
    ("S&P IPSA (Chile)", "S&P IPSA (Bolsa Local)", False, "pct"),
    ("Dólar Observado (BCCh)", "Dólar Observado BCCh", False, "pct"),
    ("USD/CLP Spot", "USD/CLP Spot Mercado", False, "pct"),
    ("Cobre COMEX (US$/lb)", "Cobre COMEX (US$/lb)", True, "pct"),
    ("UF ($)", "UF ($)", False, "pct"),
]

DETERMINANTES_RENTA_FIJA = [
    ("Chile BTU 5Y (UF)", "Chile Bono UF 5 Años (BTU)", False, "pb"),
    ("Chile BTU 10Y (UF)", "Chile Bono UF 10 Años (BTU)", False, "pb"),
    ("Chile BTP 5Y (Pesos)", "Chile Bono Pesos 5 Años (BTP)", False, "pb"),
    ("Chile BTP 10Y (Pesos)", "Chile Bono Pesos 10 Años (BTP)", False, "pb"),
    ("US 2Y", "EE. UU. Treasury 2 Años", True, "pb"),
    ("US 10Y", "EE. UU. Treasury 10 Años", True, "pb"),
    ("US 30Y", "EE. UU. Treasury 30 Años", True, "pb"),
    ("RF Global Grado Inv. (AGG)", "ETF Bonos Globales Grado Inv. (AGG)", True, "pct"),
    ("Deuda Emergente USD (EMB)", "ETF Deuda Soberana Emergente (EMB)", True, "pct"),
    ("Bonos High Yield Global (HYG)", "ETF Bonos High Yield Global (HYG)", True, "pct"),
]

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


def _serie_tv_diaria(clave: str, simbolo: str, exchange: str, n_bars: int = 600, refrescar: bool = False) -> pd.Series:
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


def _despike(s: pd.Series, umbral: float = 0.012) -> pd.Series:
    """Elimina cierres diarios espurios (saltos que se revierten al día siguiente), típicos de Yahoo en divisas."""
    s = s.dropna().sort_index()
    if len(s) < 7:
        return s
    med = s.rolling(5, center=True, min_periods=3).median()
    return s[((s / med) - 1.0).abs() <= umbral]


def _mas_reciente(*cands: pd.Series | None) -> pd.Series:
    """Entre varias fuentes de un mismo activo, usa la que tenga el dato más reciente (evita cachés viejos)."""
    validas = [c.dropna() for c in cands if c is not None and not c.dropna().empty]
    if not validas:
        return pd.Series(dtype=float)
    return max(validas, key=lambda x: x.index[-1])


def _extender_con_proxy(base: pd.Series, proxy: pd.Series) -> pd.Series:
    """Si `base` quedó atrasada, la prolonga con los retornos del `proxy` (reescalado al último nivel de `base`)."""
    base, proxy = base.dropna(), proxy.dropna()
    if base.empty:
        return proxy
    if proxy.empty or (proxy.index[-1] - base.index[-1]).days <= 2:
        return base
    ref = valor_en(proxy, base.index[-1])
    if np.isnan(ref) or ref == 0:
        return base
    nuevo = proxy[proxy.index > base.index[-1]] / ref * float(base.iloc[-1])
    return pd.concat([base, nuevo]).sort_index()


def calcular_metricas_serie(s: pd.Series | None, unidad: str = "pct") -> dict:
    """Fórmula única para toda la app: Nivel Actual, Δ Día (vs T-1), Δ MTD (vs cierre mes ant.) y Δ YTD (vs cierre dic ant.)."""
    if s is None or s.dropna().empty:
        return {}
    s = s.dropna().sort_index()
    f_ult = s.index[-1]
    v_ult = float(s.iloc[-1])
    v_ant = float(s.iloc[-2]) if len(s) >= 2 else v_ult

    ini_mes = pd.Timestamp(f_ult.year, f_ult.month, 1)
    s_pre_mes = s[s.index < ini_mes]
    v_mtd = float(s_pre_mes.iloc[-1]) if not s_pre_mes.empty else float(s.iloc[0])

    ini_anio = pd.Timestamp(f_ult.year, 1, 1)
    s_pre_anio = s[s.index < ini_anio]
    v_ytd = float(s_pre_anio.iloc[-1]) if not s_pre_anio.empty else float(s.iloc[0])

    def _var(a: float, b: float) -> float:
        if np.isnan(a) or np.isnan(b):
            return np.nan
        if unidad == "pb":
            return (a - b) * 100.0
        if unidad == "pb_directo":
            return a - b
        return ((a / b) - 1.0) * 100.0 if b != 0 else np.nan

    return {
        "ultimo": v_ult,
        "fecha": f_ult,
        "cierre_dia_ant": v_ant,
        "cierre_mes_ant": v_mtd,
        "cierre_anio_ant": v_ytd,
        "d_dia": _var(v_ult, v_ant),
        "d_mtd": _var(v_ult, v_mtd),
        "d_ytd": _var(v_ult, v_ytd),
    }


def cargar_datos_multifondos(refrescar: bool = False) -> dict:
    """Carga unificada de Valores Cuota SP, series BCCh y todas las series de mercado (Bolsas, FX, Commodities y Tasas)."""
    hoy = dt.date.today()
    anios = [hoy.year - 1, hoy.year]
    min_anio = min(anios)

    vc_raw, bcch_raw, yf_raw, tv_raw = {}, {}, {}, {}

    with ThreadPoolExecutor(max_workers=10) as pool:
        f_vc = {f: pool.submit(_descargar_vc_fondo, f, anios, refrescar) for f in FONDOS}
        f_bc = {tb: pool.submit(_tabla_bcch, tb, anios, refrescar) for tb in TABLAS_BCCH}
        f_yf = {k: pool.submit(_serie_yf, k, sym, min_anio, refrescar) for k, sym in YAHOO_SERIES.items()}

        # Limitar concurrencia hacia WebSocket de TradingView a 3 hilos para evitar timeouts por rate-limit
        with ThreadPoolExecutor(max_workers=3) as tv_pool:
            f_tv = {k: tv_pool.submit(_serie_tv_diaria, k, sym, ex, 600, refrescar) for k, (sym, ex) in TV_SERIES.items()}
            for k, fut in f_tv.items():
                tv_raw[k] = fut.result()

        for f, fut in f_vc.items():
            vc_raw[f] = fut.result()
        for tb, fut in f_bc.items():
            bcch_raw[tb] = fut.result()
        for k, fut in f_yf.items():
            yf_raw[k] = fut.result()

    bcch = {}
    for nombre, (tb, patron) in SERIES_BCCH.items():
        df_tb = bcch_raw.get(tb, pd.DataFrame())
        if not df_tb.empty:
            sub = df_tb[df_tb["serie"].astype(str).str.contains(patron, case=False, regex=False)]
            s = sub.set_index("fecha")["valor"].sort_index()
            bcch[nombre] = s[~s.index.duplicated(keep="last")]
        else:
            bcch[nombre] = pd.Series(dtype=float)

    # Construir diccionario maestro `series_mercado` (una sola fuente de verdad para toda la app)
    series_mercado: dict[str, pd.Series] = {}

    # 1. Yahoo base
    for k, s in yf_raw.items():
        if not k.endswith("_YF"):
            series_mercado[k] = s

    # 2. BCCh oficial
    for k in ("Chile TPM", "Dólar Observado (BCCh)", "UF ($)", "Chile BTU 2Y (UF)", "Chile BTU 5Y (UF)", "Chile BTU 10Y (UF)"):
        series_mercado[k] = bcch.get(k, pd.Series(dtype=float))

    # 3. USD/CLP Spot (prioriza TradingView FX_IDC:USDCLP que no tiene saltos espurios de cierre en Yahoo)
    series_mercado["USD/CLP Spot"] = _mas_reciente(
        tv_raw.get("USD/CLP Spot"), _despike(yf_raw.get("CLP_YF", pd.Series(dtype=float)))
    )

    # 4. S&P IPSA (TradingView BCS:SP_IPSA con respaldo ECH * Dólar)
    ipsa_tv = tv_raw.get("S&P IPSA (Chile)", pd.Series(dtype=float))
    ech_s = series_mercado.get("Chile ETF (ECH, US$)", pd.Series(dtype=float))
    fx_s = series_mercado.get("Dólar Observado (BCCh)", pd.Series(dtype=float))
    proxy_ipsa = (
        (ech_s * fx_s.reindex(ech_s.index, method="ffill").bfill()).dropna()
        if (not ech_s.empty and not fx_s.empty)
        else pd.Series(dtype=float)
    )
    series_mercado["S&P IPSA (Chile)"] = (
        _extender_con_proxy(ipsa_tv, proxy_ipsa) if len(ipsa_tv) >= 100 else proxy_ipsa
    )

    # 5. Tasas EE. UU. y Chile BTP (BCCh secundario + últimos días TV si BCCh aún no publica hoy)
    series_mercado["US 2Y"] = _mas_reciente(tv_raw.get("US 2Y"), yf_raw.get("UST2Y_YF"))
    series_mercado["US 5Y"] = _mas_reciente(tv_raw.get("US 5Y"), yf_raw.get("UST5Y_YF"))
    series_mercado["US 10Y"] = _mas_reciente(tv_raw.get("US 10Y"), yf_raw.get("UST10Y_YF"))
    series_mercado["US 30Y"] = _mas_reciente(tv_raw.get("US 30Y"), yf_raw.get("UST30Y_YF"))

    for pl, k_bc, k_tv in (("2Y", "BTP 2Y_BCCH", "CL2Y"), ("5Y", "BTP 5Y_BCCH", "CL5Y"), ("10Y", "BTP 10Y_BCCH", "CL10Y")):
        nombre_btp = f"Chile BTP {pl} (Pesos)"
        s_base = bcch.get(k_bc, pd.Series(dtype=float)).combine_first(tv_raw.get(k_tv, pd.Series(dtype=float)))
        if not tv_raw.get(k_tv, pd.Series(dtype=float)).empty:
            s_comb = pd.concat([s_base, tv_raw[k_tv].tail(3)]).sort_index()
            s_base = s_comb[~s_comb.index.duplicated(keep="first")]
        series_mercado[nombre_btp] = s_base

    # 6. Spreads derivados en puntos base
    if not series_mercado["US 10Y"].empty and not series_mercado["US 2Y"].empty:
        j_u = pd.concat([series_mercado["US 10Y"].rename("a"), series_mercado["US 2Y"].rename("b")], axis=1).ffill().dropna()
        series_mercado["Pendiente EE.UU. (10Y − 2Y)"] = (j_u["a"] - j_u["b"]) * 100.0
    else:
        series_mercado["Pendiente EE.UU. (10Y − 2Y)"] = pd.Series(dtype=float)

    if not series_mercado["Chile BTP 10Y (Pesos)"].empty and not series_mercado["US 10Y"].empty:
        j_c = pd.concat(
            [series_mercado["Chile BTP 10Y (Pesos)"].rename("a"), series_mercado["US 10Y"].rename("b")], axis=1
        ).ffill().dropna()
        series_mercado["Diferencial Chile − EE.UU. (10Y)"] = (j_c["a"] - j_c["b"]) * 100.0
    else:
        series_mercado["Diferencial Chile − EE.UU. (10Y)"] = pd.Series(dtype=float)

    # Procesar Valores Cuota SP (días hábiles efectivos y retornos ponderados del sistema)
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
    uf_s = series_mercado["UF ($)"]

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
        "series_mercado": series_mercado,
    }


def construir_tablas_mercado(bundle: dict) -> dict:
    """Construye todas las tarjetas y tablas de la Pestaña 1 desde `series_mercado` con Día, MTD y YTD idénticos."""
    sm = bundle["series_mercado"]

    # 1. Métricas maestras de los 7 KPIs superiores (idénticas a sus filas en las tablas inferiores)
    kpis_orden = [
        ("USD/CLP", "USD/CLP Spot", "{:,.1f}", False),
        ("DXY (Dólar Global)", "DXY (Dólar Global)", "{:,.2f}", False),
        ("Cobre (US$/lb)", "Cobre COMEX (US$/lb)", "{:,.2f}", False),
        ("WTI (US$/bbl)", "Petróleo WTI (US$/bbl)", "{:,.2f}", False),
        ("S&P IPSA", "S&P IPSA (Chile)", "{:,.0f}", False),
        ("VIX (Acciones)", "VIX (Vol. Acciones)", "{:,.1f}", True),
        ("MOVE (Bonos EE.UU.)", "MOVE (Vol. Bonos EE.UU.)", "{:,.1f}", True),
    ]
    kpis = []
    for lbl, clave, fmt, inv in kpis_orden:
        m = calcular_metricas_serie(sm.get(clave), unidad="pct")
        kpis.append({"label": lbl, "clave": clave, "fmt": fmt, "invert": inv, "m": m})

    # 2. Tabla Divisas y Materias Primas
    filas_fx = []
    orden_fx = [
        "USD/CLP Spot",
        "Dólar Observado (BCCh)",
        "DXY (Dólar Global)",
        "Cobre COMEX (US$/lb)",
        "Petróleo WTI (US$/bbl)",
        "USD/BRL (Real Brasileño)",
        "USD/MXN (Peso Mexicano)",
        "USD/COP (Peso Colombiano)",
        "EUR/USD (Euro)",
        "USD/JPY (Yen Japonés)",
    ]
    for clave in orden_fx:
        m = calcular_metricas_serie(sm.get(clave), unidad="pct")
        if m:
            filas_fx.append(
                {
                    "Activo / Moneda": clave,
                    "Último": m["ultimo"],
                    "Δ Día": m["d_dia"],
                    "Δ MTD": m["d_mtd"],
                    "Δ YTD": m["d_ytd"],
                    "Fecha": m["fecha"].strftime("%d-%m"),
                }
            )

    # 3. Tabla Resumen de Tasas Chile y EE. UU. (en puntos base: Día, MTD, YTD)
    definicion_tasas = [
        ("🇺🇸 EE.UU. Bono 2 Años", "US 2Y", "pb", "Expectativa cercana de tasa Fed"),
        ("🇺🇸 EE.UU. Bono 5 Años", "US 5Y", "pb", "Tramo medio curva dólar"),
        ("🇺🇸 EE.UU. Bono 10 Años", "US 10Y", "pb", "Referencia global renta fija"),
        ("🇺🇸 EE.UU. Bono 30 Años", "US 30Y", "pb", "Largo plazo EE.UU."),
        ("📐 Pendiente EE.UU. (10Y − 2Y)", "Pendiente EE.UU. (10Y − 2Y)", "pb_directo", "Positiva = curva normal; negativa = invertida"),
        ("🇨🇱 Chile TPM (BCCh)", "Chile TPM", "pb", "Tasa de Política Monetaria vigente"),
        ("🇨🇱 Chile Bono Pesos 2Y (BTP)", "Chile BTP 2Y (Pesos)", "pb", "Tasa nominal corta local"),
        ("🇨🇱 Chile Bono Pesos 5Y (BTP)", "Chile BTP 5Y (Pesos)", "pb", "Tasa nominal media local"),
        ("🇨🇱 Chile Bono Pesos 10Y (BTP)", "Chile BTP 10Y (Pesos)", "pb", "Referencia nominal larga Chile"),
        ("🇨🇱 Chile Bono UF 2Y (BTU)", "Chile BTU 2Y (UF)", "pb", "Tasa real UF corta"),
        ("🇨🇱 Chile Bono UF 5Y (BTU)", "Chile BTU 5Y (UF)", "pb", "Tasa real UF media (Fondos C/D/E)"),
        ("🇨🇱 Chile Bono UF 10Y (BTU)", "Chile BTU 10Y (UF)", "pb", "Tasa real UF larga (clave Fondos D/E y RV)"),
        ("🌎 Diferencial Chile − EE.UU. (10Y)", "Diferencial Chile − EE.UU. (10Y)", "pb_directo", "Diferencia entre BTP 10Y en pesos y Tesoro EE.UU."),
    ]
    filas_tasas = []
    for etiqueta, clave, tipo_u, guia in definicion_tasas:
        m = calcular_metricas_serie(sm.get(clave), unidad=tipo_u)
        if m:
            niv_txt = f"{m['ultimo']:+.0f} pb" if tipo_u == "pb_directo" else f"{m['ultimo']:.2f}%"
            filas_tasas.append(
                {
                    "Tasa de Interés": etiqueta,
                    "Nivel Actual": niv_txt,
                    "Δ Día (pb)": round(m["d_dia"], 1),
                    "Δ MTD (pb)": round(m["d_mtd"], 1),
                    "Δ YTD (pb)": round(m["d_ytd"], 1),
                    "Fecha": m["fecha"].strftime("%d-%m"),
                    "Guía rápida": guia,
                }
            )

    # Cierres mensuales históricos de tasas (últimos 13 meses)
    hoy_ts = pd.Timestamp(dt.date.today())
    corte_13m = (hoy_ts - pd.DateOffset(months=13)).replace(day=1)
    claves_m = [
        "US 2Y", "US 5Y", "US 10Y", "US 30Y",
        "Chile TPM", "Chile BTP 10Y (Pesos)", "Chile BTP 5Y (Pesos)", "Chile BTU 10Y (UF)", "Chile BTU 5Y (UF)",
    ]
    d_m = pd.DataFrame({k: sm[k] for k in claves_m if k in sm and not sm[k].empty}).sort_index()
    if not d_m.empty:
        d_m = d_m[d_m.index >= corte_13m].ffill().resample("ME").last().dropna(how="all")
        d_m.index = [f"{MESES_NOMBRES[x.month - 1]}-{str(x.year)[2:]}" for x in d_m.index]
        tabla_tasas_mensual = d_m.iloc[::-1].reset_index().rename(columns={"index": "Mes"})
    else:
        tabla_tasas_mensual = pd.DataFrame()

    # 4. Tabla Principales Bolsas, Renta Fija Internacional y Volatilidad
    orden_bm = [
        ("Acciones Globales", "MSCI ACWI (Mundo Total)"),
        ("Acciones Globales", "Mercados Emergentes (EEM)"),
        ("EE. UU.", "S&P 500 (EE.UU.)"),
        ("EE. UU.", "Nasdaq (EE.UU.)"),
        ("EE. UU.", "Dow Jones (EE.UU.)"),
        ("Europa / Asia", "DAX (Alemania)"),
        ("Europa / Asia", "FTSE 100 (Reino Unido)"),
        ("Europa / Asia", "Nikkei 225 (Japón)"),
        ("Chile / LatAm", "S&P IPSA (Chile)"),
        ("Chile / LatAm", "Chile ETF (ECH, US$)"),
        ("Chile / LatAm", "Bovespa (Brasil)"),
        ("Renta Fija Global", "RF Global Grado Inv. (AGG)"),
        ("Renta Fija Global", "Deuda Emergente USD (EMB)"),
        ("Renta Fija Global", "Bonos High Yield Global (HYG)"),
        ("Volatilidad", "VIX (Vol. Acciones)"),
        ("Volatilidad", "MOVE (Vol. Bonos EE.UU.)"),
    ]
    filas_bm = []
    for cat, clave in orden_bm:
        m = calcular_metricas_serie(sm.get(clave), unidad="pct")
        if m:
            filas_bm.append(
                {
                    "Categoría": cat,
                    "Índice / Activo": clave,
                    "Último": m["ultimo"],
                    "Δ Día": m["d_dia"],
                    "Δ MTD": m["d_mtd"],
                    "Δ YTD": m["d_ytd"],
                    "Fecha": m["fecha"].strftime("%d-%m"),
                }
            )

    # Control de frescura: series cuya última fecha quedó >3 días atrás respecto de la más reciente
    claves_ctrl = [c for c in orden_fx] + [c for _, c in orden_bm] + [c for _, c, _, _ in definicion_tasas]
    ultimas = {c: sm[c].dropna().index[-1] for c in claves_ctrl if c in sm and not sm[c].dropna().empty}
    obsoletas = []
    if ultimas:
        ref = max(ultimas.values())
        obsoletas = [f"{c} (último dato {f:%d-%m})" for c, f in ultimas.items() if (ref - f).days > 3 and c != "Chile TPM"]

    return {
        "obsoletas": obsoletas,
        "kpis": kpis,
        "tabla_fx": pd.DataFrame(filas_fx),
        "tabla_tasas": pd.DataFrame(filas_tasas),
        "tabla_tasas_mensual": tabla_tasas_mensual,
        "tabla_benchmarks": pd.DataFrame(filas_bm),
    }


# ---------------------------------------------------------------- Determinantes por Tramo para Multifondos
def _tabla_determinantes_tramo(
    lista_spec: list[tuple[str, str, bool, str]],
    f0: pd.Timestamp,
    f1: pd.Timestamp,
    bundle: dict,
    modo_col_hoy: str | None = None,
) -> pd.DataFrame:
    """Construye tabla de determinantes entre f0 y f1 (aplicando rezago T-1 a activos externos según valoración SP).
    Si `modo_col_hoy` es 'MTD' o 'YTD', agrega además la columna con el valor de mercado a hoy (idéntica a Pestaña 1)."""
    sm = bundle["series_mercado"]
    filas = []

    for clave, etiqueta, es_ext_t1, unidad in lista_spec:
        s = sm.get(clave, pd.Series(dtype=float)).dropna().sort_index()
        if s.empty:
            continue
        a_ref = f0 - pd.Timedelta(days=1) if es_ext_t1 else f0
        b_ref = f1 - pd.Timedelta(days=1) if es_ext_t1 else f1

        v0, v1 = valor_en(s, a_ref), valor_en(s, b_ref)
        if np.isnan(v0) or np.isnan(v1):
            continue

        if unidad == "pb":
            var_vc = (v1 - v0) * 100.0
            niv_str = f"{v1:.2f}%"
            var_vc_str = f"{var_vc:+.0f} pb"
        else:
            var_vc = ((v1 / v0) - 1.0) * 100.0 if v0 != 0 else np.nan
            niv_str = f"{v1:,.2f}"
            var_vc_str = f"{var_vc:+.2f}%"

        fila = {
            "Determinante": etiqueta,
            "Ref.": "T−1 (Ext.)" if es_ext_t1 else "T (Local)",
            "Nivel Corte": niv_str,
            "_val_vc": var_vc,
            "Var. Corte VC": var_vc_str,
        }

        if modo_col_hoy in ("MTD", "YTD"):
            m_hoy = calcular_metricas_serie(s, unidad=unidad)
            v_hoy = m_hoy.get("d_mtd" if modo_col_hoy == "MTD" else "d_ytd", np.nan)
            fila["_val_hoy"] = v_hoy
            fila[f"Δ {modo_col_hoy} Mercado Hoy"] = (
                (f"{v_hoy:+.0f} pb" if unidad == "pb" else f"{v_hoy:+.2f}%") if pd.notna(v_hoy) else "—"
            )

        filas.append(fila)

    return pd.DataFrame(filas)


def _drivers_resumen(f0: pd.Timestamp, f1: pd.Timestamp, bundle: dict) -> dict:
    sm = bundle["series_mercado"]
    f0_e, f1_e = f0 - pd.Timedelta(days=1), f1 - pd.Timedelta(days=1)

    def _pct(k, a, b):
        s = sm.get(k)
        v0, v1 = valor_en(s, a), valor_en(s, b)
        return ((v1 / v0) - 1.0) * 100.0 if (v0 and not np.isnan(v0) and not np.isnan(v1)) else np.nan

    def _pb(k, a, b):
        s = sm.get(k)
        v0, v1 = valor_en(s, a), valor_en(s, b)
        return (v1 - v0) * 100.0 if (not np.isnan(v0) and not np.isnan(v1)) else np.nan

    return {
        "acwi_pct": _pct("MSCI ACWI (Mundo Total)", f0_e, f1_e),
        "dolar_pct": _pct("Dólar Observado (BCCh)", f0, f1),
        "ipsa_pct": _pct("S&P IPSA (Chile)", f0, f1),
        "btu10_pb": _pb("Chile BTU 10Y (UF)", f0, f1),
        "btp10_pb": _pb("Chile BTP 10Y (Pesos)", f0, f1),
        "ust10_pb": _pb("US 10Y", f0_e, f1_e),
    }


def _explicacion_simple(etiqueta: str, r_uf: dict[str, float], drv: dict) -> str:
    ra, re_ = r_uf.get("A", 0.0), r_uf.get("E", 0.0)
    acwi, fx, btu, ust = drv["acwi_pct"], drv["dolar_pct"], drv["btu10_pb"], drv["ust10_pb"]

    dir_ab = "avanzaron" if ra >= 0 else "retrocedieron"
    dir_de = "obtuvieron resultados positivos" if re_ >= 0 else "registraron bajas"
    efecto_tasas = (
        "caída en las tasas de interés (valorización de bonos)"
        if (not np.isnan(btu) and btu <= 0)
        else "alza en las tasas de interés (menor precio de bonos)"
    )

    acwi_s = f"{acwi:+.2f}%" if not np.isnan(acwi) else "s/i"
    fx_s = f"{fx:+.2f}%" if not np.isnan(fx) else "s/i"
    btu_s = f"{btu:+.0f} pb" if not np.isnan(btu) else "s/i"
    ust_s = f"{ust:+.0f} pb" if not np.isnan(ust) else "s/i"

    return (
        f"**Lectura rápida ({etiqueta}):** Los fondos con mayor exposición accionaria (**A: {ra:+.2f}% UF** / **B: {r_uf.get('B', 0.0):+.2f}% UF**) "
        f"{dir_ab} guiados por las bolsas internacionales (`MSCI ACWI` {acwi_s}) y el tipo de cambio (`Dólar Observado` {fx_s}). "
        f"Los fondos más conservadores (**D: {r_uf.get('D', 0.0):+.2f}% UF** / **E: {re_:+.2f}% UF**) {dir_de}, "
        f"explicados por la {efecto_tasas} (`BTU 10Y` {btu_s}; `Tesoro EE.UU. 10Y` {ust_s})."
    )


def resumen_dia(fecha_sel: pd.Timestamp, bundle: dict) -> dict | None:
    dias = bundle["dias_habiles"]
    pos = dias.get_indexer([pd.Timestamp(fecha_sel)])[0]
    if pos <= 0:
        return None
    f0, f1 = dias[pos - 1], dias[pos]
    r_nom = bundle["ret_nom_diario"].loc[f1].to_dict()
    r_uf = bundle["ret_uf_diario"].loc[f1].to_dict()
    drv = _drivers_resumen(f0, f1, bundle)
    texto = _explicacion_simple(f"Jornada {f1:%d-%m-%Y}", r_uf, drv)

    det_bolsas = _tabla_determinantes_tramo(DETERMINANTES_BOLSAS_FX, f0, f1, bundle, modo_col_hoy=None)
    det_rf = _tabla_determinantes_tramo(DETERMINANTES_RENTA_FIJA, f0, f1, bundle, modo_col_hoy=None)
    return {
        "f0": f0,
        "f1": f1,
        "r_nom": r_nom,
        "r_uf": r_uf,
        "drivers": drv,
        "texto": texto,
        "det_bolsas": det_bolsas,
        "det_rf": det_rf,
    }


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
    es_mtd = d_mes[-1] < (fin_cal - pd.Timedelta(days=2))
    return f0, d_mes[-1], es_mtd


def _retornos_tramo(f0: pd.Timestamp, f1: pd.Timestamp, bundle: dict) -> tuple[dict[str, float], dict[str, float]]:
    uf_s = bundle["series_mercado"]["UF ($)"]
    uf0, uf1 = valor_en(uf_s, f0), valor_en(uf_s, f1)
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
    drv = _drivers_resumen(f0, f1, bundle)

    per_actual_hoy = pd.Timestamp(dt.date.today()).strftime("%Y%m")
    mostrar_hoy_mtd = "MTD" if (periodo == per_actual_hoy or es_mtd) else None

    etq = f"MTD {nombre_mes(periodo)} (al {f1:%d-%m-%Y})" if mostrar_hoy_mtd else f"Mes {nombre_mes(periodo)}"
    texto = _explicacion_simple(etq, r_uf, drv)

    det_bolsas = _tabla_determinantes_tramo(DETERMINANTES_BOLSAS_FX, f0, f1, bundle, modo_col_hoy=mostrar_hoy_mtd)
    det_rf = _tabla_determinantes_tramo(DETERMINANTES_RENTA_FIJA, f0, f1, bundle, modo_col_hoy=mostrar_hoy_mtd)

    # Historial mensual del año (meses del año + MTD actual)
    per_ult = dias[-1].strftime("%Y%m")
    hist_rows = []
    for p in [mes_mas(per_ult, -k) for k in range(11, -1, -1)]:
        fa, fb, mtd_p = _fechas_mes(p, dias)
        if fa is not None and fb is not None:
            _, ruf_p = _retornos_tramo(fa, fb, bundle)
            fila = {"Mes": f"{nombre_mes(p)} (MTD)" if mtd_p else nombre_mes(p)}
            for f in FONDOS:
                fila[f"Fondo {f}"] = round(ruf_p.get(f, np.nan), 2)
            hist_rows.append(fila)

    return {
        "periodo": periodo,
        "f0": f0,
        "f1": f1,
        "es_mtd": bool(mostrar_hoy_mtd),
        "r_nom": r_nom,
        "r_uf": r_uf,
        "drivers": drv,
        "texto": texto,
        "det_bolsas": det_bolsas,
        "det_rf": det_rf,
        "tabla_12m": pd.DataFrame(hist_rows),
    }


def resumen_anual(modo: str, bundle: dict) -> dict | None:
    """Modo 'YTD' (Año a la fecha) o un año cerrado como '2025'."""
    dias = bundle["dias_habiles"]
    if len(dias) < 10:
        return None
    f_ult = dias[-1]
    per_ult = f_ult.strftime("%Y%m")

    if modo == "YTD":
        periodos = lista_meses(f"{f_ult.year}01", per_ult)
        etq = f"YTD {f_ult.year} (al {f_ult:%d-%m-%Y})"
        col_hoy = "YTD"
    else:
        anio_sel = int(modo)
        periodos = lista_meses(f"{anio_sel}01", f"{anio_sel}12")
        etq = f"Año {anio_sel}"
        col_hoy = None

    tramos = [(_fechas_mes(p, dias), p) for p in periodos]
    tramos = [(t, p) for t, p in tramos if t[0] is not None and t[1] is not None]
    if not tramos:
        return None

    f_inicio = tramos[0][0][0]
    f_fin = tramos[-1][0][1]
    r_nom, r_uf = _retornos_tramo(f_inicio, f_fin, bundle)
    drv = _drivers_resumen(f_inicio, f_fin, bundle)
    texto = _explicacion_simple(etq, r_uf, drv)

    det_bolsas = _tabla_determinantes_tramo(DETERMINANTES_BOLSAS_FX, f_inicio, f_fin, bundle, modo_col_hoy=col_hoy)
    det_rf = _tabla_determinantes_tramo(DETERMINANTES_RENTA_FIJA, f_inicio, f_fin, bundle, modo_col_hoy=col_hoy)

    sub_dias = dias[(dias >= f_inicio) & (dias <= f_fin)]
    ret_uf_sub = bundle["ret_uf_diario"].reindex(sub_dias[1:]).fillna(0.0)
    idx_uf = pd.DataFrame(100.0, index=sub_dias, columns=FONDOS)
    if len(sub_dias) > 1:
        idx_uf.iloc[1:] = (1.0 + ret_uf_sub / 100.0).cumprod().to_numpy() * 100.0

    filas_m = []
    for (fa, fb, mtd_p), p in tramos:
        _, ruf_p = _retornos_tramo(fa, fb, bundle)
        fila = {"Mes": f"{nombre_mes(p)} (MTD)" if mtd_p else nombre_mes(p)}
        for f in FONDOS:
            fila[f"Fondo {f}"] = round(ruf_p.get(f, np.nan), 2)
        filas_m.append(fila)

    return {
        "etiqueta": etq,
        "f_inicio": f_inicio,
        "f_fin": f_fin,
        "es_ytd": modo == "YTD",
        "r_nom": r_nom,
        "r_uf": r_uf,
        "drivers": drv,
        "texto": texto,
        "det_bolsas": det_bolsas,
        "det_rf": det_rf,
        "indice_uf_100": idx_uf,
        "tabla_meses": pd.DataFrame(filas_m),
    }

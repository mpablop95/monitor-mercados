"""Motor de datos públicos para Mercados y Multifondos A–E.

Series de SP, BCCh y Yahoo Finance; TradingView es opcional. Cada observación
conserva su fecha y procedencia. No se presupone información en tiempo real.
Las métricas usan un corte común y cierres previos disponibles, sin sustituir
faltantes por cero. Las lecturas de mercado describen mecanismos posibles,
no una atribución causal de la rentabilidad de las AFP.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import io
import logging
from pathlib import Path
import re
import time
from zoneinfo import ZoneInfo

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
LOG = logging.getLogger(__name__)

# Ventanas operativas configurables; cuentan lunes a viernes, sin un calendario
# exhaustivo de feriados de cada mercado. La UF tiene publicación diaria.
TOLERANCIAS_FRESCURA = {"diaria": 3, "diaria_calendario": 2, "semanal": 7, "mensual": 25, "por_evento": 25}
METODOLOGIA_AGREGADO = (
    "Estimación propia a partir de valores cuota y patrimonios publicados por la SP. "
    "Cada retorno diario pondera los retornos de las AFP disponibles por su patrimonio "
    "del cierre anterior; se exige cobertura completa dentro de las AFP presentes en la descarga. "
    "Los períodos acumulan geométricamente esos mismos retornos diarios. "
    "La rentabilidad real descuenta la variación de la UF de ambos cierres. "
    "No es una rentabilidad agregada oficial y puede diferir de ella por cobertura, "
    "ponderación y revisiones de los datos. No se suponen retornos cero si falta información."
)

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


def _corte(fecha=None) -> pd.Timestamp:
    """Fecha de análisis en Chile; independiente del huso horario del servidor."""
    valor = fecha if fecha is not None else dt.datetime.now(ZoneInfo("America/Santiago")).date()
    fecha_ts = pd.Timestamp(valor)
    if fecha_ts.tzinfo is not None:
        fecha_ts = fecha_ts.tz_convert("America/Santiago").tz_localize(None)
    return fecha_ts.normalize()


def _serie_limpia(serie: pd.Series | None, fecha_corte=None) -> pd.Series:
    if serie is None or serie.empty:
        return pd.Series(dtype=float)
    s = pd.to_numeric(serie.copy(), errors="coerce").replace([np.inf, -np.inf], np.nan)
    s.index = pd.DatetimeIndex(pd.to_datetime(s.index)).tz_localize(None).normalize()
    s = s[~s.index.duplicated(keep="last")].sort_index().dropna()
    return s.loc[s.index <= _corte(fecha_corte)] if fecha_corte is not None else s


def _observacion_en(serie: pd.Series | None, fecha) -> tuple[pd.Timestamp | None, float]:
    s = _serie_limpia(serie, fecha)
    return (s.index[-1], float(s.iloc[-1])) if not s.empty else (None, np.nan)


def valor_en(serie: pd.Series | None, fecha) -> float:
    """Último dato conocido a la fecha; nunca utiliza observaciones futuras."""
    return _observacion_en(serie, fecha)[1]


def _valor_exacto(serie: pd.Series | None, fecha) -> float:
    s = _serie_limpia(serie)
    return float(s.get(_corte(fecha), np.nan))


def _edad_laborable(ultima, corte) -> int | None:
    if ultima is None or pd.isna(ultima):
        return None
    inicio, fin = _corte(ultima).date(), _corte(corte).date()
    return int(np.busday_count(inicio + dt.timedelta(days=1), fin + dt.timedelta(days=1))) if fin >= inicio else 0


def _cierre_suficientemente_proximo(fecha, fin_periodo) -> bool:
    """Tolera cierres/feriados próximos; no usa un precio remoto como cierre mensual."""
    edad = _edad_laborable(fecha, fin_periodo)
    return edad is not None and edad <= TOLERANCIAS_FRESCURA["diaria"]


def _estado_periodo(periodo: str, fecha_fin, fecha_corte, anual=False) -> str:
    corte = _corte(fecha_corte)
    actual = corte.strftime("%Y" if anual else "%Y%m")
    if periodo == actual:
        return "YTD" if anual else "MTD"
    fin = pd.Timestamp(int(periodo), 12, 31) if anual else pd.Timestamp(int(periodo[:4]), int(periodo[4:]), 1) + pd.offsets.MonthEnd(0)
    return "Cerrado" if _cierre_suficientemente_proximo(fecha_fin, fin) else "Parcial"


def _metadata_serie(clave: str, serie: pd.Series, corte=None, metadata: dict | None = None) -> dict:
    meta = dict(metadata or {})
    s = _serie_limpia(serie, _corte(corte))
    ultima = s.index[-1] if not s.empty else None
    frecuencia = meta.get("frequency", "diaria_calendario" if clave == "UF ($)" else "diaria")
    tolerancia = int(meta.get("tolerance_days", TOLERANCIAS_FRESCURA.get(frecuencia, 3)))
    edad = _edad_laborable(ultima, _corte(corte))
    edad_cal = (_corte(corte) - ultima).days if ultima is not None else None
    edad_aplicable = edad_cal if frecuencia == "diaria_calendario" else edad
    estado = "Sin datos" if ultima is None else ("Atrasado" if edad_aplicable > tolerancia else "Disponible")
    meta.update({
        "label": meta.get("label", clave), "source": meta.get("source", "Fuente no identificada"),
        "source_url": meta.get("source_url", ""), "kind": meta.get("kind", "serie"),
        "frequency": frecuencia, "tolerance_days": tolerancia,
        "first_observation": s.index[0].date().isoformat() if not s.empty else None,
        "last_observation": ultima.date().isoformat() if ultima is not None else None,
        "status": estado, "age_business_days": edad, "age_calendar_days": edad_cal,
        "cutoff_date": _corte(corte).date().isoformat(),
    })
    return meta


def cortar_bundle(bundle: dict, fecha_corte) -> dict:
    """Copia pura al corte: conserva la fecha real de consulta y elimina datos futuros."""
    corte = _corte(fecha_corte)
    out = dict(bundle)
    for grupo in ("piv_vc", "piv_pat", "bcch", "series_mercado"):
        out[grupo] = {
            k: v.loc[pd.DatetimeIndex(v.index).tz_localize(None).normalize() <= corte].copy()
            for k, v in bundle.get(grupo, {}).items()
        }
    for clave in ("ret_nom_diario", "ret_uf_diario", "cobertura_afps"):
        if clave in bundle:
            df = bundle[clave]
            out[clave] = df.loc[pd.DatetimeIndex(df.index).tz_localize(None).normalize() <= corte].copy()
    dias = pd.DatetimeIndex(bundle.get("dias_habiles", []))
    out["dias_habiles"] = dias[dias <= corte]
    out["fecha_corte"] = corte
    prev_meta = bundle.get("series_metadata", {})
    out["series_metadata"] = {
        k: _metadata_serie(k, s, corte, prev_meta.get(k)) for k, s in out["series_mercado"].items()
    }
    for fondo in FONDOS:
        vc = out["piv_vc"].get(fondo, pd.DataFrame(index=pd.DatetimeIndex([])))
        clave = f"Multifondo {fondo} (SP)"
        observado = vc.notna().any(axis=1)
        serie = pd.Series(1.0, index=vc.index[observado])
        out["series_metadata"][clave] = _metadata_serie(clave, serie, corte, prev_meta.get(clave, {
            "source": "Superintendencia de Pensiones", "source_url": "https://www.spensiones.cl/",
            "kind": "valor cuota", "tolerance_days": 4,
        }))
    return out


def construir_calidad_datos(bundle: dict, fecha_corte=None) -> pd.DataFrame:
    corte = _corte(fecha_corte if fecha_corte is not None else bundle.get("fecha_corte"))
    datos = cortar_bundle(bundle, corte)
    filas = []
    for clave, meta in datos.get("series_metadata", {}).items():
        filas.append({
            "Serie": meta.get("label", clave), "Fuente": meta.get("source", ""),
            "Tipo": meta.get("kind", ""), "Fecha del dato": meta.get("last_observation"),
            "Estado": meta.get("status"), "Antigüedad (días hábiles)": meta.get("age_business_days"),
            "Frecuencia": meta.get("frequency"), "Tolerancia (días)": meta.get("tolerance_days"),
            "Consulta (UTC)": bundle.get("fetched_at"), "Enlace": meta.get("source_url", ""),
        })
    return pd.DataFrame(filas)


def _numero_sp(x) -> float:
    s = str(x).strip()
    if not s or s.lower() == "nan":
        return np.nan
    return float(s.replace(".", "").replace(",", "."))


def _con_errores(datos, errores):
    datos.attrs["source_errors"] = list(errores)
    return datos


def _descargar_vc_fondo(fondo: str, anios: list[int], refrescar: bool = False) -> pd.DataFrame:
    out_dir = CACHE_DIR / "sp" / "valores_cuota"
    out_dir.mkdir(parents=True, exist_ok=True)
    hoy = _corte().date()
    partes, errores = [], []

    for a in sorted(set(int(x) for x in anios)):
        destino = out_dir / f"vc_{fondo}_{a}.csv"
        pasado = a < (hoy - dt.timedelta(days=10)).year
        if refrescar or not destino.exists() or (not pasado and not _es_reciente(destino, minutos=5)):
            try:
                r = requests.get(
                    URL_VALORES_CUOTA.format(a=a, f=fondo, hoy=hoy.strftime("%Y%m%d")),
                    headers=ENCABEZADO,
                    timeout=45,
                )
                r.raise_for_status()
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
                else:
                    raise ValueError(f"SP sin filas de valores cuota para {a}")
            except Exception as exc:
                errores.append(f"{a}: {exc}")
                LOG.warning("SP %s: %s", fondo, exc)
        if destino.exists():
            partes.append(pd.read_csv(destino, parse_dates=["fecha"]))

    if not partes:
        return _con_errores(pd.DataFrame(columns=["fecha", "afp", "valor_cuota", "patrimonio"]), errores)
    return _con_errores(pd.concat(partes, ignore_index=True).drop_duplicates(["fecha", "afp"], keep="last"), errores)


def _tabla_bcch(nombre_tabla: str, anios: list[int], refrescar: bool = False) -> pd.DataFrame:
    out_dir = CACHE_DIR / "bcch"
    out_dir.mkdir(parents=True, exist_ok=True)
    hoy = _corte().date()
    partes, errores = [], []

    for anio in sorted(set(int(x) for x in anios)):
        destino = out_dir / f"{nombre_tabla}_{anio}.csv"
        if refrescar or not destino.exists() or (anio == hoy.year and not _es_de_hoy(destino)):
            try:
                url = (
                    f"{BCCH_BASE}{TABLAS_BCCH[nombre_tabla]}"
                    f"?cbFechaDiaria={anio}&cbFrecuencia=DAILY&cbCalculo=NONE&cbFechaBase="
                )
                r = requests.get(url, headers=ENCABEZADO, timeout=60)
                r.raise_for_status()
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
                else:
                    raise ValueError(f"BCCh sin observaciones para {anio}")
            except Exception as exc:
                errores.append(f"{anio}: {exc}")
                LOG.warning("BCCh %s: %s", nombre_tabla, exc)
        if destino.exists():
            partes.append(pd.read_csv(destino))

    if not partes:
        return _con_errores(pd.DataFrame(columns=["fecha", "serie", "valor"]), errores)
    df = pd.concat(partes, ignore_index=True)
    df["fecha"] = pd.to_datetime(df["fecha"])
    return _con_errores(df, errores)


def _serie_yf(clave: str, simbolo: str, desde_anio: int, refrescar: bool = False) -> pd.Series:
    out_dir = CACHE_DIR / "mercado"
    out_dir.mkdir(parents=True, exist_ok=True)
    destino = out_dir / (re.sub(r"[^A-Za-z0-9]", "_", simbolo) + ".csv")
    errores = []

    if refrescar or not _es_reciente(destino, minutos=5):
        try:
            df_y = yf.Ticker(simbolo).history(start=f"{desde_anio - 1}-12-15", interval="1d", auto_adjust=True)
            if df_y is not None and not df_y.empty and "Close" in df_y.columns:
                fechas = pd.to_datetime(df_y.index).tz_localize(None).normalize()
                pd.DataFrame({"fecha": fechas, "valor": df_y["Close"].to_numpy()}).dropna().drop_duplicates(
                    "fecha", keep="last"
                ).to_csv(destino, index=False)
            else:
                raise ValueError("La fuente no devolvió cierres")
        except Exception as exc:
            errores.append(str(exc))
            LOG.warning("Yahoo Finance %s: %s", clave, exc)

    if not destino.exists():
        return _con_errores(pd.Series(dtype=float, name=clave), errores)
    s = pd.read_csv(destino, parse_dates=["fecha"]).set_index("fecha")["valor"].dropna()
    s = s[~s.index.duplicated(keep="last")].sort_index()
    if clave.startswith("UST") and len(s) and s.max() > 20:
        s = s / 10.0
    return _con_errores(s.rename(clave), errores)


def _serie_tv_diaria(clave: str, simbolo: str, exchange: str, n_bars: int = 600, refrescar: bool = False) -> pd.Series:
    out_dir = CACHE_DIR / "mercado"
    out_dir.mkdir(parents=True, exist_ok=True)
    destino = out_dir / f"TV_{exchange}_{simbolo}.csv"
    errores = []

    if TV_AVAILABLE and (refrescar or not _es_reciente(destino, minutos=5)):
        try:
            tv = TvDatafeed()
            df = tv.get_hist(symbol=simbolo, exchange=exchange, interval=Interval.in_daily, n_bars=n_bars)
            if df is not None and not df.empty:
                fechas = pd.to_datetime(df.index).normalize()
                pd.DataFrame({"fecha": fechas, "valor": df["close"].to_numpy()}).dropna().drop_duplicates(
                    "fecha", keep="last"
                ).to_csv(destino, index=False)
            else:
                raise ValueError("La fuente no devolvió cierres")
        except Exception as exc:
            errores.append(str(exc))
            LOG.warning("TradingView %s: %s", clave, exc)

    if destino.exists():
        s = pd.read_csv(destino, parse_dates=["fecha"]).set_index("fecha")["valor"].dropna().sort_index()
        return _con_errores(s[~s.index.duplicated(keep="last")].rename(clave), errores)
    return _con_errores(pd.Series(dtype=float, name=clave), errores)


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


def calcular_metricas_serie(s: pd.Series | None, unidad: str = "pct", fecha_corte=None) -> dict:
    """Métricas a un corte explícito y con fechas de los cierres efectivamente usados.

    MTD requiere un cierre del mes anterior; YTD, un cierre de diciembre anterior.
    Si faltan esos cierres o no hay una observación en el período pedido, se devuelve
    NaN. La variación diaria refiere a las dos últimas observaciones disponibles.
    """
    corte = _corte(fecha_corte)
    s = _serie_limpia(s, corte)
    if s.empty:
        return {}
    f_ult, v_ult = s.index[-1], float(s.iloc[-1])
    f_ant = s.index[-2] if len(s) >= 2 else None
    v_ant = float(s.iloc[-2]) if f_ant is not None else np.nan
    ini_mes, ini_anio = corte.replace(day=1), corte.replace(month=1, day=1)
    mes_anterior = ini_mes - pd.offsets.MonthBegin(1)
    diciembre = pd.Timestamp(corte.year - 1, 12, 1)
    s_pre_mes = s[(s.index >= mes_anterior) & (s.index < ini_mes)]
    s_pre_anio = s[(s.index >= diciembre) & (s.index < ini_anio)]
    f_mtd = s_pre_mes.index[-1] if not s_pre_mes.empty else None
    f_ytd = s_pre_anio.index[-1] if not s_pre_anio.empty else None
    if not _cierre_suficientemente_proximo(f_mtd, ini_mes - pd.Timedelta(days=1)):
        f_mtd = None
    if not _cierre_suficientemente_proximo(f_ytd, ini_anio - pd.Timedelta(days=1)):
        f_ytd = None
    v_mtd = float(s_pre_mes.iloc[-1]) if f_mtd is not None else np.nan
    v_ytd = float(s_pre_anio.iloc[-1]) if f_ytd is not None else np.nan

    def _var(a: float, b: float) -> float:
        if not np.isfinite(a) or not np.isfinite(b):
            return np.nan
        if unidad == "pb":
            return (a - b) * 100.0
        if unidad == "pb_directo":
            return a - b
        return ((a / b) - 1.0) * 100.0 if b != 0 else np.nan

    cobertura_mtd = f_mtd is not None and f_ult >= ini_mes
    cobertura_ytd = f_ytd is not None and f_ult >= ini_anio
    return {
        "ultimo": v_ult, "fecha": f_ult, "fecha_fin": f_ult, "fecha_corte": corte,
        "fecha_inicio_dia": f_ant, "fecha_inicio_mes": f_mtd, "fecha_inicio_anio": f_ytd,
        "cierre_dia_ant": v_ant, "cierre_mes_ant": v_mtd, "cierre_anio_ant": v_ytd,
        "d_dia": _var(v_ult, v_ant),
        "d_mtd": _var(v_ult, v_mtd) if cobertura_mtd else np.nan,
        "d_ytd": _var(v_ult, v_ytd) if cobertura_ytd else np.nan,
        "cobertura_mtd": cobertura_mtd, "cobertura_ytd": cobertura_ytd,
    }


def cargar_datos_multifondos(refrescar: bool = False) -> dict:
    """Carga fuentes independientes; una caída no impide usar las restantes.

    fetched_at registra la consulta. La fecha de cada dato siempre procede del
    índice publicado por su fuente, incluso cuando se recupera desde caché.
    """
    hoy = _corte().date()
    anios = [hoy.year - 1, hoy.year]
    vc_raw, bcch_raw, yf_raw, tv_raw = {}, {}, {}, {}
    errores = []

    def recoger(futuros, destino, fuente, es_tabla=False):
        for clave, futuro in futuros.items():
            try:
                valor = futuro.result()
                if not isinstance(valor, (pd.DataFrame, pd.Series)):
                    raise ValueError("La fuente devolvió un formato inesperado")
                destino[clave] = valor
                for detalle in valor.attrs.get("source_errors", []):
                    errores.append({"source": fuente, "series": clave, "error": str(detalle)[:240]})
                if valor.empty:
                    errores.append({"source": fuente, "series": clave, "error": "Sin observaciones disponibles"})
            except Exception as exc:
                LOG.warning("Fuente %s / %s: %s", fuente, clave, exc)
                errores.append({"source": fuente, "series": clave, "error": str(exc)[:240]})
                destino[clave] = pd.DataFrame() if es_tabla else pd.Series(dtype=float)

    with ThreadPoolExecutor(max_workers=10) as pool:
        f_vc = {f: pool.submit(_descargar_vc_fondo, f, anios, refrescar) for f in FONDOS}
        f_bc = {tb: pool.submit(_tabla_bcch, tb, anios, refrescar) for tb in TABLAS_BCCH}
        f_yf = {k: pool.submit(_serie_yf, k, sym, min(anios), refrescar) for k, sym in YAHOO_SERIES.items()}
        with ThreadPoolExecutor(max_workers=3) as tv_pool:
            f_tv = {k: tv_pool.submit(_serie_tv_diaria, k, sym, ex, 600, refrescar)
                    for k, (sym, ex) in TV_SERIES.items()} if TV_AVAILABLE else {}
            recoger(f_tv, tv_raw, "TradingView")
        recoger(f_vc, vc_raw, "Superintendencia de Pensiones", True)
        recoger(f_bc, bcch_raw, "Banco Central de Chile", True)
        recoger(f_yf, yf_raw, "Yahoo Finance")

    bcch = {}
    for nombre, (tb, patron) in SERIES_BCCH.items():
        df_tb = bcch_raw.get(tb, pd.DataFrame())
        if not df_tb.empty and {"serie", "fecha", "valor"}.issubset(df_tb.columns):
            sub = df_tb[df_tb["serie"].astype(str).str.contains(patron, case=False, regex=False)]
            bcch[nombre] = _serie_limpia(sub.set_index("fecha")["valor"], hoy)
        else:
            bcch[nombre] = pd.Series(dtype=float)

    series_mercado, metadatos = {}, {}

    def registrar(clave, serie, fuente, url, tipo="serie", **extra):
        series_mercado[clave] = _serie_limpia(serie, hoy)
        metadatos[clave] = {"label": clave, "source": fuente, "source_url": url, "kind": tipo, **extra}

    def registrar_fuente_reciente(clave, candidata_tv, candidata_yf, simbolo):
        stv, syf = _serie_limpia(candidata_tv, hoy), _serie_limpia(candidata_yf, hoy)
        usar_tv = not stv.empty and (syf.empty or stv.index[-1] >= syf.index[-1])
        if usar_tv:
            registrar(clave, stv, "TradingView", "https://www.tradingview.com/")
        else:
            registrar(clave, syf, "Yahoo Finance", f"https://finance.yahoo.com/quote/{simbolo}/")

    for k, simbolo in YAHOO_SERIES.items():
        if not k.endswith("_YF"):
            registrar(k, yf_raw.get(k), "Yahoo Finance", f"https://finance.yahoo.com/quote/{simbolo}/",
                      "ETF / precio ajustado" if simbolo in {"ACWI", "EEM", "ECH", "AGG", "EMB", "HYG"} else "mercado")
    for k in ("Chile TPM", "Dólar Observado (BCCh)", "UF ($)", "Chile BTU 2Y (UF)", "Chile BTU 5Y (UF)", "Chile BTU 10Y (UF)"):
        tabla = SERIES_BCCH[k][0]
        registrar(k, bcch.get(k), "Banco Central de Chile", BCCH_BASE + TABLAS_BCCH[tabla], "serie oficial",
                  frequency="diaria_calendario" if k == "UF ($)" else "diaria")

    registrar_fuente_reciente("USD/CLP Spot", tv_raw.get("USD/CLP Spot"), yf_raw.get("CLP_YF"), "CLP=X")
    ipsa_tv = _serie_limpia(tv_raw.get("S&P IPSA (Chile)"), hoy)
    ech_s, fx_s = series_mercado["Chile ETF (ECH, US$)"], series_mercado["Dólar Observado (BCCh)"]
    # Solo emparejar fechas observadas en ambas fuentes. No se rellena hacia atrás
    # ni se prolonga el nivel del índice oficial mediante otro instrumento.
    proxy_ipsa = (ech_s * fx_s.reindex(ech_s.index)).dropna() if not ech_s.empty and not fx_s.empty else pd.Series(dtype=float)
    usar_oficial = not ipsa_tv.empty and (proxy_ipsa.empty or _edad_laborable(ipsa_tv.index[-1], proxy_ipsa.index[-1]) <= 3)
    if usar_oficial:
        registrar("S&P IPSA (Chile)", ipsa_tv, "TradingView · BCS:SP_IPSA", "https://www.tradingview.com/symbols/BCS-SP_IPSA/",
                  "índice", label="S&P IPSA (Chile)", is_proxy=False)
    else:
        registrar("S&P IPSA (Chile)", proxy_ipsa, "Yahoo Finance (ECH ajustado) + BCCh (USD/CLP)",
                  "https://finance.yahoo.com/quote/ECH/", "proxy", is_proxy=True,
                  label="Chile: ECH en CLP (proxy, no nivel IPSA)",
                  notes="Precio ajustado del ETF ECH convertido a pesos. Su composición y retorno difieren del IPSA; no es su nivel oficial.")

    for plazo in ("2Y", "5Y", "10Y", "30Y"):
        yf_key = f"UST{plazo}_YF"
        registrar_fuente_reciente(f"US {plazo}", tv_raw.get(f"US {plazo}"), yf_raw.get(yf_key), YAHOO_SERIES[yf_key])
    for plazo in ("2Y", "5Y", "10Y"):
        stv = _serie_limpia(tv_raw.get(f"CL{plazo}"), hoy)
        sbc = bcch.get(f"BTP {plazo}_BCCH", pd.Series(dtype=float))
        nombre = f"Chile BTP {plazo} (Pesos)"
        if not sbc.empty:
            registrar(nombre, sbc, "Banco Central de Chile", BCCH_BASE + TABLAS_BCCH["tasas_clp"], "serie oficial")
        else:
            registrar(nombre, stv, "TradingView", f"https://www.tradingview.com/symbols/TVC-CL{plazo}/", "mercado")

    for nombre, ka, kb in (
        ("Pendiente EE.UU. (10Y − 2Y)", "US 10Y", "US 2Y"),
        ("Diferencial Chile − EE.UU. (10Y)", "Chile BTP 10Y (Pesos)", "US 10Y"),
    ):
        # Un diferencial requiere ambos datos en la misma fecha, no un nivel
        # fresco menos una observación antigua arrastrada indefinidamente.
        pares = pd.concat([series_mercado[ka].rename("a"), series_mercado[kb].rename("b")], axis=1).dropna()
        derivada = (pares["a"] - pares["b"]) * 100.0
        registrar(nombre, derivada, f"Cálculo propio: {metadatos[ka]['source']} / {metadatos[kb]['source']}",
                  metadatos[ka]["source_url"], "diferencial calculado", components=[ka, kb])

    piv_vc, piv_pat = {}, {}
    for fondo in FONDOS:
        df = vc_raw.get(fondo, pd.DataFrame())
        if df.empty or not {"fecha", "afp", "valor_cuota", "patrimonio"}.issubset(df.columns):
            continue
        df = df.copy()
        df["fecha"] = pd.to_datetime(df["fecha"]).dt.normalize()
        df = df.loc[df["fecha"] <= pd.Timestamp(hoy)]
        # Los faltantes se conservan: no se inventan valores cuota ni patrimonio.
        piv_vc[fondo] = df.pivot_table(index="fecha", columns="afp", values="valor_cuota", aggfunc="last").sort_index()
        piv_pat[fondo] = df.pivot_table(index="fecha", columns="afp", values="patrimonio", aggfunc="last").sort_index()

    fechas = sorted(set().union(*(set(df.index) for df in piv_vc.values()))) if piv_vc else []
    dias_idx = pd.DatetimeIndex([f for f in fechas if f.weekday() < 5])
    ret_nom = pd.DataFrame(index=dias_idx[1:], columns=FONDOS, dtype=float)
    ret_uf = pd.DataFrame(index=dias_idx[1:], columns=FONDOS, dtype=float)
    cobertura = pd.DataFrame(index=dias_idx[1:], columns=FONDOS, dtype=float)
    uf = series_mercado["UF ($)"].reindex(dias_idx)
    uf_cambio = uf.div(uf.shift(1)).where((uf > 0) & (uf.shift(1) > 0))
    for fondo, vc in piv_vc.items():
        valores = vc.reindex(dias_idx)
        pesos = piv_pat[fondo].reindex(index=dias_idx, columns=vc.columns).shift(1)
        rendimientos = valores.pct_change(fill_method=None)
        elegibles = (valores > 0) & (valores.shift(1) > 0) & pesos.notna() & (pesos >= 0)
        completo = elegibles.all(axis=1) & pesos.sum(axis=1).gt(0)
        nominal = (rendimientos * pesos).sum(axis=1, min_count=len(vc.columns)).div(pesos.sum(axis=1)).where(completo)
        ret_nom[fondo] = nominal.iloc[1:] * 100.0
        ret_uf[fondo] = ((1.0 + nominal).div(uf_cambio) - 1.0).iloc[1:] * 100.0
        cobertura[fondo] = elegibles.sum(axis=1).div(len(vc.columns)).iloc[1:] * 100.0
        metadatos[f"Multifondo {fondo} (SP)"] = {
            "label": f"Multifondo {fondo} (SP)", "source": "Superintendencia de Pensiones",
            "source_url": "https://www.spensiones.cl/apps/valoresCuotaFondo/vcfAFPxls.php",
            "kind": "valor cuota", "frequency": "diaria", "tolerance_days": 4,
            "afps_observed": list(map(str, vc.columns)), "afp_count": len(vc.columns),
            "notes": "Cobertura de AFP presentes en la descarga; no certifica que estén todas las AFP del sistema.",
        }

    bundle = {
        "piv_vc": piv_vc, "piv_pat": piv_pat, "dias_habiles": dias_idx,
        "ret_nom_diario": ret_nom, "ret_uf_diario": ret_uf, "cobertura_afps": cobertura,
        "bcch": bcch, "series_mercado": series_mercado, "series_metadata": metadatos,
        "fetched_at": dt.datetime.now(dt.timezone.utc).isoformat(), "source_errors": errores,
        "metodologia": METODOLOGIA_AGREGADO,
    }
    return cortar_bundle(bundle, hoy)


def construir_tablas_mercado(bundle: dict, fecha_corte=None) -> dict:
    """Construye todas las tarjetas y tablas de la Pestaña 1 desde `series_mercado` con Día, MTD y YTD idénticos."""
    corte = _corte(fecha_corte if fecha_corte is not None else bundle.get("fecha_corte"))
    bundle = cortar_bundle(bundle, corte)
    sm, metadata = bundle["series_mercado"], bundle["series_metadata"]

    def detalles(clave, metricas):
        meta = metadata.get(clave, {})
        return {
            "Fuente": meta.get("source", "Fuente no identificada"),
            "Estado": meta.get("status", "Sin datos"),
            "Inicio MTD": metricas["fecha_inicio_mes"].strftime("%Y-%m-%d") if metricas.get("fecha_inicio_mes") is not None else None,
            "Inicio YTD": metricas["fecha_inicio_anio"].strftime("%Y-%m-%d") if metricas.get("fecha_inicio_anio") is not None else None,
        }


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
        m = calcular_metricas_serie(sm.get(clave), unidad="pct", fecha_corte=corte)
        meta = metadata.get(clave, {})
        if clave == "S&P IPSA (Chile)":
            lbl = meta.get("label", "IPSA: fuente sin verificar")
        kpis.append({"label": lbl, "clave": clave, "fmt": fmt, "invert": inv, "m": m,
                     "source": meta.get("source"), "status": meta.get("status"), "metadata": meta})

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
        m = calcular_metricas_serie(sm.get(clave), unidad="pct", fecha_corte=corte)
        if m:
            filas_fx.append(
                {
                    "Activo / Moneda": clave,
                    "Último": m["ultimo"],
                    "Δ Día": m["d_dia"],
                    "Δ MTD": m["d_mtd"],
                    "Δ YTD": m["d_ytd"],
                    "Fecha": m["fecha"].strftime("%Y-%m-%d"),
                    **detalles(clave, m),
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
        m = calcular_metricas_serie(sm.get(clave), unidad=tipo_u, fecha_corte=corte)
        if m:
            niv_txt = f"{m['ultimo']:+.0f} pb" if tipo_u == "pb_directo" else f"{m['ultimo']:.2f}%"
            filas_tasas.append(
                {
                    "Tasa de Interés": etiqueta,
                    "Nivel Actual": niv_txt,
                    "Δ Día (pb)": round(m["d_dia"], 1),
                    "Δ MTD (pb)": round(m["d_mtd"], 1),
                    "Δ YTD (pb)": round(m["d_ytd"], 1),
                    "Fecha": m["fecha"].strftime("%Y-%m-%d"),
                    **detalles(clave, m),
                    "Guía rápida": guia,
                }
            )

    # Cierres mensuales históricos de tasas (últimos 13 meses)
    hoy_ts = corte
    corte_13m = (hoy_ts - pd.DateOffset(months=13)).replace(day=1)
    claves_m = [
        "US 2Y", "US 5Y", "US 10Y", "US 30Y",
        "Chile TPM", "Chile BTP 10Y (Pesos)", "Chile BTP 5Y (Pesos)", "Chile BTU 10Y (UF)", "Chile BTU 5Y (UF)",
    ]
    d_m = pd.DataFrame({k: sm[k] for k in claves_m if k in sm and not sm[k].empty}).sort_index()
    if not d_m.empty:
        fechas_por_mes = {str(periodo): df.index.max() for periodo, df in d_m.groupby(d_m.index.to_period("M"))}
        d_m = d_m[d_m.index >= corte_13m].resample("ME").last().dropna(how="all")
        etiquetas_m = []
        for fecha in d_m.index:
            etiqueta = f"{MESES_NOMBRES[fecha.month - 1]}-{str(fecha.year)[2:]}"
            observacion = fechas_por_mes[str(fecha.to_period("M"))]
            if fecha.to_period("M") == corte.to_period("M"):
                etiqueta += f" (al {observacion:%d-%m})"
            elif not _cierre_suficientemente_proximo(observacion, fecha):
                etiqueta += f" (parcial al {observacion:%d-%m})"
            etiquetas_m.append(etiqueta)
        d_m.index = etiquetas_m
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
        m = calcular_metricas_serie(sm.get(clave), unidad="pct", fecha_corte=corte)
        if m:
            filas_bm.append(
                {
                    "Categoría": cat,
                    "Índice / Activo": metadata.get(clave, {}).get("label", clave),
                    "Último": m["ultimo"],
                    "Δ Día": m["d_dia"],
                    "Δ MTD": m["d_mtd"],
                    "Δ YTD": m["d_ytd"],
                    "Fecha": m["fecha"].strftime("%Y-%m-%d"),
                    **detalles(clave, m),
                }
            )

    # Se compara contra el corte real, no contra otra fuente también atrasada.
    calidad = construir_calidad_datos(bundle, corte)
    obsoletas = [
        f"{meta.get('label', clave)} (último dato {meta.get('last_observation') or 'N/D'})"
        for clave, meta in metadata.items() if meta.get("status") in {"Atrasado", "Sin datos"}
    ]

    return {
        "obsoletas": obsoletas,
        "calidad": calidad,
        "fecha_corte": corte,
        "kpis": kpis,
        "tabla_fx": pd.DataFrame(filas_fx),
        "tabla_tasas": pd.DataFrame(filas_tasas),
        "tabla_tasas_mensual": tabla_tasas_mensual,
        "tabla_benchmarks": pd.DataFrame(filas_bm),
    }


# ---------------------------------------------------------------- Determinantes por Tramo para Multifondos
def _tabla_determinantes_tramo(
    lista_spec: list[tuple[str, str, bool, str]],
    f0: pd.Timestamp, f1: pd.Timestamp, bundle: dict, modo_col_hoy: str | None = None,
) -> pd.DataFrame:
    """Comparación con cierres reales; T−1 externo es una convención orientativa.

    No representa una atribución oficial de las posiciones, horarios o coberturas
    de cada AFP. Las fechas efectivas permiten comprobar los desfases.
    """
    sm, filas = bundle["series_mercado"], []
    for clave, etiqueta, es_ext_t1, unidad in lista_spec:
        s = _serie_limpia(sm.get(clave), bundle.get("fecha_corte", f1))
        if s.empty:
            continue
        a_ref = f0 - pd.Timedelta(days=1) if es_ext_t1 else f0
        b_ref = f1 - pd.Timedelta(days=1) if es_ext_t1 else f1
        f_ini, v0 = _observacion_en(s, a_ref)
        f_fin, v1 = _observacion_en(s, b_ref)
        nuevo_dato = f_ini is not None and f_fin is not None and f_fin > f_ini
        if unidad == "pb":
            variacion = (v1 - v0) * 100.0 if nuevo_dato else np.nan
            nivel = f"{v1:.2f}%" if np.isfinite(v1) else "N/D"
            texto_var = f"{variacion:+.0f} pb" if np.isfinite(variacion) else "N/D"
        else:
            variacion = (v1 / v0 - 1.0) * 100.0 if nuevo_dato and v0 != 0 else np.nan
            nivel = f"{v1:,.2f}" if np.isfinite(v1) else "N/D"
            texto_var = f"{variacion:+.2f}%" if np.isfinite(variacion) else "N/D"
        meta = bundle.get("series_metadata", {}).get(clave, {})
        if clave == "S&P IPSA (Chile)":
            etiqueta = meta.get("label", "IPSA: fuente sin verificar")
        fila = {
            "Determinante": etiqueta, "Ref.": "T−1 (Ext., orientativo)" if es_ext_t1 else "T (Local)",
            "Nivel Corte": nivel, "_val_vc": variacion, "Var. Corte VC": texto_var,
            "Inicio efectivo": f_ini.date().isoformat() if f_ini is not None else None,
            "Fin efectivo": f_fin.date().isoformat() if f_fin is not None else None,
            "Fuente": meta.get("source", "Fuente no identificada"),
        }
        if modo_col_hoy in ("MTD", "YTD"):
            metricas = calcular_metricas_serie(sm.get(clave), unidad, bundle.get("fecha_corte"))
            valor = metricas.get("d_mtd" if modo_col_hoy == "MTD" else "d_ytd", np.nan)
            fila["_val_hoy"] = valor
            fila[f"Δ {modo_col_hoy} Mercado Hoy"] = (
                (f"{valor:+.0f} pb" if unidad == "pb" else f"{valor:+.2f}%") if np.isfinite(valor) else "N/D"
            )
        filas.append(fila)
    return pd.DataFrame(filas)


def _drivers_resumen(f0: pd.Timestamp, f1: pd.Timestamp, bundle: dict) -> dict:
    sm = bundle["series_mercado"]
    f0_e, f1_e = f0 - pd.Timedelta(days=1), f1 - pd.Timedelta(days=1)

    def variacion(clave, inicio, fin, unidad):
        serie = sm.get(clave)
        if serie is None:
            return np.nan
        serie = serie.dropna().sort_index()
        if serie.empty:
            return np.nan
        anterior = serie.loc[:inicio]
        nuevas = serie.loc[(serie.index > inicio) & (serie.index <= fin)]
        if anterior.empty or nuevas.empty:
            return np.nan
        v0, v1 = anterior.iloc[-1], nuevas.iloc[-1]
        if not (np.isfinite(v0) and np.isfinite(v1)):
            return np.nan
        if unidad == "pb":
            return (v1 - v0) * 100.0
        return (v1 / v0 - 1.0) * 100.0 if v0 != 0 else np.nan

    return {
        "acwi_pct": variacion("MSCI ACWI (Mundo Total)", f0_e, f1_e, "pct"),
        "dolar_pct": variacion("Dólar Observado (BCCh)", f0, f1, "pct"),
        "ipsa_pct": variacion("S&P IPSA (Chile)", f0, f1, "pct"),
        "btu10_pb": variacion("Chile BTU 10Y (UF)", f0, f1, "pb"),
        "btp10_pb": variacion("Chile BTP 10Y (Pesos)", f0, f1, "pb"),
        "ust10_pb": variacion("US 10Y", f0_e, f1_e, "pb"),
    }


def _explicacion_simple(etiqueta: str, r_uf: dict[str, float], drv: dict) -> str:
    def movimiento(valor: float | None, unidad: str) -> tuple[str, int | None]:
        """Devuelve el valor mostrado y su dirección a la misma precisión."""
        if valor is None or not np.isfinite(valor):
            return "s/i", None
        texto = f"{valor:+.0f}" if unidad == " pb" else f"{valor:+.2f}"
        mostrado = float(texto)
        if mostrado == 0:
            return ("0" if unidad == " pb" else "0.00") + unidad, 0
        return texto + unidad, 1 if mostrado > 0 else -1

    rendimientos = []
    for fondo in FONDOS:
        valor, _ = movimiento(r_uf.get(fondo), "%")
        rendimientos.append(f"{fondo} {valor}")

    acwi, dir_acwi = movimiento(drv.get("acwi_pct"), "%")
    dolar, dir_dolar = movimiento(drv.get("dolar_pct"), "%")
    mecanismos = []
    if dir_acwi in (-1, 1):
        efecto = "favorecer" if dir_acwi > 0 else "presionar a la baja"
        mecanismos.append(f"Las bolsas globales pudieron {efecto} la parte accionaria internacional.")
    if dir_dolar in (-1, 1):
        efecto = "elevar" if dir_dolar > 0 else "reducir"
        mecanismos.append(f"El dólar pudo {efecto} el valor en pesos de los activos en USD sin cobertura.")

    tasas = []
    efectos_bonos = {1: [], -1: []}
    for clave, nombre in (
        ("btu10_pb", "BTU 10 años (tasa real en UF)"),
        ("btp10_pb", "BTP 10 años (tasa nominal en pesos)"),
        ("ust10_pb", "Tesoro de EE. UU. 10 años (tasa nominal en USD)"),
    ):
        valor, direccion = movimiento(drv.get(clave), " pb")
        tasas.append(f"{nombre} {valor}")
        if direccion in efectos_bonos:
            efectos_bonos[direccion].append(nombre.split(" (")[0])
    for direccion, nombres in efectos_bonos.items():
        if nombres:
            cambio = "alza" if direccion > 0 else "baja"
            efecto = "reducir" if direccion > 0 else "elevar"
            mecanismos.append(f"La {cambio} ({', '.join(nombres)}) pudo {efecto} el precio de bonos comparables.")

    observaciones = (
        f"**Lectura rápida ({etiqueta}).** Rentabilidades en UF: {', '.join(rendimientos)}. "
        f"Mercado: acciones globales (ETF ACWI en USD) {acwi}, dólar observado (CLP por USD) {dolar}. "
        f"Tasas: {', '.join(tasas)}."
    )
    if not mecanismos:
        return observaciones
    return (
        f"{observaciones} Posibles efectos: {' '.join(mecanismos)} "
        "Para estimar el aporte a cada fondo se requieren sus posiciones, duración y coberturas."
    )


def _lectura_fondos(r_uf: dict[str, float], drv: dict) -> list[dict]:
    """Separa los resultados observados de los mecanismos de sensibilidad."""
    lecturas = []
    for fondo in FONDOS:
        valor = r_uf.get(fondo, np.nan)
        disponible = valor is not None and bool(np.isfinite(valor))
        if disponible:
            signo = "aumentó" if round(valor, 2) > 0 else "disminuyó" if round(valor, 2) < 0 else "no varió a dos decimales"
            resultado = f"El Fondo {fondo} {signo}: {valor:+.2f}% real en UF."
        else:
            resultado = f"Fondo {fondo}: rentabilidad real en UF no disponible para el período."
        partes = []
        if fondo in {"A", "B", "C"}:
            acwi = drv.get("acwi_pct", np.nan)
            if acwi is not None and np.isfinite(acwi) and abs(acwi) >= 0.005:
                partes.append("Las acciones globales subieron" if acwi > 0 else "Las acciones globales bajaron")
        if fondo in {"C", "D", "E"}:
            btu, btp = drv.get("btu10_pb", np.nan), drv.get("btp10_pb", np.nan)
            for tasa, nombre in ((btu, "UF"), (btp, "pesos")):
                if tasa is not None and np.isfinite(tasa) and abs(tasa) >= 0.5:
                    cambio, efecto = ("subieron", "presionar") if tasa > 0 else ("bajaron", "favorecer")
                    partes.append(f"Las tasas largas en {nombre} {cambio}; eso pudo {efecto} los precios de bonos comparables")
        fx = drv.get("dolar_pct", np.nan)
        if fx is not None and np.isfinite(fx) and abs(fx) >= 0.005:
            partes.append("El efecto del dólar depende de la exposición extranjera y de las coberturas de cada AFP")
        lectura = ". ".join(partes) + "." if partes else "No hay variaciones de mercado suficientes para una lectura del período."
        lectura += " La contribución efectiva requiere conocer posiciones, duración y coberturas."
        lecturas.append({"fondo": fondo, "rentabilidad_real": float(valor) if disponible else np.nan,
                         "resultado": resultado, "lectura": lectura, "disponible": disponible})
    return lecturas


def _retornos_tramo(f0: pd.Timestamp, f1: pd.Timestamp, bundle: dict) -> tuple[dict[str, float], dict[str, float]]:
    """Acumula exactamente los mismos retornos diarios que usa la curva anual.

    Un hueco invalida el acumulado; no se completa con cero ni se omite con skipna.
    UF exige también observaciones exactas en ambos cierres.
    """
    f0, f1 = _corte(f0), _corte(f1)
    dias = pd.DatetimeIndex(bundle.get("dias_habiles", []))
    tramo = dias[(dias > f0) & (dias <= f1)]
    r_nom, r_uf = {f: np.nan for f in FONDOS}, {f: np.nan for f in FONDOS}
    if f0 not in dias or f1 not in dias or len(tramo) == 0 or f1 <= f0:
        return r_nom, r_uf
    uf = bundle.get("series_mercado", {}).get("UF ($)")
    uf0, uf1 = _valor_exacto(uf, f0), _valor_exacto(uf, f1)
    uf_ok = np.isfinite(uf0) and np.isfinite(uf1) and uf0 > 0 and uf1 > 0
    for fondo in FONDOS:
        if fondo not in bundle.get("piv_vc", {}):
            continue
        for clave, salida in (("ret_nom_diario", r_nom), ("ret_uf_diario", r_uf)):
            df = bundle.get(clave, pd.DataFrame())
            if fondo not in df or (clave == "ret_uf_diario" and not uf_ok):
                continue
            serie = pd.to_numeric(df[fondo].reindex(tramo), errors="coerce")
            if serie.notna().all() and np.isfinite(serie).all() and (serie > -100).all():
                salida[fondo] = float(((1.0 + serie / 100.0).prod(skipna=False) - 1.0) * 100.0)
    return r_nom, r_uf


def ultimo_dia_comparable(bundle: dict, fechas=None) -> pd.Timestamp | None:
    """Última fecha con retornos nominales disponibles para los cinco fondos."""
    dias = pd.DatetimeIndex(bundle.get("dias_habiles", []) if fechas is None else fechas)
    nominal = bundle.get("ret_nom_diario", pd.DataFrame()).reindex(index=dias, columns=FONDOS)
    validos = np.isfinite(nominal) & nominal.gt(-100)
    candidatos = dias[validos.all(axis=1)]
    return candidatos.max() if len(candidatos) else None


def _cierre_comparable(bundle, dias):
    """Retrocede solo el extremo del tramo; nunca salta huecos dentro del período."""
    comparable = ultimo_dia_comparable(bundle, dias)
    return comparable if comparable is not None else dias[-1]


def resumen_dia(fecha_sel: pd.Timestamp, bundle: dict) -> dict | None:
    dias = pd.DatetimeIndex(bundle.get("dias_habiles", []))
    pos = dias.get_indexer([_corte(fecha_sel)])[0]
    if pos <= 0:
        return None
    f0, f1 = dias[pos - 1], dias[pos]
    r_nom, r_uf = _retornos_tramo(f0, f1, bundle)
    drv = _drivers_resumen(f0, f1, bundle)
    return {
        "f0": f0, "f1": f1, "r_nom": r_nom, "r_uf": r_uf, "drivers": drv,
        "texto": _explicacion_simple(f"Jornada {f1:%d-%m-%Y}", r_uf, drv),
        "lectura_fondos": _lectura_fondos(r_uf, drv), "metodologia": METODOLOGIA_AGREGADO,
        "det_bolsas": _tabla_determinantes_tramo(DETERMINANTES_BOLSAS_FX, f0, f1, bundle),
        "det_rf": _tabla_determinantes_tramo(DETERMINANTES_RENTA_FIJA, f0, f1, bundle),
    }


def _fechas_mes(periodo: str, dias: pd.DatetimeIndex, fecha_corte=None, *, bundle=None) -> tuple[pd.Timestamp | None, pd.Timestamp | None, bool]:
    corte = _corte(fecha_corte)
    dias = pd.DatetimeIndex(dias).sort_values()
    dias = dias[dias <= corte]
    es_mtd = periodo == corte.strftime("%Y%m")
    d_ant = dias[dias.strftime("%Y%m") == mes_mas(periodo, -1)]
    d_mes = dias[dias.strftime("%Y%m") == periodo]
    if len(d_mes) == 0 or len(d_ant) == 0:
        return None, None, es_mtd
    fin_anterior = pd.Timestamp(int(periodo[:4]), int(periodo[4:]), 1) - pd.Timedelta(days=1)
    if not _cierre_suficientemente_proximo(d_ant[-1], fin_anterior):
        return None, None, es_mtd
    return d_ant[-1], _cierre_comparable(bundle, d_mes) if bundle is not None else d_mes[-1], es_mtd


def resumen_mes(periodo: str, bundle: dict, fecha_corte=None) -> dict | None:
    corte = _corte(fecha_corte if fecha_corte is not None else bundle.get("fecha_corte"))
    datos = cortar_bundle(bundle, corte)
    dias = datos["dias_habiles"]
    f0, f1, es_mtd = _fechas_mes(periodo, dias, corte, bundle=datos)
    if f0 is None or f1 is None:
        return None
    r_nom, r_uf = _retornos_tramo(f0, f1, datos)
    drv = _drivers_resumen(f0, f1, datos)
    col_hoy = "MTD" if es_mtd else None
    estado = _estado_periodo(periodo, f1, corte)
    etiqueta = f"{'MTD' if es_mtd else 'Mes parcial' if estado == 'Parcial' else 'Mes'} {nombre_mes(periodo)} (dato al {f1:%d-%m-%Y})"
    hist_rows = []
    for p in [mes_mas(periodo, -k) for k in range(11, -1, -1)]:
        fa, fb, mtd = _fechas_mes(p, dias, corte, bundle=datos)
        if fa is not None and fb is not None:
            _, retorno = _retornos_tramo(fa, fb, datos)
            estado_mes = _estado_periodo(p, fb, corte)
            etiqueta_mes = nombre_mes(p) + (" (MTD)" if mtd else f" (parcial al {fb:%d-%m})" if estado_mes == "Parcial" else "")
            hist_rows.append({"Mes": etiqueta_mes, "Estado": estado_mes,
                              "Inicio": fa.date().isoformat(), "Fin": fb.date().isoformat(),
                              **{f"Fondo {f}": round(retorno.get(f, np.nan), 2) for f in FONDOS}})
    return {
        "periodo": periodo, "f0": f0, "f1": f1, "es_mtd": es_mtd, "estado_periodo": estado,
        "r_nom": r_nom, "r_uf": r_uf, "drivers": drv,
        "texto": _explicacion_simple(etiqueta, r_uf, drv),
        "lectura_fondos": _lectura_fondos(r_uf, drv), "metodologia": METODOLOGIA_AGREGADO,
        "det_bolsas": _tabla_determinantes_tramo(DETERMINANTES_BOLSAS_FX, f0, f1, datos, col_hoy),
        "det_rf": _tabla_determinantes_tramo(DETERMINANTES_RENTA_FIJA, f0, f1, datos, col_hoy),
        "tabla_12m": pd.DataFrame(hist_rows),
    }


def resumen_anual(modo: str, bundle: dict, fecha_corte=None) -> dict | None:
    """YTD respecto del año del corte, o año seleccionado con cobertura explícita."""
    corte = _corte(fecha_corte if fecha_corte is not None else bundle.get("fecha_corte"))
    datos = cortar_bundle(bundle, corte)
    dias = datos["dias_habiles"]
    anio = corte.year if modo == "YTD" else int(modo)
    anterior = dias[(dias.year == anio - 1) & (dias.month == 12)]
    actuales = dias[dias.year == anio]
    if len(anterior) == 0 or len(actuales) == 0:
        return None
    if not _cierre_suficientemente_proximo(anterior[-1], pd.Timestamp(anio - 1, 12, 31)):
        return None
    f_inicio, f_fin = anterior[-1], _cierre_comparable(datos, actuales)
    es_ytd = anio == corte.year
    estado = _estado_periodo(str(anio), f_fin, corte, anual=True)
    etiqueta = f"{'YTD' if es_ytd else 'Año parcial' if estado == 'Parcial' else 'Año'} {anio} (dato al {f_fin:%d-%m-%Y})"
    r_nom, r_uf = _retornos_tramo(f_inicio, f_fin, datos)
    drv = _drivers_resumen(f_inicio, f_fin, datos)
    sub_dias = dias[(dias >= f_inicio) & (dias <= f_fin)]
    ret = datos.get("ret_uf_diario", pd.DataFrame()).reindex(index=sub_dias[1:], columns=FONDOS)
    uf = _serie_limpia(datos.get("series_mercado", {}).get("UF ($)")).reindex(sub_dias)
    uf_valida = (uf > 0) & (uf.shift(1) > 0)
    ret = ret.where(uf_valida.iloc[1:], axis=0)
    idx_uf = pd.DataFrame(np.nan, index=sub_dias, columns=FONDOS)
    for fondo in FONDOS:
        if fondo not in datos.get("piv_vc", {}) or not ret[fondo].notna().any():
            continue
        # La línea se interrumpe ante un faltante y no reaparece como si ese día
        # hubiese rendido 0%. El nivel final y la tarjeta comparten la fórmula.
        idx_uf.loc[f_inicio, fondo] = 100.0
        idx_uf.loc[sub_dias[1:], fondo] = (1.0 + ret[fondo] / 100.0).cumprod(skipna=False) * 100.0
    filas = []
    for periodo in lista_meses(f"{anio}01", f"{anio}{f_fin.month:02d}"):
        fa, fb, mtd = _fechas_mes(periodo, dias, corte, bundle=datos)
        if fa is None or fb is None:
            continue
        _, retorno = _retornos_tramo(fa, fb, datos)
        estado_mes = _estado_periodo(periodo, fb, corte)
        etiqueta_mes = nombre_mes(periodo) + (" (MTD)" if mtd else f" (parcial al {fb:%d-%m})" if estado_mes == "Parcial" else "")
        filas.append({"Mes": etiqueta_mes, "Estado": estado_mes,
                      "Inicio": fa.date().isoformat(), "Fin": fb.date().isoformat(),
                      **{f"Fondo {f}": round(retorno.get(f, np.nan), 2) for f in FONDOS}})
    return {
        "etiqueta": etiqueta, "f_inicio": f_inicio, "f_fin": f_fin, "es_ytd": es_ytd, "estado_periodo": estado,
        "r_nom": r_nom, "r_uf": r_uf, "drivers": drv,
        "texto": _explicacion_simple(etiqueta, r_uf, drv),
        "lectura_fondos": _lectura_fondos(r_uf, drv), "metodologia": METODOLOGIA_AGREGADO,
        "det_bolsas": _tabla_determinantes_tramo(DETERMINANTES_BOLSAS_FX, f_inicio, f_fin, datos, "YTD" if es_ytd else None),
        "det_rf": _tabla_determinantes_tramo(DETERMINANTES_RENTA_FIJA, f_inicio, f_fin, datos, "YTD" if es_ytd else None),
        "indice_uf_100": idx_uf, "tabla_meses": pd.DataFrame(filas),
    }


def comparar_afps(bundle: dict, fondo: str, fecha_inicio, fecha_fin) -> pd.DataFrame:
    """Comparación por AFP con cierres exactos, sin rellenar valores ausentes.

    Retorno nominal del valor cuota; retorno real = (VC1/VC0)/(UF1/UF0) − 1.
    No simula AFP que no está en la descarga ni descuenta comisiones personales.
    """
    columnas = ["AFP", "Inicio", "Fin", "Nominal (%)", "Real UF (%)", "Estado"]
    inicio, fin = _corte(fecha_inicio), _corte(fecha_fin)
    if fondo not in FONDOS:
        raise ValueError("Fondo debe ser A, B, C, D o E")
    if fin <= inicio:
        raise ValueError("La fecha final debe ser posterior a la inicial")
    corte = _corte(bundle.get("fecha_corte"))
    if fin > corte:
        raise ValueError("La fecha final no puede superar el corte del análisis")
    valores = bundle.get("piv_vc", {}).get(fondo)
    if valores is None or valores.empty:
        return pd.DataFrame(columns=columnas)
    uf = bundle.get("series_mercado", {}).get("UF ($)")
    uf0, uf1 = _valor_exacto(uf, inicio), _valor_exacto(uf, fin)
    uf_ok = np.isfinite(uf0) and np.isfinite(uf1) and uf0 > 0 and uf1 > 0
    filas = []
    for afp in valores.columns:
        serie = _serie_limpia(valores[afp], corte)
        v0, v1 = serie.get(inicio, np.nan), serie.get(fin, np.nan)
        nominal, real = np.nan, np.nan
        if np.isfinite(v0) and np.isfinite(v1) and v0 > 0 and v1 > 0:
            nominal = (v1 / v0 - 1.0) * 100.0
            real = ((v1 / v0) / (uf1 / uf0) - 1.0) * 100.0 if uf_ok else np.nan
            estado = "Disponible" if uf_ok else "Nominal disponible; UF faltante en un cierre"
        else:
            estado = "Valor cuota faltante en un cierre; no se interpola"
        filas.append({"AFP": str(afp), "Inicio": inicio.date().isoformat(), "Fin": fin.date().isoformat(),
                      "Nominal (%)": nominal, "Real UF (%)": real, "Estado": estado})
    return pd.DataFrame(filas, columns=columnas)

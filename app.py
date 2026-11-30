from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import logging
import socket
from urllib.parse import quote
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
import yfinance as yf

import sp_data

try:
    from tvDatafeed import Interval, TvDatafeed

    logging.getLogger("tvDatafeed").setLevel(logging.ERROR)
    TV_AVAILABLE = True
except ImportError:
    TV_AVAILABLE = False

st.set_page_config(
    page_title="Monitor Macro & Multifondos | Chile & Global",
    page_icon="📊",
    layout="wide",
)

TZ_CL = ZoneInfo("America/Santiago")
FONDOS = sp_data.FONDOS
COLORES_FONDOS = {
    "A": "#ef4444",
    "B": "#f97316",
    "C": "#eab308",
    "D": "#22c55e",
    "E": "#38bdf8",
}

# --- ACTIVOS DE MERCADO ---
KPI_INTRADAY = {
    "USD/CLP": "CLP=X",
    "DXY (Dólar Global)": "DX-Y.NYB",
    "Cobre (US$/lb)": "HG=F",
    "WTI (US$/bbl)": "CL=F",
    "VIX (Acciones)": "^VIX",
    "MOVE (Bonos EE.UU.)": "^MOVE",
}

FX_Y_COMMODITIES_TABLA = {
    "USD/CLP (Peso Chileno)": "CLP=X",
    "DXY (Índice Dólar Global)": "DX-Y.NYB",
    "Cobre COMEX (US$/lb)": "HG=F",
    "Petróleo WTI (US$/bbl)": "CL=F",
    "USD/BRL (Real Brasileño)": "BRL=X",
    "USD/MXN (Peso Mexicano)": "MXN=X",
    "USD/COP (Peso Colombiano)": "COP=X",
    "EUR/USD (Euro)": "EURUSD=X",
    "USD/JPY (Yen Japonés)": "JPY=X",
}

GLOBAL_BENCHMARKS = [
    ("Acciones Globales", "MSCI ACWI (Mundo Total)", "ACWI"),
    ("Acciones Globales", "Mercados Emergentes (EEM)", "EEM"),
    ("EE. UU.", "S&P 500", "^GSPC"),
    ("EE. UU.", "Nasdaq Composite", "^IXIC"),
    ("EE. UU.", "Dow Jones", "^DJI"),
    ("Europa / Asia", "DAX (Alemania)", "^GDAXI"),
    ("Europa / Asia", "FTSE 100 (Reino Unido)", "^FTSE"),
    ("Europa / Asia", "Nikkei 225 (Japón)", "^N225"),
    ("LatAm", "Bovespa (Brasil)", "^BVSP"),
    ("LatAm", "Chile ETF (ECH, US$)", "ECH"),
    ("Renta Fija Global", "Bonos Globales Grado Inv. (AGG)", "AGG"),
    ("Renta Fija Global", "Deuda Soberana Emergente (EMB)", "EMB"),
    ("Renta Fija Global", "Bonos High Yield Global (HYG)", "HYG"),
]


# --- FUNCIONES DE DESCARGA ---
def _finalize_series(df: pd.DataFrame, only_last_day: bool) -> pd.DataFrame:
    if df is None or df.empty or "Close" not in df.columns:
        return pd.DataFrame()
    df = df[["Close"]].dropna()
    df = df[~df.index.duplicated(keep="last")].sort_index()
    if df.empty:
        return pd.DataFrame()

    dates = sorted(set(df.index.date))
    prev_close = float(df.loc[df.index.date == dates[-2], "Close"].iloc[-1]) if len(dates) >= 2 else float(df["Close"].iloc[0])

    if only_last_day and len(dates) >= 1:
        sub_last = df.loc[df.index.date == dates[-1]].copy()
        df = sub_last if (len(sub_last) >= 3 or len(dates) == 1) else df.loc[df.index.date >= dates[-2]].copy()

    df["PrevClose"] = prev_close
    df["PctChange"] = ((df["Close"] / prev_close) - 1.0) * 100.0 if prev_close != 0 else 0.0
    return df


def _fetch_yf_intraday(ticker: str, interval: str = "5m", only_last_day: bool = True) -> pd.DataFrame:
    try:
        df = yf.Ticker(ticker).history(period="5d", interval=interval)
        if df is None or df.empty:
            df = yf.Ticker(ticker).history(period="1mo", interval="1d")
            if df is None or df.empty:
                return pd.DataFrame()
            only_last_day = False
        if df.index.tz is None:
            df.index = df.index.tz_localize("UTC")
        df.index = df.index.tz_convert(TZ_CL)
        return _finalize_series(df, only_last_day)
    except Exception:
        return pd.DataFrame()


def _fetch_yf_horizon(ticker: str) -> dict:
    try:
        df = yf.Ticker(ticker).history(period="1y", interval="1d")
        if df is None or df.empty:
            return {}
        s = df["Close"].dropna()
        if len(s) < 2:
            return {}
        last = float(s.iloc[-1])
        p1 = float(s.iloc[-2])
        p5 = float(s.iloc[-6]) if len(s) >= 6 else float(s.iloc[0])
        p20 = float(s.iloc[-21]) if len(s) >= 21 else float(s.iloc[0])
        # Cierre del año anterior para YTD
        anio_act = s.index[-1].year
        s_prev_y = s[s.index.year < anio_act]
        pytd = float(s_prev_y.iloc[-1]) if not s_prev_y.empty else float(s.iloc[0])
        return {
            "last": last,
            "d1": (last / p1 - 1.0) * 100.0,
            "d5": (last / p5 - 1.0) * 100.0,
            "d20": (last / p20 - 1.0) * 100.0,
            "ytd": (last / pytd - 1.0) * 100.0,
        }
    except Exception:
        return {}


def _fetch_ipsa_intraday(interval: str = "5m") -> pd.DataFrame:
    if not TV_AVAILABLE:
        return pd.DataFrame()
    tv_iv = {"1m": Interval.in_1_minute, "5m": Interval.in_5_minute, "15m": Interval.in_15_minute}.get(interval, Interval.in_5_minute)
    try:
        tv = TvDatafeed()
        df = tv.get_hist(symbol="SP_IPSA", exchange="BCS", interval=tv_iv, n_bars=300)
        if df is None or df.empty:
            return pd.DataFrame()
        df = df[["close"]].rename(columns={"close": "Close"}).dropna()
        local_tz = datetime.now().astimezone().tzinfo
        if df.index.tz is None:
            df.index = df.index.tz_localize(local_tz)
        df.index = df.index.tz_convert(TZ_CL)
        return _finalize_series(df, True)
    except Exception:
        return pd.DataFrame()


@st.cache_data(ttl=300, show_spinner=False)
def load_market_snapshot(interval: str, only_last_day: bool) -> dict:
    res = {"kpis": {}, "fx_comm": {}, "benchmarks": []}
    with ThreadPoolExecutor(max_workers=10) as pool:
        f_kpi = {k: pool.submit(_fetch_yf_intraday, t, interval, only_last_day) for k, t in KPI_INTRADAY.items()}
        f_ipsa = pool.submit(_fetch_ipsa_intraday, interval)
        f_fx = {k: pool.submit(_fetch_yf_horizon, t) for k, t in FX_Y_COMMODITIES_TABLA.items()}
        f_bm = [(cat, nom, pool.submit(_fetch_yf_horizon, t)) for cat, nom, t in GLOBAL_BENCHMARKS]

        for k, fut in f_kpi.items():
            try:
                res["kpis"][k] = fut.result(timeout=25)
            except Exception:
                res["kpis"][k] = pd.DataFrame()
        try:
            res["kpis"]["S&P IPSA"] = f_ipsa.result(timeout=20)
        except Exception:
            res["kpis"]["S&P IPSA"] = pd.DataFrame()

        for k, fut in f_fx.items():
            try:
                res["fx_comm"][k] = fut.result(timeout=25)
            except Exception:
                res["fx_comm"][k] = {}

        for cat, nom, fut in f_bm:
            try:
                d = fut.result(timeout=25)
                if d:
                    res["benchmarks"].append({"Categoría": cat, "Índice / ETF": nom, **d})
            except Exception:
                pass

    return res


@st.cache_data(ttl=300, show_spinner=False)
def load_multifondos(refrescar: bool = False) -> dict:
    return sp_data.cargar_datos_multifondos(refrescar=refrescar)


def generar_reporte_html(m_snap: dict, mf_bundle: dict, vista_tasas: dict) -> bytes:
    """Genera un archivo HTML interactivo autocontenido (con las 4 pestañas) listo para enviar adjunto por correo."""
    ahora = datetime.now(TZ_CL).strftime("%d-%m-%Y %H:%M")

    def _df_html(df: pd.DataFrame, fmt_map: dict | None = None) -> str:
        if df is None or df.empty:
            return "<p>Sin datos disponibles.</p>"
        d = df.copy()
        if fmt_map:
            for col, fn in fmt_map.items():
                if col in d.columns:
                    d[col] = d[col].map(fn)
        return d.to_html(index=False, border=0, classes="tbl")

    # Tablas Mercado
    fx_rows = [
        {
            "Activo / Moneda": nom,
            "Último": f"{d['last']:,.2f}",
            "Δ 1 Día": f"{d['d1']:+.2f}%",
            "Δ 5 Días": f"{d['d5']:+.2f}%",
            "Δ 1 Mes": f"{d['d20']:+.2f}%",
            "Δ Año YTD": f"{d['ytd']:+.2f}%",
        }
        for nom, d in m_snap.get("fx_comm", {}).items()
        if d
    ]
    html_fx = _df_html(pd.DataFrame(fx_rows))

    tb_t = vista_tasas.get("tabla_resumen", pd.DataFrame()).copy()
    for c in ("Cambio Día (pb)", "Cambio 1 Mes (pb)", "Cambio Año YTD (pb)"):
        if c in tb_t.columns:
            tb_t[c] = tb_t[c].map(lambda x: f"{x:+.0f} pb" if pd.notna(x) else "—")
    html_tasas = _df_html(tb_t)

    m_us, m_cl = vista_tasas.get("mensual_us", pd.DataFrame()), vista_tasas.get("mensual_cl", pd.DataFrame())
    tb_m_tasas = pd.concat([m_us, m_cl], axis=1).iloc[::-1].reset_index().rename(columns={"index": "Mes"})
    fmt_mt = {c: (lambda x: f"{x:.2f}%" if pd.notna(x) else "—") for c in tb_m_tasas.columns if c != "Mes"}
    html_tasas_m = _df_html(tb_m_tasas, fmt_mt)

    bm_rows = [
        {
            "Categoría": r["Categoría"],
            "Índice / ETF": r["Índice / ETF"],
            "Último": f"{r['last']:,.2f}",
            "Δ 1 Día": f"{r['d1']:+.2f}%",
            "Δ 5 Días": f"{r['d5']:+.2f}%",
            "Δ 1 Mes": f"{r['d20']:+.2f}%",
            "Δ Año YTD": f"{r['ytd']:+.2f}%",
        }
        for r in m_snap.get("benchmarks", [])
    ]
    html_bm = _df_html(pd.DataFrame(bm_rows))

    # Multifondos Diario, Mensual y Anual
    dias = mf_bundle["dias_habiles"]
    res_d = sp_data.resumen_dia(dias[-1], mf_bundle) if len(dias) >= 2 else None
    ult20 = mf_bundle["ret_uf_diario"].tail(20).iloc[::-1].copy()
    ult20.index = ult20.index.strftime("%d-%m-%Y")
    ult20 = ult20.rename(columns={f: f"Fondo {f}" for f in FONDOS}).reset_index().rename(columns={"fecha": "Fecha", "index": "Fecha"})
    fmt_f = {f"Fondo {f}": (lambda x: f"{x:+.2f}%" if pd.notna(x) else "—") for f in FONDOS}
    html_d = _df_html(ult20, fmt_f)

    per_ult = dias[-1].strftime("%Y%m") if len(dias) else ""
    res_m = sp_data.resumen_mes(per_ult, mf_bundle) if per_ult else None
    html_m = _df_html(res_m["tabla_12m"].iloc[::-1], fmt_f) if res_m else ""

    res_a = sp_data.resumen_anual("YTD", mf_bundle)
    html_a = _df_html(res_a["tabla_meses"], fmt_f) if res_a else ""

    txt_d = res_d["texto"].replace("**", "") if res_d else ""
    txt_m = res_m["texto"].replace("**", "") if res_m else ""
    txt_a = res_a["texto"].replace("**", "") if res_a else ""

    doc = f"""<!DOCTYPE html>
<html lang="es"><head><meta charset="utf-8">
<title>Monitor Macro y Multifondos ({ahora})</title>
<style>
  body {{ font-family: Segoe UI, Arial, sans-serif; background:#0e1117; color:#f0f6fc; margin:24px; }}
  h1 {{ margin-bottom:4px; font-size:22px; }}
  .sub {{ color:#94a3b8; font-size:13px; margin-bottom:18px; }}
  .tabs button {{ background:#161b22; color:#cbd5e1; border:1px solid #30363d; padding:9px 16px; cursor:pointer; border-radius:6px 6px 0 0; margin-right:4px; font-weight:600; }}
  .tabs button.active {{ background:#1f6feb; color:#fff; border-color:#1f6feb; }}
  .pane {{ display:none; border:1px solid #30363d; padding:18px; border-radius:0 8px 8px 8px; background:#131720; }}
  .pane.active {{ display:block; }}
  .note {{ background:#1e293b; border-left:4px solid #38bdf8; padding:10px 14px; border-radius:4px; margin:10px 0 16px 0; font-size:14px; }}
  table.tbl {{ width:100%; border-collapse:collapse; margin:10px 0 22px 0; font-size:13px; }}
  table.tbl th {{ background:#1e293b; color:#e2e8f0; text-align:left; padding:8px 10px; border-bottom:1px solid #334155; }}
  table.tbl td {{ padding:7px 10px; border-bottom:1px solid #1e293b; }}
  h3 {{ color:#38bdf8; margin-top:18px; margin-bottom:6px; font-size:16px; }}
</style></head><body>
<h1>📊 Monitor Macro & Multifondos</h1>
<div class="sub">Corte generado el {ahora} (hora Chile) · Fuentes públicas: SP, BCCh, Yahoo Finance y TradingView</div>
<div class="tabs">
  <button class="active" onclick="openTab(event,'t1')">⚡ Monitor de Mercados</button>
  <button onclick="openTab(event,'t2')">📅 Multifondos: Diario</button>
  <button onclick="openTab(event,'t3')">📆 Multifondos: Mensual</button>
  <button onclick="openTab(event,'t4')">📈 Multifondos: Anual (YTD)</button>
</div>
<div id="t1" class="pane active">
  <h3>💵 Divisas, Materias Primas y Monedas Comparables</h3>{html_fx}
  <h3>🏦 Tasas de Interés: Chile y EE. UU. (Resumen Actual)</h3>{html_tasas}
  <h3>📅 Evolución Mensual de Tasas (Cierre Mensual)</h3>{html_tasas_m}
  <h3>🌎 Bolsas Mundiales y Renta Fija Internacional</h3>{html_bm}
</div>
<div id="t2" class="pane"><div class="note">{txt_d}</div><h3>Últimos 20 Días Hábiles (Real UF %)</h3>{html_d}</div>
<div id="t3" class="pane"><div class="note">{txt_m}</div><h3>Últimos 12 Meses (Real UF %)</h3>{html_m}</div>
<div id="t4" class="pane"><div class="note">{txt_a}</div><h3>Desglose Mensual Año en Curso (Real UF %)</h3>{html_a}</div>
<script>
function openTab(ev, id){{
  document.querySelectorAll('.pane').forEach(p=>p.classList.remove('active'));
  document.querySelectorAll('.tabs button').forEach(b=>b.classList.remove('active'));
  document.getElementById(id).classList.add('active');
  ev.currentTarget.classList.add('active');
}}
</script></body></html>"""
    return doc.encode("utf-8")


# --- ESTILOS DE TABLAS Y GRÁFICOS LIMPIOS ---
def _color_signed(val):
    if isinstance(val, (int, float, np.floating)) and not np.isnan(val):
        if val > 0:
            return "color: #2ecc71; font-weight: 600;"
        if val < 0:
            return "color: #ff6b6b; font-weight: 600;"
    return ""


def _color_rate_pb(val):
    if isinstance(val, (int, float, np.floating)) and not np.isnan(val):
        if val > 0:
            return "color: #fb923c; font-weight: 600;"
        if val < 0:
            return "color: #38bdf8; font-weight: 600;"
    return ""


def make_usdclp_chart(df: pd.DataFrame, interval: str, only_last_day: bool, height: int = 365) -> go.Figure:
    fig = go.Figure()
    if df is not None and not df.empty:
        freq = {"1m": "1min", "5m": "5min", "15m": "15min"}.get(interval, "5min")
        s = df["Close"].resample(freq).last().dropna()
        multi_dia = len(set(s.index.date)) > 1
        x_lbl = s.index.strftime("%d-%b %H:%M" if multi_dia else "%H:%M").tolist()
        fig.add_trace(
            go.Scatter(
                x=x_lbl,
                y=s.values,
                mode="lines+markers" if len(s) <= 10 else "lines",
                name="USD/CLP",
                line=dict(color="#38bdf8", width=2.4),
                hovertemplate="%{x}<br><b>$%{y:,.2f}</b><extra></extra>",
            )
        )
        fig.update_xaxes(type="category", categoryorder="array", categoryarray=x_lbl, nticks=7, tickangle=0)

    fig.update_layout(
        title=dict(text="Evolución Intradía USD/CLP", x=0.01, xanchor="left", font=dict(size=15)),
        yaxis_title="Pesos por US$",
        template="plotly_dark",
        height=height,
        margin=dict(l=55, r=20, t=45, b=35),
        showlegend=False,
        hovermode="x unified",
    )
    return fig


def _render_drivers_row(drv: dict, es_diario: bool = False):
    suf = " (T-1)" if es_diario else ""
    cols = st.columns(5)

    def _fmt(v, unit="%"):
        if v is None or np.isnan(v):
            return "s/i"
        return f"{v:+.2f}%" if unit == "%" else f"{v:+.0f} pb"

    cols[0].metric(f"Acciones Mundo ACWI{suf}", _fmt(drv["acwi_pct"]))
    cols[1].metric("Dólar Observado", _fmt(drv["dolar_pct"]))
    cols[2].metric("Bolsa Local (IPSA)", _fmt(drv["ipsa_pct"]))
    cols[3].metric("Tasa Chile BTU 10Y (UF)", _fmt(drv["btu10_pb"], "pb"))
    cols[4].metric(f"Tesoro EE.UU. 10Y{suf}", _fmt(drv["ust10_pb"], "pb"))


# ==============================================================================
# ENCABEZADO
# ==============================================================================
mf_bundle_global = load_multifondos(refrescar=False)
col_t, col_sh, col_b = st.columns([3.7, 1.35, 1.05])
with col_t:
    st.title("📊 Monitor Macro & Multifondos")
    st.caption(
        f"Hora actual (Chile): {datetime.now(TZ_CL).strftime('%d-%m-%Y %H:%M:%S')} · "
        "Fuentes públicas: Superintendencia de Pensiones (SP), Banco Central de Chile (BCCh), Yahoo Finance y TradingView"
    )
with col_sh:
    st.write("")
    with st.popover("📤 Exportar / Compartir", width="stretch"):
        st.markdown("**Enviar corte interactivo por correo (funciona en cualquier PC sin bloqueos de red):**")
        m_export = load_market_snapshot("5m", True)
        vt_export = sp_data.construir_vista_tasas(mf_bundle_global)
        html_bytes = generar_reporte_html(m_export, mf_bundle_global, vt_export)
        st.download_button(
            "📥 Descargar Reporte .HTML (4 pestañas)",
            data=html_bytes,
            file_name=f"Monitor_Mercados_SP_{datetime.now(TZ_CL).strftime('%Y%m%d_%H%M')}.html",
            mime="text/html",
            type="primary",
            width="stretch",
        )
        st.caption("Adjunta ese archivo `.html` en Outlook: quien lo reciba hace doble clic y ve las 4 pestañas en su navegador.")
with col_b:
    st.write("")
    if st.button("🔄 UPDATE", type="primary", width="stretch"):
        st.cache_data.clear()
        load_multifondos(refrescar=True)
        st.rerun()

tab_mkt, tab_dia, tab_mes, tab_anual = st.tabs(
    [
        "⚡ Monitor de Mercados",
        "📅 Multifondos: Diario",
        "📆 Multifondos: Mensual",
        "📈 Multifondos: Anual",
    ]
)

# ==============================================================================
# TAB 1: MONITOR DE MERCADOS (SE AUTO-AJUSTA CADA 5 MIN DURANTE EL DÍA)
# ==============================================================================
with tab_mkt:
    c1, c2, c3 = st.columns([1.2, 1.4, 2.4])
    interval = c1.selectbox("Intervalo USD/CLP", ["1m", "5m", "15m"], index=1)
    view_mode = c2.selectbox("Ventana USD/CLP", ["Última sesión", "Últimos 5 días"], index=0)
    with c3:
        st.write("")
        auto_refresh = st.toggle("⏱️ Auto-actualizar cada 5 min durante el día", value=True)
    only_last_day = view_mode == "Última sesión"

    @st.fragment(run_every="5m" if auto_refresh else None)
    def _panel_mercados_vivo():
        with st.spinner("Actualizando datos de mercado y tasas..."):
            m_snap = load_market_snapshot(interval, only_last_day)
            mf_live = load_multifondos(refrescar=False)
            vista_tasas = sp_data.construir_vista_tasas(mf_live)
        st.caption(f"🟢 Última actualización automática: **{datetime.now(TZ_CL).strftime('%H:%M:%S')}** (Chile)")

        # 1. Tarjetas superiores rápidas
        k_cols = st.columns(7)
        kpi_defs = [
            ("USD/CLP", "USD/CLP", "{:,.1f}", False),
            ("DXY (Dólar Global)", "DXY (Dólar Global)", "{:,.2f}", False),
            ("Cobre (US$/lb)", "Cobre (US$/lb)", "{:,.2f}", False),
            ("WTI (US$/bbl)", "WTI (US$/bbl)", "{:,.2f}", False),
            ("S&P IPSA", "S&P IPSA", "{:,.0f}", False),
            ("VIX (Acciones)", "VIX (Acciones)", "{:,.1f}", True),
            ("MOVE (Bonos EE.UU.)", "MOVE (Bonos EE.UU.)", "{:,.1f}", True),
        ]
        for col, (lbl, key_k, fmt, inv) in zip(k_cols, kpi_defs):
            df_k = m_snap["kpis"].get(key_k, pd.DataFrame())
            if not df_k.empty:
                col.metric(
                    lbl,
                    fmt.format(df_k["Close"].iloc[-1]),
                    f"{df_k['PctChange'].iloc[-1]:+.2f}%",
                    delta_color="inverse" if inv else "normal",
                )
            else:
                col.metric(lbl, "N/D")

        st.divider()

        # 2. Divisas y Materias Primas (Tabla + Gráfico limpio de USD/CLP)
        st.subheader("💵 Tipo de Cambio, Materias Primas y Monedas Comparables")
        col_fx_tbl, col_fx_ch = st.columns([1.55, 1.25])
        with col_fx_tbl:
            fx_rows = []
            for nom, d in m_snap["fx_comm"].items():
                if d:
                    fx_rows.append(
                        {
                            "Activo / Moneda": nom,
                            "Último": d["last"],
                            "Δ 1 Día": d["d1"],
                            "Δ 5 Días": d["d5"],
                            "Δ 1 Mes": d["d20"],
                            "Δ Año YTD": d["ytd"],
                        }
                    )
            if fx_rows:
                df_fx_t = pd.DataFrame(fx_rows)
                cols_v = ["Δ 1 Día", "Δ 5 Días", "Δ 1 Mes", "Δ Año YTD"]
                st.dataframe(
                    df_fx_t.style.format(
                        {"Último": "{:,.2f}", **{c: "{:+.2f}%" for c in cols_v}}
                    ).map(_color_signed, subset=cols_v),
                    width="stretch",
                    hide_index=True,
                    height=365,
                )
        with col_fx_ch:
            st.plotly_chart(
                make_usdclp_chart(m_snap["kpis"].get("USD/CLP", pd.DataFrame()), interval, only_last_day, height=365),
                width="stretch",
                theme=None,
            )

        st.divider()

        # 3. Tasas de Interés Chile y EE.UU. (Tabla Resumen Actual + Tabla Mensual Histórica)
        st.subheader("🏦 Tasas de Interés: Chile y EE. UU.")
        st.caption(
            "💡 **Guía rápida:** `100 pb` (puntos base) = `1,00%`. "
            "Un aumento de tasas (`+pb`) reduce el precio de los bonos; una caída de tasas (`-pb`) aumenta su valor."
        )

        tb_tasas = vista_tasas["tabla_resumen"]
        if not tb_tasas.empty:
            cols_pb = ["Cambio Día (pb)", "Cambio 1 Mes (pb)", "Cambio Año YTD (pb)"]
            st.dataframe(
                tb_tasas.style.format({c: lambda x: f"{x:+.0f} pb" if pd.notna(x) else "—" for c in cols_pb}).map(
                    _color_rate_pb, subset=cols_pb
                ),
                width="stretch",
                hide_index=True,
                height=490,
            )

        st.markdown("**📅 Evolución Mensual de Tasas — Cierre de Cada Mes (Últimos 12–14 Meses, `%`)**")
        m_us = vista_tasas["mensual_us"]
        m_cl = vista_tasas["mensual_cl"]
        if not m_us.empty or not m_cl.empty:
            tb_mensual_tasas = pd.concat([m_us, m_cl], axis=1).iloc[::-1].reset_index().rename(columns={"index": "Mes"})
            cols_num_m = [c for c in tb_mensual_tasas.columns if c != "Mes"]
            st.dataframe(
                tb_mensual_tasas.style.format({c: lambda x: f"{x:.2f}%" if pd.notna(x) else "—" for c in cols_num_m}),
                width="stretch",
                hide_index=True,
                height=390,
            )

        st.divider()

        # 4. Bolsas Mundiales y Renta Fija Internacional (Tabla limpia por categoría)
        st.subheader("🌎 Bolsas Mundiales y Renta Fija Internacional")
        if m_snap["benchmarks"]:
            df_bm = pd.DataFrame(m_snap["benchmarks"]).rename(
                columns={
                    "last": "Último",
                    "d1": "Δ 1 Día",
                    "d5": "Δ 5 Días",
                    "d20": "Δ 1 Mes",
                    "ytd": "Δ Año YTD",
                }
            )
            cols_bm = ["Δ 1 Día", "Δ 5 Días", "Δ 1 Mes", "Δ Año YTD"]
            st.dataframe(
                df_bm[["Categoría", "Índice / ETF", "Último", *cols_bm]]
                .style.format({"Último": "{:,.2f}", **{c: "{:+.2f}%" for c in cols_bm}})
                .map(_color_signed, subset=cols_bm),
                width="stretch",
                hide_index=True,
                height=490,
            )

    _panel_mercados_vivo()

mf_bundle = mf_bundle_global


# ==============================================================================
# TAB 2: MULTIFONDOS — DIARIO
# ==============================================================================
with tab_dia:
    dias_hab = mf_bundle["dias_habiles"]
    if len(dias_hab) < 2:
        st.warning("No se pudieron obtener los Valores Cuota públicos desde la SP.")
    else:
        fecha_sel = st.selectbox(
            "Seleccionar día hábil",
            options=list(dias_hab[1:])[::-1],
            index=0,
            format_func=lambda d: d.strftime("%d-%m-%Y"),
        )
        res_d = sp_data.resumen_dia(fecha_sel, mf_bundle)
        if res_d:
            mc = st.columns(5)
            for i, f in enumerate(FONDOS):
                mc[i].metric(
                    f"Fondo {f} (Real UF)",
                    f"{res_d['r_uf'].get(f, 0.0):+.2f}%",
                    f"Nominal: {res_d['r_nom'].get(f, 0.0):+.2f}%",
                )

            st.info(res_d["texto"])
            st.markdown("**Principales indicadores que explican la jornada:**")
            _render_drivers_row(res_d["drivers"], es_diario=True)

            st.markdown("**📋 Variación Día a Día — Últimos 20 Días Hábiles (Rentabilidad Real en UF, `%`)**")
            ult20 = mf_bundle["ret_uf_diario"].tail(20).iloc[::-1].copy()
            ult20.index = ult20.index.strftime("%d-%m-%Y")
            ult20 = ult20.rename(columns={f: f"Fondo {f}" for f in FONDOS}).reset_index().rename(columns={"fecha": "Fecha", "index": "Fecha"})
            cols_f = [f"Fondo {f}" for f in FONDOS]
            st.dataframe(
                ult20.style.format({c: "{:+.2f}%" for c in cols_f}).map(_color_signed, subset=cols_f),
                width="stretch",
                hide_index=True,
                height=520,
            )


# ==============================================================================
# TAB 3: MULTIFONDOS — MENSUAL
# ==============================================================================
with tab_mes:
    dias_hab = mf_bundle["dias_habiles"]
    if len(dias_hab) < 5:
        st.warning("Datos insuficientes para vista mensual.")
    else:
        meses_disp = [
            p for p in sorted(set(dias_hab.strftime("%Y%m")), reverse=True) if sp_data._fechas_mes(p, dias_hab)[0] is not None
        ]
        per_sel = st.selectbox(
            "Seleccionar mes",
            options=meses_disp,
            index=0,
            format_func=lambda p: f"{sp_data.nombre_mes(p)} (Mes en curso)"
            if sp_data._fechas_mes(p, dias_hab)[2]
            else sp_data.nombre_mes(p),
        )
        res_m = sp_data.resumen_mes(per_sel, mf_bundle)
        if res_m:
            mc = st.columns(5)
            for i, f in enumerate(FONDOS):
                mc[i].metric(
                    f"Fondo {f} (Mes UF)",
                    f"{res_m['r_uf'].get(f, 0.0):+.2f}%",
                    f"Nominal: {res_m['r_nom'].get(f, 0.0):+.2f}%",
                )

            st.info(res_m["texto"])
            st.markdown(f"**Indicadores del mes ({res_m['f0']:%d-%m-%Y} → {res_m['f1']:%d-%m-%Y}):**")
            _render_drivers_row(res_m["drivers"], es_diario=False)

            st.markdown("**📋 Rentabilidad Real UF (%) — Últimos 12 Meses** *(`*` = mes en curso)*")
            tb12 = res_m["tabla_12m"].iloc[::-1].reset_index(drop=True)
            cols_f = [f"Fondo {f}" for f in FONDOS]
            st.dataframe(
                tb12.style.format({c: "{:+.2f}%" for c in cols_f}).map(_color_signed, subset=cols_f),
                width="stretch",
                hide_index=True,
                height=460,
            )


# ==============================================================================
# TAB 4: MULTIFONDOS — ANUAL
# ==============================================================================
with tab_anual:
    modo_anual = st.selectbox(
        "Seleccionar período anual",
        options=["YTD", "12M", "2025"],
        format_func=lambda m: {
            "YTD": "Año en curso (YTD)",
            "12M": "Últimos 12 meses móviles",
            "2025": "Año calendario 2025",
        }[m],
    )
    res_a = sp_data.resumen_anual(modo_anual, mf_bundle)
    if not res_a:
        st.warning("Datos insuficientes para vista anual.")
    else:
        ac = st.columns(5)
        for i, f in enumerate(FONDOS):
            ac[i].metric(
                f"Fondo {f} (Acum. UF)",
                f"{res_a['r_uf'].get(f, 0.0):+.2f}%",
                f"Nominal: {res_a['r_nom'].get(f, 0.0):+.2f}%",
            )

        st.info(res_a["texto"])
        st.markdown(f"**Indicadores acumulados ({res_a['f_inicio']:%d-%m-%Y} → {res_a['f_fin']:%d-%m-%Y}):**")
        _render_drivers_row(res_a["drivers"], es_diario=False)

        a_ch1, a_ch2 = st.columns([1.55, 1.45])
        with a_ch1:
            idx_uf = res_a["indice_uf_100"]
            fig_a = go.Figure()
            for f in FONDOS:
                fig_a.add_trace(
                    go.Scatter(
                        x=idx_uf.index,
                        y=idx_uf[f],
                        mode="lines",
                        name=f"Fondo {f}",
                        line=dict(color=COLORES_FONDOS[f], width=2.3),
                    )
                )
            fig_a.add_hline(y=100, line_dash="dot", line_color="rgba(255,255,255,0.4)")
            fig_a.update_layout(
                title=dict(
                    text=f"Evolución Acumulada Real UF (Base 100 = {res_a['f_inicio']:%d-%m-%Y})",
                    x=0.01,
                    xanchor="left",
                    font=dict(size=15),
                ),
                yaxis_title="Índice Base 100 (UF)",
                template="plotly_dark",
                height=420,
                margin=dict(l=50, r=20, t=48, b=68),
                legend=dict(orientation="h", yanchor="top", y=-0.16, xanchor="center", x=0.5),
                hovermode="x unified",
            )
            st.plotly_chart(fig_a, width="stretch", theme=None)

        with a_ch2:
            st.markdown("**📋 Desglose Mensual Real UF (%) en el Período**")
            tbm = res_a["tabla_meses"]
            cols_f = [f"Fondo {f}" for f in FONDOS]
            st.dataframe(
                tbm.style.format({c: "{:+.2f}%" for c in cols_f}).map(_color_signed, subset=cols_f),
                width="stretch",
                hide_index=True,
                height=420,
            )

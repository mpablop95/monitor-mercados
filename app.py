from datetime import datetime
import logging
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


# --- CARGA UNIFICADA Y GRÁFICO INTRADÍA USD/CLP ---
@st.cache_data(ttl=300, show_spinner=False)
def load_all_data(refrescar: bool = False) -> dict:
    return sp_data.cargar_datos_multifondos(refrescar=refrescar)


@st.cache_data(ttl=300, show_spinner=False)
def fetch_usdclp_intraday(interval: str = "5m", only_last_day: bool = True) -> pd.DataFrame:
    """Descarga velas intradía de USD/CLP desde la misma fuente maestra (TradingView FX_IDC:USDCLP, respaldo Yahoo)."""
    df = pd.DataFrame()
    if TV_AVAILABLE:
        tv_iv = {
            "1m": Interval.in_1_minute,
            "5m": Interval.in_5_minute,
            "15m": Interval.in_15_minute,
        }.get(interval, Interval.in_5_minute)
        try:
            tv = TvDatafeed()
            raw = tv.get_hist(symbol="USDCLP", exchange="FX_IDC", interval=tv_iv, n_bars=500)
            if raw is not None and not raw.empty:
                df = raw[["close"]].rename(columns={"close": "Close"}).dropna()
                local_tz = datetime.now().astimezone().tzinfo
                if df.index.tz is None:
                    df.index = df.index.tz_localize(local_tz)
                df.index = df.index.tz_convert(TZ_CL)
        except Exception:
            df = pd.DataFrame()

    if df.empty:
        try:
            raw_y = yf.Ticker("CLP=X").history(period="5d", interval=interval)
            if raw_y is not None and not raw_y.empty:
                df = raw_y[["Close"]].dropna()
                if df.index.tz is None:
                    df.index = df.index.tz_localize("UTC")
                df.index = df.index.tz_convert(TZ_CL)
        except Exception:
            return pd.DataFrame()

    if df.empty:
        return df

    df = df[~df.index.duplicated(keep="last")].sort_index()
    dates = sorted(set(df.index.date))
    if only_last_day and len(dates) >= 1:
        sub = df.loc[df.index.date == dates[-1]].copy()
        df = sub if (len(sub) >= 3 or len(dates) == 1) else df.loc[df.index.date >= dates[-2]].copy()
    return df


# --- ESTILOS DE COLORES Y COMPONENTES ---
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


def _color_var_str(val):
    s = str(val).strip()
    if s.startswith("+") and s not in ("+0.00%", "+0 pb", "+0.0 pb"):
        return "color: #fb923c; font-weight: 600;" if s.endswith("pb") else "color: #2ecc71; font-weight: 600;"
    if s.startswith("-") and s not in ("-0.00%", "-0 pb", "-0.0 pb"):
        return "color: #38bdf8; font-weight: 600;" if s.endswith("pb") else "color: #ff6b6b; font-weight: 600;"
    return ""


def make_usdclp_chart(df: pd.DataFrame, interval: str, height: int = 385) -> go.Figure:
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


def render_determinantes_tablas(det_bolsas: pd.DataFrame, det_rf: pd.DataFrame, col_var_label: str):
    """Muestra lado a lado las dos tablas de determinantes: Bolsas/Divisas y Renta Fija."""
    c_b, c_rf = st.columns(2)

    def _mostrar(df_in: pd.DataFrame, height: int):
        if df_in is None or df_in.empty:
            st.info("Sin datos disponibles para este período.")
            return
        d = df_in.drop(columns=[c for c in df_in.columns if c.startswith("_")]).rename(
            columns={"Var. Corte VC": col_var_label}
        )
        cols_color = [c for c in d.columns if c.startswith(("Var.", "Δ"))]
        st.dataframe(
            d.style.map(_color_var_str, subset=cols_color),
            width="stretch",
            hide_index=True,
            height=height,
        )

    with c_b:
        st.markdown("**🌎 Principales Bolsas, Tipo de Cambio y Materias Primas**")
        _mostrar(det_bolsas, height=455)
    with c_rf:
        st.markdown("**🏦 Renta Fija: Tasas Locales, EE. UU. y Deuda Internacional**")
        _mostrar(det_rf, height=455)


def generar_reporte_html(tablas_mkt: dict, mf_bundle: dict) -> bytes:
    """Genera un archivo HTML interactivo autocontenido (con las 4 pestañas consistentes Día / MTD / YTD)."""
    ahora = datetime.now(TZ_CL).strftime("%d-%m-%Y %H:%M")

    def _df_html(df: pd.DataFrame, fmt_map: dict | None = None) -> str:
        if df is None or df.empty:
            return "<p>Sin datos disponibles.</p>"
        d = df.drop(columns=[c for c in df.columns if str(c).startswith("_")], errors="ignore").copy()
        if fmt_map:
            for col, fn in fmt_map.items():
                if col in d.columns:
                    d[col] = d[col].map(fn)
        return d.to_html(index=False, border=0, classes="tbl")

    fmt_pct = {
        "Último": lambda x: f"{x:,.2f}",
        "Δ Día": lambda x: f"{x:+.2f}%",
        "Δ MTD": lambda x: f"{x:+.2f}%",
        "Δ YTD": lambda x: f"{x:+.2f}%",
    }
    html_fx = _df_html(tablas_mkt["tabla_fx"], fmt_pct)

    fmt_pb = {c: (lambda x: f"{x:+.0f} pb" if pd.notna(x) else "—") for c in ("Δ Día (pb)", "Δ MTD (pb)", "Δ YTD (pb)")}
    html_tasas = _df_html(tablas_mkt["tabla_tasas"], fmt_pb)

    tm = tablas_mkt["tabla_tasas_mensual"]
    fmt_tm = {c: (lambda x: f"{x:.2f}%" if pd.notna(x) else "—") for c in tm.columns if c != "Mes"}
    html_tasas_m = _df_html(tm, fmt_tm)
    html_bm = _df_html(tablas_mkt["tabla_benchmarks"], fmt_pct)

    dias = mf_bundle["dias_habiles"]
    fmt_f = {f"Fondo {f}": (lambda x: f"{x:+.2f}%" if pd.notna(x) else "—") for f in FONDOS}

    res_d = sp_data.resumen_dia(dias[-1], mf_bundle) if len(dias) >= 2 else None
    ult20 = mf_bundle["ret_uf_diario"].tail(20).iloc[::-1].copy()
    ult20.index = ult20.index.strftime("%d-%m-%Y")
    ult20 = ult20.rename(columns={f: f"Fondo {f}" for f in FONDOS}).reset_index().rename(columns={"fecha": "Fecha", "index": "Fecha"})
    html_d = _df_html(ult20, fmt_f)
    html_d_det = (_df_html(res_d["det_bolsas"]) + _df_html(res_d["det_rf"])) if res_d else ""

    per_ult = dias[-1].strftime("%Y%m") if len(dias) else ""
    res_m = sp_data.resumen_mes(per_ult, mf_bundle) if per_ult else None
    html_m = _df_html(res_m["tabla_12m"].iloc[::-1], fmt_f) if res_m else ""
    html_m_det = (_df_html(res_m["det_bolsas"]) + _df_html(res_m["det_rf"])) if res_m else ""

    res_a = sp_data.resumen_anual("YTD", mf_bundle)
    html_a = _df_html(res_a["tabla_meses"], fmt_f) if res_a else ""
    html_a_det = (_df_html(res_a["det_bolsas"]) + _df_html(res_a["det_rf"])) if res_a else ""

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
<div class="sub">Corte generado el {ahora} (hora Chile) · Variaciones consistentes: Día, MTD (mes a la fecha) y YTD (año a la fecha)</div>
<div class="tabs">
  <button class="active" onclick="openTab(event,'t1')">⚡ Monitor de Mercados</button>
  <button onclick="openTab(event,'t2')">📅 Multifondos: Diario</button>
  <button onclick="openTab(event,'t3')">📆 Multifondos: Mensual (MTD)</button>
  <button onclick="openTab(event,'t4')">📈 Multifondos: Anual (YTD)</button>
</div>
<div id="t1" class="pane active">
  <h3>💵 Divisas, Materias Primas y Monedas Comparables</h3>{html_fx}
  <h3>🏦 Tasas de Interés: Chile y EE. UU.</h3>{html_tasas}
  <h3>📅 Evolución Mensual de Tasas</h3>{html_tasas_m}
  <h3>🌎 Principales Bolsas y Renta Fija Internacional</h3>{html_bm}
</div>
<div id="t2" class="pane"><div class="note">{txt_d}</div><h3>Determinantes del Día</h3>{html_d_det}<h3>Últimos 20 Días Hábiles (Real UF %)</h3>{html_d}</div>
<div id="t3" class="pane"><div class="note">{txt_m}</div><h3>Determinantes MTD</h3>{html_m_det}<h3>Historial Mensual (Real UF %)</h3>{html_m}</div>
<div id="t4" class="pane"><div class="note">{txt_a}</div><h3>Determinantes YTD</h3>{html_a_det}<h3>Desglose Mensual del Año (Real UF %)</h3>{html_a}</div>
<script>
function openTab(ev, id){{
  document.querySelectorAll('.pane').forEach(p=>p.classList.remove('active'));
  document.querySelectorAll('.tabs button').forEach(b=>b.classList.remove('active'));
  document.getElementById(id).classList.add('active');
  ev.currentTarget.classList.add('active');
}}
</script></body></html>"""
    return doc.encode("utf-8")


# ==============================================================================
# ENCABEZADO
# ==============================================================================
mf_bundle_global = load_all_data(refrescar=False)
tablas_mkt_global = sp_data.construir_tablas_mercado(mf_bundle_global)

col_t, col_sh, col_b = st.columns([3.7, 1.35, 1.05])
with col_t:
    st.title("📊 Monitor Macro & Multifondos")
    st.caption(
        f"Hora actual (Chile): {datetime.now(TZ_CL).strftime('%d-%m-%Y %H:%M:%S')} · "
        "Criterios homogéneos en toda la app: Δ Día (vs. cierre hábil previo), Δ MTD (mes a la fecha) y Δ YTD (año a la fecha)"
    )
with col_sh:
    st.write("")
    with st.popover("📤 Exportar / Compartir", width="stretch"):
        st.markdown("**Descargar corte interactivo completo para enviar por correo:**")
        html_bytes = generar_reporte_html(tablas_mkt_global, mf_bundle_global)
        st.download_button(
            "📥 Descargar Reporte .HTML (4 pestañas)",
            data=html_bytes,
            file_name=f"Monitor_Mercados_SP_{datetime.now(TZ_CL).strftime('%Y%m%d_%H%M')}.html",
            mime="text/html",
            type="primary",
            width="stretch",
        )
        st.caption("Adjunta ese archivo `.html` en Outlook: abre con doble clic en cualquier navegador.")
with col_b:
    st.write("")
    if st.button("🔄 UPDATE", type="primary", width="stretch"):
        st.cache_data.clear()
        load_all_data(refrescar=True)
        st.rerun()

tab_mkt, tab_dia, tab_mes, tab_anual = st.tabs(
    [
        "⚡ Monitor de Mercados",
        "📅 Multifondos: Diario",
        "📆 Multifondos: Mensual (MTD)",
        "📈 Multifondos: Anual (YTD)",
    ]
)

# ==============================================================================
# TAB 1: MONITOR DE MERCADOS (100% CONSISTENTE: DÍA, MTD Y YTD)
# ==============================================================================
with tab_mkt:
    c1, c2, c3 = st.columns([1.2, 1.4, 2.4])
    interval = c1.selectbox("Intervalo gráfico USD/CLP", ["1m", "5m", "15m"], index=1)
    view_mode = c2.selectbox("Ventana gráfico USD/CLP", ["Última sesión", "Últimos 5 días"], index=0)
    with c3:
        st.write("")
        auto_refresh = st.toggle("⏱️ Auto-actualizar cada 5 min durante el día", value=True)
    only_last_day = view_mode == "Última sesión"

    @st.fragment(run_every="5m" if auto_refresh else None)
    def _panel_mercados_vivo():
        with st.spinner("Actualizando mercados y tasas..."):
            mf_live = load_all_data(refrescar=False)
            tb_live = sp_data.construir_tablas_mercado(mf_live)
            df_clp_intra = fetch_usdclp_intraday(interval, only_last_day)

        st.caption(
            f"🟢 Última actualización: **{datetime.now(TZ_CL).strftime('%H:%M:%S')}** (Chile) · "
            "Todas las tarjetas superiores y tablas comparten exactamente la misma base de cierre diario, MTD y YTD."
        )

        # 1. Tarjetas superiores rápidas (100% idénticas a las filas de las tablas inferiores)
        if tb_live.get("obsoletas"):
            st.warning(
                "⚠️ Algunas series no se pudieron actualizar hoy (fuente no disponible desde esta red): "
                + "; ".join(tb_live["obsoletas"])
            )
        k_cols = st.columns(7)
        for col, item in zip(k_cols, tb_live["kpis"]):
            m = item["m"]
            if m:
                col.metric(
                    item["label"],
                    item["fmt"].format(m["ultimo"]),
                    f"{m['d_dia']:+.2f}%",
                    delta_color="inverse" if item["invert"] else "normal",
                )
            else:
                col.metric(item["label"], "N/D")

        st.divider()

        # 2. Divisas y Materias Primas (Tabla Día / MTD / YTD + Gráfico USD/CLP)
        st.subheader("💵 Tipo de Cambio, Materias Primas y Monedas Comparables")
        col_fx_tbl, col_fx_ch = st.columns([1.6, 1.2])
        with col_fx_tbl:
            df_fx = tb_live["tabla_fx"]
            if not df_fx.empty:
                cols_v = ["Δ Día", "Δ MTD", "Δ YTD"]
                st.dataframe(
                    df_fx.style.format({"Último": "{:,.2f}", **{c: "{:+.2f}%" for c in cols_v}}).map(
                        _color_signed, subset=cols_v
                    ),
                    width="stretch",
                    hide_index=True,
                    height=385,
                )
        with col_fx_ch:
            st.plotly_chart(
                make_usdclp_chart(df_clp_intra, interval, height=385),
                width="stretch",
                theme=None,
            )

        st.divider()

        # 3. Tasas de Interés Chile y EE.UU. (Día / MTD / YTD en pb + Cierre Mensual)
        st.subheader("🏦 Tasas de Interés: Chile y EE. UU.")
        st.caption(
            "💡 **Guía rápida:** `100 pb` (puntos base) = `1,00%`. "
            "`Δ MTD` mide el cambio frente al cierre del mes anterior y `Δ YTD` frente al cierre de diciembre del año anterior."
        )

        df_tasas = tb_live["tabla_tasas"]
        if not df_tasas.empty:
            cols_pb = ["Δ Día (pb)", "Δ MTD (pb)", "Δ YTD (pb)"]
            st.dataframe(
                df_tasas.style.format({c: lambda x: f"{x:+.0f} pb" if pd.notna(x) else "—" for c in cols_pb}).map(
                    _color_rate_pb, subset=cols_pb
                ),
                width="stretch",
                hide_index=True,
                height=490,
            )

        st.markdown("**📅 Evolución Mensual de Tasas — Cierre de Cada Mes (Últimos Meses, `%`)**")
        tm_df = tb_live["tabla_tasas_mensual"]
        if not tm_df.empty:
            cols_num_m = [c for c in tm_df.columns if c != "Mes"]
            st.dataframe(
                tm_df.style.format({c: lambda x: f"{x:.2f}%" if pd.notna(x) else "—" for c in cols_num_m}),
                width="stretch",
                hide_index=True,
                height=390,
            )

        st.divider()

        # 4. Bolsas Mundiales, Renta Fija Internacional y Volatilidad (Día / MTD / YTD)
        st.subheader("🌎 Principales Bolsas, Renta Fija Internacional y Volatilidad")
        df_bm = tb_live["tabla_benchmarks"]
        if not df_bm.empty:
            cols_bm = ["Δ Día", "Δ MTD", "Δ YTD"]
            st.dataframe(
                df_bm.style.format({"Último": "{:,.2f}", **{c: "{:+.2f}%" for c in cols_bm}}).map(
                    _color_signed, subset=cols_bm
                ),
                width="stretch",
                hide_index=True,
                height=560,
            )

    _panel_mercados_vivo()

mf_bundle = mf_bundle_global

# ==============================================================================
# TAB 2: MULTIFONDOS — DIARIO (CON DETERMINANTES DE LA JORNADA)
# ==============================================================================
with tab_dia:
    dias_hab = mf_bundle["dias_habiles"]
    if len(dias_hab) < 2:
        st.warning("No se pudieron obtener los Valores Cuota públicos desde la SP.")
    else:
        fecha_sel = st.selectbox(
            "Seleccionar día hábil publicado por la SP",
            options=list(dias_hab[1:])[::-1],
            index=0,
            format_func=lambda d: d.strftime("%d-%m-%Y"),
        )
        res_d = sp_data.resumen_dia(fecha_sel, mf_bundle)
        if res_d:
            mc = st.columns(5)
            for i, f in enumerate(FONDOS):
                mc[i].metric(
                    f"Fondo {f} (Día Real UF)",
                    f"{res_d['r_uf'].get(f, 0.0):+.2f}%",
                    f"Nominal: {res_d['r_nom'].get(f, 0.0):+.2f}%",
                )

            st.info(res_d["texto"])

            st.subheader(f"🔎 Determinantes de la Variación del Día ({res_d['f1']:%d-%m-%Y} vs. {res_d['f0']:%d-%m-%Y})")
            st.caption(
                "Nota: Según norma de valoración SP, los activos internacionales inciden en el Valor Cuota del día **T** "
                "con su cierre **T−1**, mientras que el Dólar Observado, UF, IPSA y tasas locales inciden en **T**."
            )
            render_determinantes_tablas(res_d["det_bolsas"], res_d["det_rf"], f"Var. Jornada ({res_d['f1']:%d-%m})")

            st.divider()
            st.subheader("📋 Historial Día a Día — Últimos 20 Días Hábiles (Rentabilidad Real en UF, `%`)")
            ult20 = mf_bundle["ret_uf_diario"].tail(20).iloc[::-1].copy()
            ult20.index = ult20.index.strftime("%d-%m-%Y")
            ult20 = ult20.rename(columns={f: f"Fondo {f}" for f in FONDOS}).reset_index().rename(
                columns={"fecha": "Fecha", "index": "Fecha"}
            )
            cols_f = [f"Fondo {f}" for f in FONDOS]
            st.dataframe(
                ult20.style.format({c: "{:+.2f}%" for c in cols_f}).map(_color_signed, subset=cols_f),
                width="stretch",
                hide_index=True,
                height=500,
            )


# ==============================================================================
# TAB 3: MULTIFONDOS — MENSUAL (MTD + DETERMINANTES BOLSAS Y RENTA FIJA)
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
            "Seleccionar período mensual (por defecto: MTD mes en curso)",
            options=meses_disp,
            index=0,
            format_func=lambda p: f"MTD — {sp_data.nombre_mes(p)} (Mes a la fecha)"
            if sp_data._fechas_mes(p, dias_hab)[2]
            else f"{sp_data.nombre_mes(p)} (Mes cerrado)",
        )
        res_m = sp_data.resumen_mes(per_sel, mf_bundle)
        if res_m:
            etq_card = "MTD UF" if res_m["es_mtd"] else "Mes UF"
            mc = st.columns(5)
            for i, f in enumerate(FONDOS):
                mc[i].metric(
                    f"Fondo {f} ({etq_card})",
                    f"{res_m['r_uf'].get(f, 0.0):+.2f}%",
                    f"Nominal: {res_m['r_nom'].get(f, 0.0):+.2f}%",
                )

            st.info(res_m["texto"])

            tit_m = (
                f"🔎 Determinantes MTD ({res_m['f0']:%d-%m-%Y} → {res_m['f1']:%d-%m-%Y})"
                if res_m["es_mtd"]
                else f"🔎 Determinantes del Mes {sp_data.nombre_mes(per_sel)} ({res_m['f0']:%d-%m-%Y} → {res_m['f1']:%d-%m-%Y})"
            )
            st.subheader(tit_m)
            if res_m["es_mtd"]:
                st.caption(
                    f"Muestra tanto la variación **MTD al corte del último Valor Cuota ({res_m['f1']:%d-%m})** como "
                    "la variación **`Δ MTD Mercado Hoy`** (idéntica a la columna `Δ MTD` del Monitor de Mercados)."
                )
            lbl_col_m = f"Var. MTD (al {res_m['f1']:%d-%m})" if res_m["es_mtd"] else f"Var. {sp_data.nombre_mes(per_sel)}"
            render_determinantes_tablas(res_m["det_bolsas"], res_m["det_rf"], lbl_col_m)

            st.divider()
            st.subheader("📋 Rentabilidad Mensual Real UF (%) — Historial Reciente")
            tb12 = res_m["tabla_12m"].iloc[::-1].reset_index(drop=True)
            cols_f = [f"Fondo {f}" for f in FONDOS]
            st.dataframe(
                tb12.style.format({c: "{:+.2f}%" for c in cols_f}).map(_color_signed, subset=cols_f),
                width="stretch",
                hide_index=True,
                height=450,
            )


# ==============================================================================
# TAB 4: MULTIFONDOS — ANUAL (YTD + DETERMINANTES BOLSAS Y RENTA FIJA)
# ==============================================================================
with tab_anual:
    modo_anual = st.selectbox(
        "Seleccionar período anual (por defecto: YTD año a la fecha)",
        options=["YTD", "2025"],
        format_func=lambda m: {
            "YTD": "YTD — Año en curso a la fecha (2026)",
            "2025": "Año calendario 2025 (Cerrado)",
        }[m],
    )
    res_a = sp_data.resumen_anual(modo_anual, mf_bundle)
    if not res_a:
        st.warning("Datos insuficientes para vista anual.")
    else:
        etq_a = "YTD UF" if res_a["es_ytd"] else "Anual UF"
        ac = st.columns(5)
        for i, f in enumerate(FONDOS):
            ac[i].metric(
                f"Fondo {f} ({etq_a})",
                f"{res_a['r_uf'].get(f, 0.0):+.2f}%",
                f"Nominal: {res_a['r_nom'].get(f, 0.0):+.2f}%",
            )

        st.info(res_a["texto"])

        tit_a = (
            f"🔎 Determinantes YTD ({res_a['f_inicio']:%d-%m-%Y} → {res_a['f_fin']:%d-%m-%Y})"
            if res_a["es_ytd"]
            else f"🔎 Determinantes del Año ({res_a['f_inicio']:%d-%m-%Y} → {res_a['f_fin']:%d-%m-%Y})"
        )
        st.subheader(tit_a)
        if res_a["es_ytd"]:
            st.caption(
                f"Muestra tanto la variación **YTD al corte del último Valor Cuota ({res_a['f_fin']:%d-%m})** como "
                "la variación **`Δ YTD Mercado Hoy`** (idéntica a la columna `Δ YTD` del Monitor de Mercados)."
            )
        lbl_col_a = f"Var. YTD (al {res_a['f_fin']:%d-%m})" if res_a["es_ytd"] else "Var. Anual"
        render_determinantes_tablas(res_a["det_bolsas"], res_a["det_rf"], lbl_col_a)

        st.divider()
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
            st.markdown("**📋 Desglose Mensual Real UF (%) en el Año**")
            tbm = res_a["tabla_meses"]
            cols_f = [f"Fondo {f}" for f in FONDOS]
            st.dataframe(
                tbm.style.format({c: "{:+.2f}%" for c in cols_f}).map(_color_signed, subset=cols_f),
                width="stretch",
                hide_index=True,
                height=420,
            )

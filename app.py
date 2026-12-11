"""Monitor de mercados, multifondos y contexto macroeconómico."""
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
import yfinance as yf

import sp_data
from reporting import build_html_report, csv_bytes

st.set_page_config(page_title="Monitor Mercados | Chile & Global", page_icon="📊", layout="wide")
TZ_CL = ZoneInfo("America/Santiago")
FONDOS = sp_data.FONDOS
COLORES_FONDOS = {"A": "#ef4444", "B": "#f97316", "C": "#eab308", "D": "#22c55e", "E": "#38bdf8"}
TABS = ["Monitor de mercados", "Multifondos: diario", "Multifondos: mensual", "Multifondos: anual", "Noticias y expectativas", "Comparar AFP"]


@st.cache_data(ttl=300, show_spinner=False)
def load_all_data(_refrescar: bool = False) -> dict:
    # El argumento de refresco no cambia la clave: un clic descarga una vez.
    return sp_data.cargar_datos_multifondos(refrescar=_refrescar)


@st.cache_data(ttl=300, show_spinner=False)
def fetch_usdclp_intraday(interval="5m", only_last_day=True):
    try:
        raw = yf.Ticker("CLP=X").history(period="5d", interval=interval)
        if raw is None or raw.empty:
            return pd.DataFrame()
        frame = raw[["Close"]].dropna().copy()
        # Yahoo normalmente entrega una zona; si no lo hace, no inventamos una.
        if frame.index.tz is None:
            return pd.DataFrame()
        frame.index = frame.index.tz_convert(TZ_CL)
        frame = frame[~frame.index.duplicated(keep="last")].sort_index()
        if only_last_day and not frame.empty:
            frame = frame.loc[frame.index.date == frame.index[-1].date()]
        return frame
    except Exception:
        return pd.DataFrame()


def color_signed(value):
    if isinstance(value, (int, float, np.floating)) and np.isfinite(value):
        return "color: #15803d; font-weight:600" if value > 0 else ("color:#dc2626; font-weight:600" if value < 0 else "")
    return ""


def pct(value):
    return f"{value:+.2f}%" if value is not None and pd.notna(value) and np.isfinite(value) else "N/D"


def stamp(value):
    if value is None:
        return "N/D"
    try:
        parsed = pd.Timestamp(value)
        if parsed.tzinfo:
            parsed = parsed.tz_convert(TZ_CL)
            return parsed.strftime("%d-%m-%Y %H:%M %Z")
        return parsed.strftime("%d-%m-%Y")
    except (TypeError, ValueError):
        return str(value)


def display_table(frame, pct_columns=(), pb_columns=(), height="auto"):
    if frame is None or frame.empty:
        st.info("Sin datos disponibles para esta selección.")
        return
    frame = frame.drop(columns=[c for c in frame if str(c).startswith("_")])
    formats = {c: "{:+.2f}%" for c in pct_columns if c in frame}
    formats.update({c: "{:+.1f} pb" for c in pb_columns if c in frame})
    if "Último" in frame:
        formats["Último"] = "{:,.2f}"
    styled = frame.style.format(formats, na_rep="N/D")
    colored = [c for c in pct_columns if c in frame]
    if colored:
        styled = styled.map(color_signed, subset=colored)
    st.dataframe(styled, hide_index=True, width="stretch", height=height)


def quality_panel(bundle, cutoff):
    quality = sp_data.construir_calidad_datos(bundle, cutoff)
    errors = bundle.get("source_errors", [])
    if errors:
        st.warning(f"{len(errors)} series o fuentes no pudieron actualizarse en la última carga. Las observaciones disponibles conservan su fecha; consulta el detalle de calidad.")
    with st.expander("Calidad, fuentes y fecha de cada dato"):
        st.caption(f"Consulta de datos: {stamp(bundle.get('fetched_at'))} · Corte del análisis: {cutoff:%d-%m-%Y}. Una consulta reciente no significa que todas las observaciones sean recientes.")
        st.dataframe(quality, hide_index=True, width="stretch")
        if errors:
            st.dataframe(pd.DataFrame(errors).rename(columns={"source": "Fuente", "series": "Serie", "error": "Detalle"}), hide_index=True, width="stretch")
        st.caption("N/D: dato o base de comparación insuficiente. Proxy: aproximación identificada, que puede comportarse de manera distinta del índice oficial. El corte filtra las observaciones disponibles hoy; no reconstruye versiones históricas de datos revisados.")
    return quality


def export_view(name, sections, metadata):
    with st.popover("Exportar esta vista"):
        st.caption("El archivo conserva este período, las fechas de los datos y las fuentes incluidas en pantalla.")
        st.download_button("Descargar informe HTML", build_html_report("Monitor Mercados · " + name, sections, metadata),
                           file_name=f"monitor_{name.lower().replace(' ', '_')}_{metadata.get('Corte', 'actual')}.html",
                           mime="text/html", key=f"export_{name}", on_click="ignore", width="stretch")


def metadata(bundle, cutoff, **extra):
    return {"Corte": str(cutoff), "Consulta de datos": stamp(bundle.get("fetched_at")),
            "Zona horaria": "America/Santiago", **extra}


def get_bundle(cutoff):
    with st.spinner("Cargando valores cuota y referencias de mercado..."):
        raw = load_all_data(st.session_state.pop("refresh_market", False))
    return sp_data.cortar_bundle(raw, cutoff)


def market_body(cutoff, intraday, interval, only_last_day):
    bundle = get_bundle(cutoff)
    tables = sp_data.construir_tablas_mercado(bundle, cutoff)
    st.caption(f"Corte: {cutoff:%d-%m-%Y} · Consulta: {stamp(bundle.get('fetched_at'))}. Los cierres y las variaciones diarios comparten la misma serie en tarjetas y tablas.")
    columns = st.columns(7)
    for col, item in zip(columns, tables.get("kpis", [])):
        values = item.get("m", {})
        with col:
            if values:
                st.metric(item["label"], item["fmt"].format(values["ultimo"]),
                          pct(values.get("d_dia")) if pd.notna(values.get("d_dia")) else None,
                          delta_color="inverse" if item.get("invert") else "normal")
                st.caption(stamp(values.get("fecha")) + " · " + str(item.get("status", "")))
            else:
                st.metric(item["label"], "N/D")
    quality = quality_panel(bundle, cutoff)
    pct_cols = ["Δ Día", "Δ MTD", "Δ YTD"]
    st.subheader("Divisas y materias primas")
    display_table(tables["tabla_fx"], pct_columns=pct_cols)
    if intraday:
        if cutoff == datetime.now(TZ_CL).date():
            prices = fetch_usdclp_intraday(interval, only_last_day)
            if prices.empty:
                st.info("El proveedor no entregó cotizaciones intradía válidas. Las tablas de cierre siguen disponibles.")
            else:
                fig = go.Figure(go.Scatter(x=prices.index, y=prices["Close"], name="USD/CLP", mode="lines"))
                fig.update_layout(title="USD/CLP intradía", yaxis_title="CLP por USD", height=330, hovermode="x unified")
                st.plotly_chart(fig, width="stretch")
                st.caption(f"Fuente: Yahoo Finance, CLP=X · Última vela: {stamp(prices.index[-1])}. Las variaciones de las tablas usan cierres diarios y no esta vela.")
        else:
            st.info("El gráfico intradía está disponible para el corte de hoy. Para fechas pasadas se muestran los cierres de las tablas.")
    st.subheader("Tasas de interés")
    st.caption("100 puntos base (pb) = 1 punto porcentual. MTD compara con el cierre del mes anterior; YTD, con el cierre de diciembre anterior. Sin una base válida, se muestra N/D.")
    display_table(tables["tabla_tasas"], pb_columns=["Δ Día (pb)", "Δ MTD (pb)", "Δ YTD (pb)"])
    with st.expander("Evolución mensual de las tasas"):
        display_table(tables["tabla_tasas_mensual"])
        st.caption("Niveles de tasas en %. Cada mes usa la última observación disponible; el período del corte puede estar incompleto.")
    st.subheader("Bolsas, renta fija internacional y volatilidad")
    display_table(tables["tabla_benchmarks"], pct_columns=pct_cols)
    sections = [{"title": title, "table": tables[key].rename(columns={"Δ Día": "Δ Día (%)", "Δ MTD": "Δ MTD (%)", "Δ YTD": "Δ YTD (%)"}),
                 "text": "Los niveles de tasas por mes se expresan en %. Las variaciones de tasas se expresan en puntos base; las variaciones de precios, en %."} for title, key in [
        ("Divisas y materias primas", "tabla_fx"), ("Tasas de interés", "tabla_tasas"),
        ("Tasas por mes", "tabla_tasas_mensual"), ("Referencias globales", "tabla_benchmarks")]]
    sections.append({"title": "Calidad y fuentes", "table": quality})
    export_view("Mercados", sections, metadata(bundle, cutoff))


def render_market(cutoff):
    controls = st.columns([1.5, 1, 1.2, 1.4])
    intraday = controls[0].toggle("Mostrar USD/CLP intradía", value=False)
    interval = controls[1].selectbox("Intervalo", ["1m", "5m", "15m"], index=1, disabled=not intraday)
    window = controls[2].selectbox("Ventana", ["Última sesión", "Últimos 5 días"], disabled=not intraday)
    auto = controls[3].toggle("Actualizar cada 5 minutos", value=False, disabled=cutoff < datetime.now(TZ_CL).date())

    @st.fragment(run_every="5m" if auto and cutoff == datetime.now(TZ_CL).date() else None)
    def panel():
        market_body(cutoff, intraday, interval, window == "Última sesión")

    panel()


def render_fund_results(result, label):
    for col, fund in zip(st.columns(5), FONDOS):
        real = result.get("r_uf", {}).get(fund)
        nominal = result.get("r_nom", {}).get(fund)
        col.metric(f"Fondo {fund} · {label}", pct(real), f"Nominal: {pct(nominal)}", delta_color="off")
    st.info(result["texto"])
    st.subheader("Lectura de cada fondo")
    for reading in result.get("lectura_fondos", []):
        with st.expander(f"Fondo {reading['fondo']} · {reading['resultado']}"):
            st.write(reading["lectura"])
    st.caption("Las referencias de mercado ayudan a contextualizar. Para atribuir aportes exactos a la rentabilidad se requieren las posiciones, duración y coberturas de cada AFP.")
    with st.expander("Metodología del agregado de multifondos"):
        st.write(result.get("metodologia", getattr(sp_data, "METODOLOGIA_AGREGADO", "")))


def render_drivers(result, first, last):
    st.subheader(f"Referencias del período: {first:%d-%m-%Y} a {last:%d-%m-%Y}")
    st.caption("Las referencias parten de los mismos cierres de los fondos. Cada fila muestra sus fechas efectivas: las series externas usan T−1 como referencia orientativa y, si no hay una observación nueva, la variación queda como N/D. No son aportes medidos en las carteras.")
    left, right = st.columns(2)
    with left:
        st.markdown("**Bolsas, divisas y materias primas**")
        display_table(result.get("det_bolsas"))
    with right:
        st.markdown("**Renta fija**")
        display_table(result.get("det_rf"))


def fund_sections(result, history, quality):
    funds = pd.DataFrame([{"Fondo": f, "Real UF (%)": result.get("r_uf", {}).get(f),
                           "Nominal (%)": result.get("r_nom", {}).get(f)} for f in FONDOS])
    readings = pd.DataFrame([{"Fondo": r["fondo"], "Resultado": r["resultado"], "Lectura": r["lectura"]}
                             for r in result.get("lectura_fondos", [])])
    return [{"title": "Rentabilidades del período", "text": result["texto"], "table": funds},
            {"title": "Lectura por fondo", "table": readings},
            {"title": "Referencias de bolsas y divisas", "table": result.get("det_bolsas")},
            {"title": "Referencias de renta fija", "table": result.get("det_rf")},
            {"title": "Historial seleccionado", "table": history.rename(columns={f"Fondo {f}": f"Fondo {f} · real UF (%)" for f in FONDOS})},
            {"title": "Calidad y fuentes", "table": quality},
            {"title": "Metodología", "text": result.get("metodologia", "")}]


def render_funds(cutoff, mode):
    bundle = get_bundle(cutoff)
    days = pd.DatetimeIndex(bundle.get("dias_habiles", []))
    if len(days) < 2:
        st.warning("No hay suficientes valores cuota publicados para este corte.")
        quality_panel(bundle, cutoff)
        return
    if mode == "diario":
        default_day = sp_data.ultimo_dia_comparable(bundle)
        options = list(days[1:])[::-1]
        default_index = options.index(default_day) if default_day in options else 0
        selected = st.selectbox("Día publicado por la Superintendencia de Pensiones", options, index=default_index, format_func=lambda d: d.strftime("%d-%m-%Y"), key="fund_day")
        result = sp_data.resumen_dia(selected, sp_data.cortar_bundle(bundle, selected))
        history = bundle["ret_uf_diario"].loc[:selected].tail(20).iloc[::-1].copy()
        history.index = history.index.strftime("%d-%m-%Y")
        history = history.rename(columns={f: f"Fondo {f}" for f in FONDOS}).reset_index().rename(columns={"fecha": "Fecha", "index": "Fecha"})
        label = "Día real UF"
        title = "Últimos 20 días publicados hasta la fecha seleccionada"
    elif mode == "mensual":
        months = sorted(set(days.strftime("%Y%m")), reverse=True)
        selected = st.selectbox("Mes del análisis", months, format_func=sp_data.nombre_mes, key="fund_month")
        result = sp_data.resumen_mes(selected, bundle, cutoff)
        history = result["tabla_12m"].iloc[::-1] if result else pd.DataFrame()
        label = "MTD real UF" if result and result["es_mtd"] else "Mes real UF"
        title = "Historial mensual hasta el mes seleccionado"
    else:
        years = [str(y) for y in sorted(set(days.year), reverse=True) if y != cutoff.year]
        selected = st.selectbox("Año del análisis", ["YTD"] + years,
                                format_func=lambda value: f"{cutoff.year} · año a la fecha" if value == "YTD" else value, key="fund_year")
        result = sp_data.resumen_anual(selected, bundle, cutoff)
        history = result["tabla_meses"] if result else pd.DataFrame()
        label = "YTD real UF" if result and result["es_ytd"] else "Año real UF"
        title = "Desglose mensual del año seleccionado"
    if not result:
        st.warning("Falta un cierre inicial comparable o cobertura suficiente para calcular este período. Selecciona otro período o consulta el estado de las fuentes.")
        quality_panel(bundle, cutoff)
        return
    first = result.get("f0", result.get("f_inicio"))
    last = result.get("f1", result.get("f_fin"))
    st.caption(f"Cierres efectivos: {first:%d-%m-%Y} → {last:%d-%m-%Y} · Corte solicitado: {cutoff:%d-%m-%Y} · Consulta: {stamp(bundle.get('fetched_at'))}")
    if result.get("estado_periodo") == "Parcial":
        st.warning("La fuente no cubre el cierre de este período. Se muestra únicamente el tramo disponible.")
    pending = ""
    if mode == "diario":
        latest = days[-1]
    else:
        period_format = "%Y%m" if mode == "mensual" else "%Y"
        candidates = days[days.strftime(period_format) == last.strftime(period_format)]
        latest = candidates[-1] if len(candidates) else last
    latest_complete = sp_data.ultimo_dia_comparable(bundle)
    if latest > last and (mode != "diario" or last == latest_complete):
        coverage = bundle.get("cobertura_afps", pd.DataFrame())
        detail = ""
        if latest in coverage.index:
            counts = coverage.loc[latest].dropna()
            if not counts.empty:
                detail = " Cobertura para el cálculo: " + ", ".join(f"{f} {v:.0f}%" for f, v in counts.items()) + "."
        pending = (f"La SP ya tiene datos al {latest:%d-%m-%Y}, pero no permiten calcular todos los fondos. "
                   f"Se muestra el último cierre comparable del tramo ({last:%d-%m-%Y})." + detail)
        st.info(pending)
    elif not any(pd.notna(v) for v in result["r_nom"].values()):
        pending = "No hay cobertura suficiente para calcular rentabilidades en estos cierres. Las referencias de mercado se muestran solo como contexto."
        st.info(pending)
    elif not any(pd.notna(v) for v in result["r_uf"].values()):
        pending = "El retorno nominal está disponible, pero los datos del tramo no permiten calcular el retorno real en UF."
        st.info(pending)
    render_fund_results(result, label)
    render_drivers(result, first, last)
    if mode == "anual":
        index = result["indice_uf_100"]
        fig = go.Figure()
        for fund in FONDOS:
            if fund in index:
                fig.add_trace(go.Scatter(x=index.index, y=index[fund], name=f"Fondo {fund}",
                                        mode="lines", connectgaps=False, line=dict(color=COLORES_FONDOS[fund])))
        fig.add_hline(y=100, line_dash="dot")
        fig.update_layout(title=f"Rentabilidad real acumulada · base 100 al {first:%d-%m-%Y}",
                          height=390, hovermode="x unified", yaxis_title="Índice en UF", legend_orientation="h")
        st.plotly_chart(fig, width="stretch")
        st.caption("Los faltantes interrumpen el acumulado. El nivel final y las tarjetas utilizan la misma composición de rentabilidades.")
    st.subheader(title)
    display_table(history, pct_columns=[f"Fondo {f}" for f in FONDOS])
    quality = quality_panel(bundle, last.date())
    export_view("Multifondos " + mode, fund_sections(result, history, quality),
                metadata(bundle, cutoff, Período=str(selected), Inicio=str(first.date()), Fin=str(last.date()), **({"Estado de los datos SP": pending} if pending else {})))
    export_history = history.rename(columns={f"Fondo {f}": f"Fondo {f} · real UF (%)" for f in FONDOS})
    st.download_button("Descargar tabla de rentabilidades (CSV)", csv_bytes(export_history), f"multifondos_{mode}_{last:%Y%m%d}.csv", "text/csv", on_click="ignore", key=f"csv_{mode}")


def render_afps(cutoff):
    bundle = get_bundle(cutoff)
    st.subheader("Comparar AFP en un mismo fondo y período")
    fund = st.selectbox("Fondo", list(FONDOS), key="compare_fund")
    days = pd.DatetimeIndex(bundle.get("dias_habiles", []))
    if len(days) < 2:
        st.warning("No hay suficientes fechas publicadas para realizar una comparación.")
        quality_panel(bundle, cutoff)
        return
    recent = max(0, len(days) - 22)
    first, last = st.select_slider("Cierres del período", options=list(days), value=(days[recent], days[-1]),
                                  format_func=lambda d: d.strftime("%d-%m-%Y"), key="compare_range")
    if first == last:
        st.info("Selecciona dos cierres diferentes.")
        return
    frame = sp_data.comparar_afps(bundle, fund, first, last)
    st.caption("Rentabilidad del valor cuota por AFP, nominal y ajustada por UF entre los mismos cierres. No incluye comisiones personales. Un cierre faltante queda como N/D.")
    display_table(frame, pct_columns=["Nominal (%)", "Real UF (%)"])
    available = frame.dropna(subset=["Real UF (%)"]) if not frame.empty else frame
    if not available.empty:
        fig = go.Figure(go.Bar(x=available["AFP"], y=available["Real UF (%)"], marker_color=COLORES_FONDOS[fund]))
        fig.update_layout(title=f"Fondo {fund} · retorno real UF", yaxis_title="Rentabilidad (%)", height=350)
        st.plotly_chart(fig, width="stretch")
    quality = quality_panel(bundle, last.date())
    sections = [{"title": f"Fondo {fund} por AFP", "table": frame,
                 "text": "Mismos cierres para todas las AFP. El valor cuota no incorpora las comisiones personales del afiliado."},
                {"title": "Calidad y fuentes", "table": quality}]
    export_view("Comparación AFP", sections, metadata(bundle, cutoff, Fondo=fund, Inicio=str(first.date()), Fin=str(last.date())))
    st.download_button("Descargar comparación (CSV)", csv_bytes(frame), f"comparacion_afp_{fund}_{last:%Y%m%d}.csv", "text/csv", key="csv_afp", on_click="ignore")


def refresh_all():
    load_all_data.clear()
    fetch_usdclp_intraday.clear()
    import context_ui
    context_ui.clear_context_cache()
    st.session_state.update(refresh_market=True, refresh_news=True, refresh_expectations=True)


st.title("Monitor Mercados")
st.caption("Chile y mercados globales · Multifondos, noticias y expectativas con fechas y fuentes visibles")
today = datetime.now(TZ_CL).date()
with st.sidebar:
    st.header("Corte del análisis")
    cutoff = st.date_input("Mostrar datos hasta", value=today, max_value=today, key="analysis_cutoff")
    st.caption("Las fechas corresponden a Chile. La agenda muestra próximos eventos desde hoy.")
    st.button("Actualizar fuentes", on_click=refresh_all, type="primary", width="stretch")
    st.caption("Cada sección se carga al abrirla. Una fuente que no responde se informa sin reemplazar datos por ceros.")
    with st.expander("Fuentes principales"):
        st.link_button("Superintendencia de Pensiones", "https://www.spensiones.cl/apps/rentabilidad/getRentabilidad.php")
        st.link_button("Banco Central de Chile", "https://www.bcentral.cl/areas/encuestas-economicas")
        st.link_button("Reserva Federal", "https://www.federalreserve.gov/newsevents.htm")

tabs = st.tabs(TABS, key="main_tabs", on_change="rerun")
for index, tab in enumerate(tabs):
    if not tab.open:
        continue
    with tab:
        try:
            if index == 0:
                render_market(cutoff)
            elif index in (1, 2, 3):
                render_funds(cutoff, {1: "diario", 2: "mensual", 3: "anual"}[index])
            elif index == 4:
                import context_ui
                context_ui.render_context(cutoff)
            else:
                render_afps(cutoff)
        except Exception as exc:
            st.error("Esta sección no pudo completarse con los datos de la consulta. Las demás secciones siguen disponibles.")
            with st.expander("Detalle para diagnóstico"):
                st.code(f"{type(exc).__name__}: {exc}")

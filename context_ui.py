"""Noticias oficiales, expectativas de encuestas y agenda en Streamlit."""
from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd
import plotly.express as px
import streamlit as st

import expectations_data
import news_data
from context_tools import (PROBABILITY_COLUMNS, expectations_at_cutoff, filter_news,
                           local_date, period_bounds, probability_comparison, probabilities_at_cutoff, publication_bound,
                           validate_probability_csv)
from reporting import build_html_report, csv_bytes, safe_url

TZ_CL = ZoneInfo("America/Santiago")


@st.cache_data(ttl=900, show_spinner=False)
def cached_news(_refrescar=False):
    return news_data.load_news_context(refrescar=_refrescar)


@st.cache_data(ttl=3600, show_spinner=False)
def cached_expectations(_refrescar=False):
    return expectations_data.load_expectations(refrescar=_refrescar)


def clear_context_cache():
    cached_news.clear()
    cached_expectations.clear()


def date_label(value, precision=None):
    if not value:
        return "N/D"
    if precision == "month" or len(str(value)) == 7:
        return f"{value} (día no informado)"
    try:
        ts = pd.Timestamp(value)
        if ts.tzinfo and precision != "day":
            return ts.tz_convert(TZ_CL).strftime("%d-%m-%Y %H:%M %Z")
        return ts.strftime("%d-%m-%Y")
    except (ValueError, TypeError):
        return str(value)


def status_table(items):
    rows = []
    state_labels = {"fresh": "Actualizada", "ok": "Actualizada", "cache": "Respaldo guardado",
                    "cached": "Respaldo guardado", "error": "No disponible", "unavailable": "No disponible"}
    for item in items:
        rows.append({
            "Fuente": item.get("source", ""),
            "Estado": state_labels.get(item.get("status"), item.get("status", "N/D")),
            "Última descarga válida": date_label(item.get("last_success_at") or item.get("fetched_at")),
            "Respaldo verificado": date_label(item.get("verified_on"), "day"),
            "Última consulta": date_label(item.get("checked_at")),
            "Detalle": item.get("message") or item.get("error") or "",
            "Enlace": item.get("source_url") or item.get("url") or "",
        })
    return pd.DataFrame(rows)


def render_sources(payload):
    statuses = payload.get("source_status", [])
    failures = [s for s in statuses if s.get("status") in {"error", "unavailable"}
                or (s.get("status") in {"cache", "cached"} and
                    (s.get("stale") or s.get("error") or s.get("fallback_origin") == "bundled_snapshot"
                     or s.get("origin") == "snapshot"))]
    if failures:
        st.warning("La cobertura está parcialmente limitada. Algunas fuentes usan el último respaldo disponible o no respondieron. Revisa las fechas de publicación y el estado de cada fuente.")
    with st.expander("Fuentes y actualización"):
        st.caption("La fecha de consulta indica cuándo se intentó descargar. La fecha de publicación corresponde a la noticia o a la encuesta.")
        st.dataframe(status_table(statuses), hide_index=True, width="stretch",
                     column_config={"Enlace": st.column_config.LinkColumn("Fuente original")})


def export_context(title, sections, metadata, key):
    st.download_button("Descargar esta selección en HTML", build_html_report(title, sections, metadata),
                       file_name=f"monitor_{key}_{metadata.get('Corte', 'actual')}.html", mime="text/html",
                       key=f"export_{key}", on_click="ignore")


def render_news(payload, cutoff):
    st.subheader("Principales noticias de la semana y del mes")
    st.caption(getattr(news_data, "NEWS_SCOPE", "Selección de publicaciones oficiales de Chile y Estados Unidos. La cobertura depende de las fuentes disponibles."))
    col1, col2, col3 = st.columns([1.3, 1, 1])
    period = col1.selectbox("Período de noticias", ["Esta semana", "Este mes", "Últimos 7 días", "Últimos 30 días", "Elegir fechas"], key="news_period")
    country = col2.selectbox("País", ["Todos", "Chile", "Estados Unidos"], key="news_country")
    importance = col3.selectbox("Relevancia", ["Todas", "Alta"], key="news_relevance")
    start, end = period_bounds(period, cutoff)
    if period == "Elegir fechas":
        chosen = st.date_input("Desde / hasta", value=(cutoff.replace(day=1), cutoff), max_value=cutoff, key="news_dates")
        if len(chosen) != 2:
            st.info("Selecciona la fecha de inicio y la fecha de término.")
            return
        start, end = chosen
    articles = filter_news(payload.get("articles", []), start, end, country)
    if importance == "Alta":
        articles = [a for a in articles if a.get("relevance") == "Alta"]
    st.caption(f"{start:%d-%m-%Y} al {end:%d-%m-%Y} · {len(articles)} publicaciones disponibles. Orden: más recientes primero.")
    if not articles:
        st.info("No hay publicaciones verificadas para estos filtros. Puedes ampliar el período o consultar las fuentes.")
    render_sources(payload)
    sections = []
    for article in articles:
        precision = "day" if article.get("time_known") is False else None
        source_line = f"{article.get('source', '')} · {date_label(article.get('published_at'), precision)} · {article.get('country', '')} · {article.get('category', '')}"
        if article.get("fallback_origin") == "bundled_snapshot":
            source_line += f" · Respaldo verificado el {date_label(article.get('verified_on'), 'day')}; consulta en vivo no disponible"
        with st.container(border=True):
            st.markdown(f"### {article.get('title', 'Publicación oficial')}")
            st.caption(source_line)
            if article.get("summary"):
                st.write(article["summary"])
            channels = article.get("channels", [])
            if channels:
                st.caption("Variables a observar: " + " · ".join(channels))
            link = safe_url(article.get("url"))
            if link:
                st.link_button("Leer fuente oficial", link)
        sections.append({"title": article.get("title", ""),
                         "text": source_line + "\n" + article.get("summary", "") + "\nVariables a observar: " + ", ".join(article.get("channels", [])),
                         "links": [{"url": article.get("url"), "label": "Fuente oficial"}]})
    st.caption(getattr(news_data, "CHANNELS_NOTE", "Los canales son mecanismos cualitativos. La reacción del mercado depende de la sorpresa frente a lo esperado y de otros factores concurrentes."))
    sections.append({"title": "Estado de las fuentes", "table": status_table(payload.get("source_status", []))})
    export_context("Monitor Mercados · Noticias seleccionadas", sections,
                   {"Corte": cutoff.isoformat(), "Desde": str(start), "Hasta": str(end), "País": country, "Relevancia": importance}, "noticias")


def expectations_frame(items):
    rows = []
    for item in items:
        change = item.get("change")
        rows.append({
            "Encuesta": item.get("survey"), "Indicador": item.get("indicator"),
            "Horizonte": item.get("horizon"), "Período objetivo": item.get("target_period") or "No especificado",
            "Mediana": item.get("value"), "Unidad": item.get("unit"),
            "Anterior comparable": item.get("previous_value"), "Cambio": change,
            "Unidad cambio": item.get("change_unit", "pp" if "%" in str(item.get("unit", "")) else item.get("unit")),
            "Publicación": date_label(item.get("publication_date"), item.get("publication_precision")),
            "Publicación anterior": date_label(item.get("previous_publication_date")),
            "Fuente": item.get("source_url", ""),
        })
    return pd.DataFrame(rows)


def render_probability_import(cutoff):
    with st.expander("Fed: probabilidades implícitas del mercado"):
        st.write("Las probabilidades de FedWatch se derivan de precios de futuros. Son una medida distinta de una encuesta y de las proyecciones de los miembros de la Fed.")
        st.link_button("Consultar CME FedWatch", "https://www.cmegroup.com/markets/interest-rates/cme-fedwatch-tool.html")
        st.caption("La app no recibe una conexión automática de CME. Puedes cargar capturas propias en CSV, con fecha, hora, fuente y distribución completa para cada reunión.")
        template = ",".join(PROBABILITY_COLUMNS) + "\n"
        st.download_button("Descargar plantilla CSV vacía", template, "plantilla_probabilidades_fed.csv", "text/csv", key="fed_template", on_click="ignore")
        st.caption("meeting_date: YYYY-MM-DD · as_of: fecha y hora ISO con zona · target_lower/target_upper: tasa en % · probability: porcentaje 0–100 · source_url: enlace original. Usa comas para separar columnas y punto decimal.")
        upload = st.file_uploader("Cargar probabilidades con su fecha de consulta", type="csv", key="fed_probabilities")
        if upload is None:
            return
        try:
            frame = validate_probability_csv(upload.getvalue())
            frame = probabilities_at_cutoff(frame, cutoff)
        except (ValueError, UnicodeError, pd.errors.ParserError) as exc:
            st.error(str(exc))
            return
        if frame.empty:
            st.info("No hay capturas con fecha anterior o igual al corte seleccionado.")
            return
        st.caption(f"Se utilizan sólo capturas disponibles hasta el {cutoff:%d-%m-%Y} y anteriores al momento actual.")
        meeting = st.selectbox("Reunión de la Fed", list(frame["meeting_date"].unique()), key="fed_meeting")
        comparison = probability_comparison(frame, meeting)
        captures = sorted(frame.loc[frame["meeting_date"] == meeting, "as_of"].unique())
        st.caption("Datos aportados por el usuario · Captura actual: " + date_label(captures[-1]) + (" · Anterior: " + date_label(captures[-2]) if len(captures) > 1 else " · Sin captura anterior"))
        source_links = []
        for capture in captures[-2:]:
            urls = frame.loc[(frame["meeting_date"] == meeting) & (frame["as_of"] == capture), "source_url"].unique()
            for number, url in enumerate(urls, start=1):
                label = f"Fuente aportada · {date_label(capture)} · {number}"
                st.link_button(label, url)
                source_links.append({"url": url, "label": label})
        st.dataframe(comparison.style.format(precision=2, na_rep="N/D"), hide_index=True, width="stretch")
        chart = comparison.dropna(subset=["Actual (%)"]).copy()
        chart["Rango de tasa"] = chart["Rango desde (%)"].map(lambda x: f"{x:g}") + "–" + chart["Rango hasta (%)"].map(lambda x: f"{x:g}%")
        fig = px.bar(chart, x="Rango de tasa", y="Actual (%)", range_y=[0, 100], labels={"Actual (%)": "Probabilidad (%)"})
        st.plotly_chart(fig, width="stretch")
        export_context("Monitor Mercados · Probabilidades aportadas", [
            {"title": "Capturas de la misma reunión", "table": comparison, "links": source_links,
             "text": "Datos cargados por el usuario. No corresponden a una conexión automática de la app a CME. Una probabilidad omitida no se interpreta como cero."}],
            {"Corte": cutoff.isoformat(), "Reunión": meeting, "Captura actual": captures[-1],
             "Captura anterior": captures[-2] if len(captures) > 1 else "No disponible"}, "probabilidades")


def render_expectations(payload, cutoff):
    st.subheader("Qué espera el mercado")
    st.write("Expectativas de la Encuesta de Expectativas Económicas (EEE) y de la Encuesta de Operadores Financieros (EOF) del Banco Central de Chile.")
    st.caption("Se muestra la mediana de respuestas. “Anterior comparable” exige el mismo período objetivo; una tasa esperada a 12 meses en dos encuestas distintas puede referirse a fechas diferentes.")
    render_sources(payload)
    observations = expectations_at_cutoff(payload, cutoff)
    survey = st.radio("Encuestas", ["Ambas", "EEE", "EOF"], horizontal=True, key="expectations_survey")
    if survey != "Ambas":
        observations = [o for o in observations if o.get("survey") == survey]
    frame = expectations_frame(observations)
    if frame.empty:
        st.info("No hay una edición verificable de las encuestas para este corte. No se reemplazan las expectativas por estimaciones inventadas.")
    else:
        st.dataframe(frame.style.format({c: "{:.2f}" for c in ["Mediana", "Anterior comparable", "Cambio"]}, na_rep="N/D"),
                     hide_index=True, width="stretch", height="auto",
                     column_config={"Fuente": st.column_config.LinkColumn("Fuente oficial")})
        st.caption("pp = puntos porcentuales; 0,25 pp = 25 puntos base. N/D en la comparación indica falta de una edición anterior con objetivo compatible. Una fecha mensual no acredita el día exacto de publicación.")
        st.download_button("Descargar expectativas seleccionadas (CSV)", csv_bytes(frame), "expectativas_seleccionadas.csv", "text/csv", on_click="ignore", key="expectations_csv")
    dispersion = [{"Encuesta": o.get("survey"), "Indicador": o.get("indicator"), "Horizonte": o.get("horizon"),
                   "D1": o.get("p10"), "Mediana": o.get("value"), "D9": o.get("p90"), "Unidad": o.get("unit")}
                  for o in observations if o.get("p10") is not None or o.get("p90") is not None]
    if dispersion:
        with st.expander("Dispersión de respuestas"):
            st.dataframe(pd.DataFrame(dispersion), hide_index=True, width="stretch")
            st.caption("D1 y D9 son deciles de las respuestas de los encuestados. No representan probabilidades de ocurrencia ni intervalos de confianza del resultado futuro.")
    history = payload.get("history", [])
    # Un gráfico requiere al menos dos ediciones para el mismo período objetivo.
    comparable = [o for o in history if o.get("target_comparable") and publication_bound(o) and publication_bound(o) <= cutoff and (survey == "Ambas" or o.get("survey") == survey)]
    if comparable:
        groups = {}
        for o in comparable:
            name = f"{o.get('survey')} · {o.get('indicator')} · {o.get('target_period')} ({o.get('unit')})"
            groups.setdefault(name, []).append(o)
        groups = {k: v for k, v in groups.items() if len({x.get('publication_date') for x in v}) >= 2}
        if groups:
            with st.expander("Cómo cambió una expectativa para el mismo período"):
                chosen = st.selectbox("Serie comparable", sorted(groups), key="expectation_history")
                chart = pd.DataFrame([{"Publicación": x.get("publication_date"), "Mediana": x.get("value")} for x in groups[chosen]]).drop_duplicates().sort_values("Publicación")
                fig = px.line(chart, x="Publicación", y="Mediana", markers=True)
                st.plotly_chart(fig, width="stretch")
    with st.expander("Cómo leer una noticia frente a lo esperado"):
        st.write("Para medir una sorpresa se necesita una expectativa publicada antes del anuncio, para la misma variable, unidad y período. Una encuesta posterior no sirve como consenso previo. Por eso la app no asigna una sorpresa numérica a un titular sin una correspondencia verificable.")
        st.write("El efecto sobre un fondo depende, entre otros factores, de su cartera, duración, exposición cambiaria y cobertura. Una subida de tasas no permite concluir por sí sola qué fondo ganará o perderá.")
        st.link_button("Metodología de la EEE", "https://www.bcentral.cl/areas/encuestas-economicas")
    render_probability_import(cutoff)
    sections = [{"title": "Encuestas seleccionadas", "table": frame,
                 "text": "Mediana de encuestas. Las comparaciones requieren el mismo período objetivo. No constituyen probabilidades implícitas del mercado."},
                {"title": "Estado de las fuentes", "table": status_table(payload.get("source_status", []))}]
    export_context("Monitor Mercados · Expectativas", sections, {"Corte": cutoff.isoformat(), "Encuestas": survey}, "expectativas")


def render_agenda(payload):
    today = datetime.now(TZ_CL).date()
    st.subheader("Próximos eventos")
    st.caption(f"Desde {today:%d-%m-%Y}. Calendario disponible en la última consulta; las fechas pueden cambiar. Una fecha sin hora se muestra sin asignarle una hora ficticia.")
    events = []
    for event in payload.get("events", []):
        value = event.get("event_at") or event.get("event_date")
        day = local_date(value)
        if day and today <= day:
            events.append({"Fecha": date_label(value, "day" if event.get("time_known") is False else None),
                           "Evento": event.get("title"), "País": event.get("country"),
                           "Fuente": event.get("source"), "Enlace": event.get("url"),
                           "Respaldo verificado": date_label(event.get("verified_on"), "day"), "_date": str(value)})
    events.sort(key=lambda x: x["_date"])
    frame = pd.DataFrame(events).drop(columns=["_date"], errors="ignore")
    if frame.empty:
        st.info("No hay eventos próximos verificables en las fuentes disponibles.")
    else:
        st.dataframe(frame, hide_index=True, width="stretch", column_config={"Enlace": st.column_config.LinkColumn("Fuente oficial")})
    render_sources(payload)
    export_context("Monitor Mercados · Agenda", [{"title": "Próximos eventos", "table": frame},
                   {"title": "Estado de las fuentes", "table": status_table(payload.get("source_status", []))}], {"Corte": today.isoformat()}, "agenda")


def render_context(cutoff: date):
    tabs = st.tabs(["Noticias", "Expectativas", "Agenda"], key="context_tabs", on_change="rerun")
    if tabs[1].open:
        with tabs[1]:
            with st.spinner("Consultando encuestas oficiales..."):
                try:
                    payload = cached_expectations(st.session_state.pop("refresh_expectations", False))
                except Exception as exc:
                    st.error("No fue posible cargar las encuestas en esta consulta. El resto de la app sigue disponible.")
                    st.caption(str(exc)[:250])
                    return
            render_expectations(payload, cutoff)
    elif tabs[0].open or tabs[2].open:
        with tabs[0] if tabs[0].open else tabs[2]:
            with st.spinner("Consultando publicaciones y calendario oficiales..."):
                try:
                    payload = cached_news(st.session_state.pop("refresh_news", False))
                except Exception as exc:
                    st.error("No fue posible cargar las publicaciones en esta consulta. El resto de la app sigue disponible.")
                    st.caption(str(exc)[:250])
                    return
            render_news(payload, cutoff) if tabs[0].open else render_agenda(payload)

"""Fechas y validación de datos del panel de contexto; sin descargas ni UI."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from io import StringIO
import math
from zoneinfo import ZoneInfo

import pandas as pd

from reporting import safe_url

TZ_CL = ZoneInfo("America/Santiago")
PROBABILITY_COLUMNS = ["meeting_date", "as_of", "target_lower", "target_upper", "probability", "source_url"]


def local_date(value: object) -> date | None:
    if not value:
        return None
    try:
        parsed = pd.Timestamp(value)
        if pd.isna(parsed):
            return None
        return parsed.tz_convert(TZ_CL).date() if parsed.tzinfo else parsed.date()
    except (TypeError, ValueError):
        return None


def publication_bound(item: dict) -> date | None:
    """Con fecha sólo mensual, usa fin de mes para no anticipar publicación."""
    value = item.get("publication_date")
    if not value:
        return None
    if item.get("publication_precision") == "month" or len(str(value)) == 7:
        try:
            return pd.Period(value, freq="M").end_time.date()
        except (TypeError, ValueError):
            return None
    return local_date(value)


def expectations_at_cutoff(payload: dict, cutoff: date, today: date | None = None) -> list[dict]:
    """Última edición conocida por indicador/horizonte; nunca fecha posterior."""
    today = today or datetime.now(TZ_CL).date()
    items = payload.get("observations", [])
    if cutoff < today:
        items = payload.get("history", []) + items
    allowed = []
    for item in items:
        published = publication_bound(item)
        # En la edición actual una precisión mensual no prueba que estuviera
        # disponible al principio del mes; sólo es válida para la vista de hoy.
        month_current = (cutoff == today and item in payload.get("observations", [])
                         and str(item.get("publication_date", "")) == cutoff.strftime("%Y-%m"))
        if published is None or (published > cutoff and not month_current):
            continue
        allowed.append(item)
    # Escoger una edición completa por cuadro evita revivir horizontes que
    # ya no existen en una edición posterior (p. ej. un año calendario pasado).
    latest_period = {}
    for item in allowed:
        source = item.get("source_id") or (item.get("survey"), item.get("indicator"))
        period = item.get("survey_period") or item.get("publication_date")
        latest_period[source] = max(latest_period.get(source, ""), str(period))
    selected = {}
    for item in allowed:
        source = item.get("source_id") or (item.get("survey"), item.get("indicator"))
        period = str(item.get("survey_period") or item.get("publication_date"))
        if period != latest_period[source]:
            continue
        key = item.get("id") or (source, item.get("horizon"), item.get("target_period"), period)
        selected[key] = item
    return list(selected.values())


def period_bounds(label: str, cutoff: date) -> tuple[date, date]:
    if label == "Esta semana":
        return cutoff - timedelta(days=cutoff.weekday()), cutoff
    if label == "Últimos 7 días":
        return cutoff - timedelta(days=6), cutoff
    if label == "Últimos 30 días":
        return cutoff - timedelta(days=29), cutoff
    return cutoff.replace(day=1), cutoff


def filter_news(articles: list[dict], start: date, end: date, country: str = "Todos") -> list[dict]:
    result = []
    for article in articles:
        day = local_date(article.get("published_at"))
        if day and start <= day <= end and (country == "Todos" or article.get("country") == country):
            result.append(article)
    def publication_order(item):
        ts = pd.Timestamp(item["published_at"])
        return (ts.tz_localize(TZ_CL) if ts.tzinfo is None else ts).tz_convert("UTC").value
    return sorted(result, key=publication_order, reverse=True)


def validate_probability_csv(data: bytes | str, now: datetime | None = None) -> pd.DataFrame:
    """Valida distribuciones aportadas por el usuario; no estima probabilidades."""
    current = pd.Timestamp(now or datetime.now(TZ_CL))
    if current.tzinfo is None:
        raise ValueError("La hora de validación requiere zona horaria.")
    text = data.decode("utf-8-sig") if isinstance(data, bytes) else data
    frame = pd.read_csv(StringIO(text))
    missing = set(PROBABILITY_COLUMNS) - set(frame.columns)
    if missing:
        raise ValueError("Faltan columnas: " + ", ".join(sorted(missing)))
    if frame.empty:
        raise ValueError("El archivo no contiene probabilidades.")
    if len(frame) > 10000:
        raise ValueError("El archivo supera 10.000 filas.")
    frame = frame[PROBABILITY_COLUMNS].copy()
    for col in ("target_lower", "target_upper", "probability"):
        frame[col] = pd.to_numeric(frame[col], errors="raise")
        if not frame[col].map(math.isfinite).all():
            raise ValueError(f"La columna {col} tiene valores vacíos o no finitos.")
    if not frame["probability"].between(0, 100).all():
        raise ValueError("Las probabilidades deben expresarse entre 0 y 100, no como fracción.")
    if (frame["target_upper"] <= frame["target_lower"]).any():
        raise ValueError("El límite superior de cada rango debe superar al inferior.")
    moments, meetings = [], []
    for _, row in frame.iterrows():
        meeting = date.fromisoformat(str(row["meeting_date"]))
        moment = pd.Timestamp(row["as_of"])
        if pd.isna(moment) or moment.tzinfo is None:
            raise ValueError("as_of debe incluir fecha, hora y zona horaria, por ejemplo el sufijo -03:00.")
        if moment > current:
            raise ValueError("La fecha de captura as_of no puede estar en el futuro.")
        if moment.tz_convert("America/New_York").date() > meeting:
            raise ValueError("Una expectativa debe registrarse antes o durante la fecha de su reunión.")
        if not safe_url(row["source_url"]):
            raise ValueError("Cada registro debe incluir una URL web de la fuente.")
        meetings.append(meeting.isoformat())
        moments.append(moment.tz_convert("UTC").isoformat())
    frame["meeting_date"], frame["as_of"] = meetings, moments
    keys = ["meeting_date", "as_of", "target_lower", "target_upper"]
    if frame.duplicated(keys).any():
        raise ValueError("Hay rangos duplicados para una misma reunión y hora de consulta.")
    for _, group in frame.groupby(["meeting_date", "as_of"]):
        if abs(group["probability"].sum() - 100) > 0.1:
            raise ValueError("Las probabilidades de cada reunión y hora deben sumar 100% (tolerancia 0,1 pp).")
        ordered = group.sort_values("target_lower")
        if any(a > b for a, b in zip(ordered["target_upper"].iloc[:-1], ordered["target_lower"].iloc[1:])):
            raise ValueError("Los rangos de tasas de una misma distribución no pueden solaparse.")
    return frame.sort_values(["meeting_date", "as_of", "target_lower"]).reset_index(drop=True)


def probabilities_at_cutoff(frame: pd.DataFrame, cutoff: date, now: datetime | None = None) -> pd.DataFrame:
    """Una captura no puede ser posterior al corte chileno ni al momento actual."""
    end = pd.Timestamp(datetime.combine(cutoff, time.max, TZ_CL))
    current = pd.Timestamp(now or datetime.now(TZ_CL))
    moments = pd.to_datetime(frame["as_of"], utc=True)
    return frame.loc[moments <= min(end, current)].copy()


def probability_comparison(frame: pd.DataFrame, meeting: str) -> pd.DataFrame:
    """Compara dos capturas de la misma reunión y conserva todos sus rangos."""
    subset = frame[frame["meeting_date"] == meeting]
    captures = sorted(subset["as_of"].unique())
    if not captures:
        return pd.DataFrame()
    now = subset[subset["as_of"] == captures[-1]].copy()
    keys = ["target_lower", "target_upper"]
    now = now[keys + ["probability"]].rename(columns={"probability": "Actual (%)"})
    if len(captures) > 1:
        prior = subset[subset["as_of"] == captures[-2]][keys + ["probability"]]
        now = now.merge(prior.rename(columns={"probability": "Anterior (%)"}), on=keys, how="outer")
        # Una fila omitida no prueba probabilidad cero.
        now["Cambio (pp)"] = now["Actual (%)"] - now["Anterior (%)"]
    return now.rename(columns={"target_lower": "Rango desde (%)", "target_upper": "Rango hasta (%)"}).sort_values("Rango desde (%)")

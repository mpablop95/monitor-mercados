"""Noticias macroeconómicas y agenda con fechas y procedencia verificables.

Las descargas sólo usan fuentes oficiales. Los canales son una clasificación
editorial por palabras clave: no describen una reacción observada del mercado.
Una fecha sin hora se conserva con ``time_known=False``. La medianoche usada en
``published_at`` sirve únicamente para filtrar por día, nunca como hora de
publicación. El caché guarda el último éxito y no rejuvenece sus fechas al fallar.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import tempfile
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

import requests
from lxml import etree, html


TZ_CL = ZoneInfo("America/Santiago")
TZ_NY = ZoneInfo("America/New_York")
UTC = timezone.utc
CACHE_DIR = Path(__file__).resolve().parent / "datos_publicos" / "contexto"
SNAPSHOT_PATH = Path(__file__).resolve().parent / "data" / "news_snapshot.json"
CACHE_VERSION = 1
HTTP_TIMEOUT = (8, 12)
MAX_RESPONSE_BYTES = 4_000_000
FED_RSS_URL = "https://www.federalreserve.gov/feeds/press_monetary.xml"
FED_CALENDAR_URL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
BCCH_CALENDAR_URL = (
    "https://www.bcentral.cl/noticias-y-publicaciones/prensa/"
    "calendario-de-politica-monetaria-y-financiera"
)
BCCH_RPM_URL = (
    "https://www.bcentral.cl/web/banco-central/nuevo-buscador?categorias=35737"
    "&category=35742&sort=sortableDate_sortable-&temas=35742"
    "&type=com.liferay.journal.model.JournalArticle"
)
BCCH_NEWS_URL = BCCH_RPM_URL.replace("35742", "35743")
BLS_CALENDAR_URL = "https://www.bls.gov/schedule/news_release/bls.ics"
NEWS_SCOPE = (
    "Comunicados y calendarios oficiales de la Fed, Banco Central de Chile y "
    "agenda estadística del BLS. La cobertura depende de lo publicado por estas "
    "fuentes; no equivale a una revisión completa de la prensa ni del mercado."
)
CHANNELS_NOTE = (
    "Los canales (tasas, bonos, dólar y actividad) son contexto cualitativo "
    "asignado por tema. No prueban una reacción del mercado ni constituyen "
    "una recomendación de inversión."
)
MONTHS_ES = {
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5,
    "junio": 6, "julio": 7, "agosto": 8, "septiembre": 9,
    "setiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12,
}
MONTHS_EN = {
    name: i for i, names in enumerate([
        ("january", "jan"), ("february", "feb"), ("march", "mar"),
        ("april", "apr"), ("may",), ("june", "jun"), ("july", "jul"),
        ("august", "aug"), ("september", "sep", "sept"),
        ("october", "oct"), ("november", "nov"), ("december", "dec"),
    ], 1) for name in names
}


def _now(value=None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if isinstance(value, date) and not isinstance(value, datetime):
        value = datetime.combine(value, time.max, TZ_CL)
    if value.tzinfo is None:
        value = value.replace(tzinfo=TZ_CL)
    return value.astimezone(UTC)


def _norm(value: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", value.lower())
                   if not unicodedata.combining(c))


def _text(value) -> str:
    if isinstance(value, etree._Element):
        value = " ".join(value.itertext())
    return " ".join(str(value or "").split())


def _html_text(value: str) -> str:
    try:
        return _text(html.fromstring(value))
    except (ValueError, etree.ParserError):
        return _text(value)


def _canonical_url(value: str, base: str = "") -> str:
    parts = urlsplit(urljoin(base, value))
    if parts.scheme not in {"http", "https"}:
        return ""
    query = [(key, val) for key, val in parse_qsl(parts.query)
             if not key.lower().startswith("utm_")]
    return urlunsplit(("https", parts.netloc.lower(), parts.path,
                       urlencode(query), ""))


def _official_url(value: str, domains: tuple[str, ...]) -> bool:
    host = (urlsplit(value).hostname or "").lower()
    return any(host == domain or host.endswith("." + domain) for domain in domains)


def _id(*parts) -> str:
    return hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:20]


def _classify(title: str, source="") -> tuple[str, list[str], str]:
    """Reglas visibles en el código; relevancia temática, no señal de compra."""
    text = _norm(title)
    rules = [
        (r"minut|\bminutes\b", "Minutas", ["Tasas de interés", "Bonos"], "Media"),
        (r"encuesta|expectativ|expectation", "Expectativas",
         ["Inflación", "Tasas de interés"], "Alta"),
        (r"ipom|projection|proyeccion", "Proyecciones",
         ["Actividad", "Inflación", "Tasas de interés"], "Alta"),
        (r"estabilidad financiera|financial stability|\bief\b", "Estabilidad financiera",
         ["Crédito", "Bonos"], "Media"),
        (r"fomc|federal funds|\brpm\b|\btpm\b|politica monetaria|monetary policy",
         "Tasas de interés", ["Tasas de interés", "Bonos", "Dólar"], "Alta"),
        (r"consumer price|inflation|inflacion|\bipc\b|\bcpi\b|producer price",
         "Inflación", ["Inflación", "Tasas de interés", "Bonos"], "Alta"),
        (r"employment|unemployment|payroll|\bjobs\b|empleo|desempleo|labor market",
         "Empleo", ["Actividad", "Tasas de interés", "Dólar"], "Alta"),
        (r"imacec|\bpib\b|\bgdp\b|actividad economica|productivity",
         "Actividad", ["Actividad", "Tasas de interés"], "Alta"),
    ]
    for pattern, category, channels, relevance in rules:
        if re.search(pattern, text):
            return category, channels, relevance
    return "Política monetaria" if source == "Fed" else "Economía", ["Tasas de interés"], "Media"


def _article(title, summary, source, url, published, country, *, time_known=True,
             category=None, **extra):
    classified, channels, relevance = _classify(title + " " + summary, source)
    item = {
        "id": _id("news", url), "title": title, "summary": summary,
        "source": source, "url": url, "published_at": published.isoformat(),
        "category": category or classified, "country": country,
        "channels": channels, "relevance": relevance, "evidence": "Fuente oficial",
        "time_known": time_known, "date_precision": "datetime" if time_known else "day",
    }
    item.update(extra)
    return item


def _event(title, source, url, event_date, country, category, **extra):
    item = {
        "id": _id("event", source, title, event_date.isoformat()),
        "title": title, "source": source, "url": url,
        "event_date": event_date.isoformat(), "time_known": False,
        "category": category, "country": country,
    }
    item.update(extra)
    return item


def parse_fed_rss(content: str | bytes) -> dict:
    parser = etree.XMLParser(resolve_entities=False, no_network=True, recover=False)
    root = etree.fromstring(content.encode() if isinstance(content, str) else content, parser)
    articles = []
    for node in root.xpath("//*[local-name()='item']"):
        def field(name):
            values = node.xpath(f"./*[local-name()='{name}']/text()")
            return _text(values[0]) if values else ""
        title = _html_text(field("title"))
        url = _canonical_url(field("link"), FED_RSS_URL)
        if not title or not _official_url(url, ("federalreserve.gov",)):
            continue
        # The implementation note accompanies the same decision, not a second headline.
        if "implementation note" in title.lower():
            continue
        try:
            published = parsedate_to_datetime(field("pubDate"))
            if published.tzinfo is None:
                continue
        except (TypeError, ValueError, OverflowError):
            continue
        summary = _html_text(field("description"))[:420]
        if "issues fomc statement" in title.lower():
            title = "Decisión de política monetaria de la Fed"
            summary = "La Fed publicó su comunicado del FOMC. Consulta la fuente para la decisión y sus fundamentos."
        elif "minutes" in title.lower():
            summary = "La Fed publicó las minutas del FOMC; describen la discusión de una reunión anterior."
        articles.append(_article(title, summary, "Fed", url, published,
                                 "Estados Unidos"))
    return {"articles": articles, "events": []}


def _rate_number(text: str) -> float:
    text = text.strip()
    if "-" in text:
        whole, fraction = text.split("-", 1)
        return float(whole) + _rate_number(fraction)
    if "/" in text:
        numerator, denominator = text.split("/", 1)
        return float(numerator) / float(denominator)
    return float(text)


def extract_fed_decision(content: str | bytes) -> dict:
    """Extract a range/change only when the official policy sentence is explicit."""
    doc = html.fromstring(content)
    text = _text(doc).replace("–", "-").replace("‑", "-")
    fractions = {"¼": "1/4", "½": "1/2", "¾": "3/4"}
    text = re.sub(r"(\d)\s*([¼½¾])", lambda match: match[1] + "-" + fractions[match[2]], text)
    for symbol, fraction in fractions.items():
        text = text.replace(symbol, fraction)
    action = re.search(
        r"\b(raise|lower|maintain)\s+the\s+target\s+range\s+for\s+the\s+federal\s+funds\s+rate",
        text, re.I,
    )
    if not action:
        return {}
    sentence = text[action.start():action.start() + 290]
    number = r"\d+(?:\.\d+)?(?:-\d+/\d+|/\d+)?"
    bounds = re.search(rf"(?:at|to)\s+({number})\s+to\s+({number})\s+percent", sentence, re.I)
    if not bounds:
        return {}
    lower, upper = map(_rate_number, bounds.groups())
    if not 0 <= lower <= upper <= 30:
        return {}
    verb = {"raise": "sube", "lower": "baja", "maintain": "mantiene"}[action[1].lower()]
    change_match = re.search(rf"by\s+({number})\s+percentage\s+point", sentence, re.I)
    change = round(_rate_number(change_match[1]) * 100, 8) if change_match else None
    if action[1].lower() == "maintain":
        change = 0.0
    if change is not None and action[1].lower() == "lower":
        change = -change
    rate = f"{lower:.2f}%–{upper:.2f}%".replace(".", ",")
    amount = f" {abs(change):g} pb" if change not in (None, 0) else ""
    title = f"La Fed {verb}{amount} el rango objetivo a {rate}"
    return {
        "title": title,
        "summary": f"El FOMC {verb} el rango objetivo de la tasa de fondos federales a {rate}. "
                   "La cifra corresponde a la decisión anunciada en el comunicado oficial.",
        "category": "Tasas de interés", "channels": ["Tasas de interés", "Bonos", "Dólar"],
        "relevance": "Alta", "actual_lower_pct": lower, "actual_upper_pct": upper,
        "change_bp": change,
    }


def parse_fed_calendar(content: str | bytes) -> dict:
    doc = html.fromstring(content)
    events = []
    # Each official panel has a heading such as "2026 FOMC Meetings".
    for row in doc.xpath('//*[contains(concat(" ",normalize-space(@class)," ")," fomc-meeting ")]'):
        heading = row.xpath("preceding::*[self::h2 or self::h3 or self::h4][contains(.,'FOMC Meetings')][1]")
        if not heading:
            continue
        year_match = re.search(r"\b(20\d{2})\b", _text(heading[0]))
        month_nodes = row.xpath('.//*[contains(@class,"fomc-meeting__month")]')
        day_nodes = row.xpath('.//*[contains(@class,"fomc-meeting__date")]')
        if not year_match or not month_nodes or not day_nodes:
            continue
        month_words = re.findall(r"[a-z]+", _norm(_text(month_nodes[0])))
        months = [MONTHS_EN[word] for word in month_words if word in MONTHS_EN]
        days = re.findall(r"\b\d{1,2}\b", _text(day_nodes[0]))
        if not months or not days:
            continue
        try:
            decision_day = date(int(year_match[1]), months[-1], int(days[-1]))
        except ValueError:
            continue
        events.append(_event("Decisión de política monetaria de la Fed (FOMC)",
                             "Fed", FED_CALENDAR_URL, decision_day,
                             "Estados Unidos", "Tasas de interés",
                             date_note="Último día de la reunión; el calendario consultado no confirma una hora."))
    return {"articles": [], "events": events}


def _spanish_date(text: str, year=None) -> date | None:
    text = _norm(text)
    month_pattern = "|".join(MONTHS_ES)
    match = re.search(rf"(\d{{1,2}})\s+(?:de\s+)?({month_pattern})(?:\s+(?:de\s+)?(20\d{{2}}))?", text)
    if not match or not (match[3] or year):
        return None
    try:
        return date(int(match[3] or year), MONTHS_ES[match[2]], int(match[1]))
    except ValueError:
        return None


def parse_bcch_calendar(content: str | bytes) -> dict:
    doc = html.fromstring(content)
    events = []
    current_year = None
    current_title = None
    current_category = None
    # Lists are attached to explicit year + event headings, never inferred from today.
    for node in doc.xpath("//h1|//h2|//h3|//h4|//li"):
        text = _text(node)
        normalized = _norm(text)
        if node.tag != "li":
            year = re.search(r"\b(20\d{2})\b", text)
            if year:
                current_year = int(year[1])
            kinds = [
                ("minutas rpm", "Minutas de política monetaria del BCCh", "Minutas"),
                ("minutas rpf", "Minutas de política financiera del BCCh", "Minutas"),
                ("reuniones de politica monetaria", "Decisión de política monetaria del BCCh (RPM)", "Tasas de interés"),
                ("informes de politica monetaria", "Informe de Política Monetaria del BCCh (IPoM)", "Proyecciones"),
                ("reuniones de politica financiera", "Reunión de Política Financiera del BCCh", "Estabilidad financiera"),
                ("informes de estabilidad financiera", "Informe de Estabilidad Financiera del BCCh (IEF)", "Estabilidad financiera"),
                ("informe de sistemas de pago", "Informe de Sistemas de Pago del BCCh", "Estabilidad financiera"),
            ]
            matched = next(((title, category) for phrase, title, category in kinds if phrase in normalized), None)
            if matched:
                current_title, current_category = matched
            elif text:
                current_title = current_category = None
            continue
        if not current_title or not current_year or len(text) > 140:
            continue
        day = _spanish_date(text, current_year)
        if day:
            events.append(_event(current_title, "Banco Central de Chile", BCCH_CALENDAR_URL,
                                 day, "Chile", current_category,
                                 date_note="Fecha oficial; hora no informada en este calendario."))
    return {"articles": [], "events": events}


def parse_bcch_news(content: str | bytes) -> dict:
    doc = html.fromstring(content)
    articles = []
    for link in doc.xpath('//a[contains(@href,"/contenido/-/")]'):
        url = _canonical_url(link.get("href", ""), BCCH_NEWS_URL)
        if not _official_url(url, ("bcentral.cl",)):
            continue
        # A result card contains one date, its title and its own "Ver más" link.
        for card in [link, *list(link.iterancestors())[:7]]:
            text = _text(card)
            day = _spanish_date(text)
            if day is None or len(text) > 1800:
                continue
            links = {_canonical_url(href, BCCH_NEWS_URL) for href in card.xpath('.//a[contains(@href,"/contenido/-/")]/@href')}
            if len(links) > 1:
                break
            candidates = [_text(item) for item in card.xpath(".//h2|.//h3|.//h4|.//h5|.//p|.//strong")]
            candidates += [_text(link)]
            candidates = [item for item in candidates if len(item) > 12 and not _spanish_date(item)
                          and _norm(item) not in {"ver mas", "prensa"}]
            if candidates:
                title = max(candidates, key=len)
            else:
                title = re.split(r"\b\d{1,2}\s+(?:de\s+)?(?:" + "|".join(MONTHS_ES) + r")", text, flags=re.I)[0]
                title = re.sub(r"^\s*Prensa\s*", "", title, flags=re.I).strip()
            category, _, _ = _classify(title)
            if not title or category == "Economía":
                break
            # Exclude logistics, conferences and publications about an earlier announcement.
            if re.search(r"pauta de actividades|conferencia|concurso|educacion financiera", _norm(title)):
                break
            published = datetime.combine(day, time.min, TZ_CL)
            articles.append(_article(title, "Publicación oficial del Banco Central de Chile. "
                                     "Abre la fuente para consultar el comunicado y sus cifras.",
                                     "Banco Central de Chile", url, published, "Chile", time_known=False))
            break
    return {"articles": articles, "events": []}


def extract_bcch_summary(content: str | bytes) -> dict:
    """Keep a short original paragraph; no generated forecast or causal claim."""
    doc = html.fromstring(content)
    nodes = doc.xpath('//main//p|//*[contains(@class,"journal-content-article")]//p')
    if not nodes:
        nodes = doc.xpath("//p")
    candidates = [_text(node) for node in nodes]
    candidates = [text for text in candidates if 60 <= len(text) <= 2200 and re.search(
        r"tasa de politica monetaria|imacec|encuesta|medianas de|inflacion|actividad economica|informe de politica",
        _norm(text),
    )]
    if not candidates:
        return {}
    # Prefer a paragraph with a stated percentage, while keeping its original wording.
    summary = next((text for text in candidates if re.search(r"\d[\d,.]*\s*%", text)), candidates[0])
    if len(summary) > 420:
        summary = summary[:417].rsplit(" ", 1)[0] + "…"
    return {"summary": summary, "summary_kind": "Extracto de fuente oficial"}


def parse_bls_calendar(content: str | bytes) -> dict:
    text = content.decode("utf-8-sig") if isinstance(content, bytes) else content
    if "BEGIN:VCALENDAR" not in text:
        raise ValueError("La fuente no entregó un calendario iCalendar.")
    text = re.sub(r"\r?\n[ \t]", "", text)  # RFC 5545 folded content lines.
    events = []
    for block in re.findall(r"BEGIN:VEVENT\s*(.*?)END:VEVENT", text, flags=re.S):
        values = {}
        for line in block.splitlines():
            if ":" in line:
                key, value = line.split(":", 1)
                values[key] = value.strip()
        title = values.get("SUMMARY", "").replace(r"\,", ",").replace(r"\n", " ")
        if not re.search(r"consumer price|producer price|employment situation|job openings|productivity", title, re.I):
            continue
        start_key = next((key for key in values if key.split(";")[0] == "DTSTART"), None)
        if not start_key:
            continue
        raw_date = values[start_key]
        category, _, _ = _classify(title)
        url = _canonical_url(values.get("URL", ""), BLS_CALENDAR_URL)
        if not _official_url(url, ("bls.gov",)):
            url = BLS_CALENDAR_URL
        try:
            if "VALUE=DATE" in start_key or re.fullmatch(r"\d{8}", raw_date):
                day = datetime.strptime(raw_date, "%Y%m%d").date()
                event = _event(title, "BLS", url, day, "Estados Unidos", category)
            else:
                moment = datetime.strptime(raw_date.rstrip("Z"), "%Y%m%dT%H%M%S")
                if raw_date.endswith("Z"):
                    moment = moment.replace(tzinfo=UTC)
                elif "TZID=" in start_key:
                    tz_name = start_key.split("TZID=", 1)[1].split(";", 1)[0].strip('"')
                    if tz_name not in {"US/Eastern", "America/New_York", "Eastern Standard Time"}:
                        continue
                    moment = moment.replace(tzinfo=TZ_NY)
                else:
                    # An unzoned floating datetime is not evidence of an exact local hour.
                    event = _event(title, "BLS", url, moment.date(), "Estados Unidos", category)
                    events.append(event)
                    continue
                local = moment.astimezone(TZ_CL)
                event = _event(title, "BLS", url, local.date(), "Estados Unidos", category,
                               event_at=local.isoformat(), time_known=True)
            events.append(event)
        except (ValueError, OverflowError):
            continue
    return {"articles": [], "events": events}


@dataclass(frozen=True)
class _Source:
    id: str
    name: str
    url: str
    parser: Callable
    ttl_seconds: int = 1800


SOURCES = (
    _Source("fed_news", "Fed · Comunicados", FED_RSS_URL, parse_fed_rss),
    _Source("fed_calendar", "Fed · Calendario FOMC", FED_CALENDAR_URL, parse_fed_calendar, 21600),
    _Source("bcch_rpm", "BCCh · Comunicados RPM", BCCH_RPM_URL, parse_bcch_news),
    _Source("bcch_news", "BCCh · Prensa económica", BCCH_NEWS_URL, parse_bcch_news),
    _Source("bcch_calendar", "BCCh · Calendario", BCCH_CALENDAR_URL, parse_bcch_calendar, 21600),
    _Source("bls_calendar", "BLS · Calendario estadístico", BLS_CALENDAR_URL, parse_bls_calendar, 21600),
)


def _download(url: str) -> bytes:
    headers = {"User-Agent": "MonitorMercados/2.0 (public economic releases)",
               "Accept": "application/rss+xml, application/xml, text/calendar, text/html;q=0.9, */*;q=0.5"}
    with requests.get(url, headers=headers, timeout=HTTP_TIMEOUT, stream=True) as response:
        response.raise_for_status()
        # Redirects may move within the official host but never to an unrelated source.
        host = urlsplit(url).hostname or ""
        domain = host.removeprefix("www.")
        if not _official_url(response.url, (domain,)):
            raise ValueError("La fuente redirigió fuera del dominio oficial.")
        chunks, length = [], 0
        for chunk in response.iter_content(65536):
            length += len(chunk)
            if length > MAX_RESPONSE_BYTES:
                raise ValueError("La respuesta superó el tamaño permitido.")
            chunks.append(chunk)
        return b"".join(chunks)


def _fetch(spec: _Source, now: datetime) -> dict:
    payload = spec.parser(_download(spec.url))
    if not payload.get("articles") and not payload.get("events"):
        raise ValueError("No se encontraron registros con fecha verificable; puede haber cambiado la fuente.")
    if spec.id == "fed_news":
        recent = [item for item in payload["articles"]
                  if re.search(r"/monetary\d{8}a\.htm$", item["url"])
                  and 0 <= (now - _now(item["published_at"])).total_seconds() <= 45 * 86400]
        recent.sort(key=lambda item: item["published_at"], reverse=True)
        def enrich(item):
            try:
                detail = extract_fed_decision(_download(item["url"]))
                item.update(detail)
                item["detail_available"] = bool(detail)
            except (requests.RequestException, ValueError, etree.LxmlError):
                # The dated RSS is itself valid evidence even if the detail page is unavailable.
                item["detail_available"] = False
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(enrich, recent[:2]))
    elif spec.id in {"bcch_news", "bcch_rpm"}:
        recent = [item for item in payload["articles"]
                  if 0 <= (now - _now(item["published_at"])).total_seconds() <= 60 * 86400]
        recent.sort(key=lambda item: item["published_at"], reverse=True)
        def enrich_chile(item):
            try:
                detail = extract_bcch_summary(_download(item["url"]))
                item.update(detail)
                item["detail_available"] = bool(detail)
            except (requests.RequestException, ValueError, etree.LxmlError):
                item["detail_available"] = False
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(enrich_chile, recent[:2]))
    return payload


def _read_json(path: Path) -> dict | None:
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
        return result if isinstance(result, dict) else None
    except (OSError, ValueError, TypeError):
        return None


def _write_cache(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent,
                                         prefix=path.name, suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(data, handle, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _valid_payload(payload) -> bool:
    if not isinstance(payload, dict):
        return False
    articles, events = payload.get("articles"), payload.get("events")
    if not isinstance(articles, list) or not isinstance(events, list) or not (articles or events):
        return False
    article_fields = {"id", "title", "summary", "source", "url", "published_at", "country", "category"}
    event_fields = {"id", "title", "source", "url", "country", "category"}
    return (all(isinstance(item, dict) and article_fields <= item.keys() for item in articles)
            and all(isinstance(item, dict) and event_fields <= item.keys()
                    and (item.get("event_date") or item.get("event_at")) for item in events))


def _valid_cache(cache) -> bool:
    if not isinstance(cache, dict) or cache.get("version") != CACHE_VERSION or not _valid_payload(cache.get("payload")):
        return False
    try:
        fetched_at = datetime.fromisoformat(cache["fetched_at"].replace("Z", "+00:00"))
        return fetched_at.tzinfo is not None
    except (KeyError, ValueError, TypeError, AttributeError):
        return False


def _load_source(spec: _Source, refrescar: bool, now: datetime) -> tuple[dict, dict]:
    checked_at = now.isoformat()
    cache_path = CACHE_DIR / f"{spec.id}.json"
    cached = _read_json(cache_path)
    if not _valid_cache(cached):
        cached = None
    status = {
        "id": spec.id, "source": spec.name, "url": spec.url, "status": "error",
        "fetched_at": None, "checked_at": checked_at, "stale": False, "error": None,
        "article_count": 0, "event_count": 0,
    }
    if cached:
        try:
            age = (now - _now(cached["fetched_at"])).total_seconds()
        except (ValueError, TypeError, KeyError):
            age = float("inf")
        if not refrescar and 0 <= age < spec.ttl_seconds:
            status.update(status="cache", fetched_at=cached["fetched_at"], fallback_origin="local_cache")
            return cached["payload"], status
    try:
        payload = _fetch(spec, now)
        status.update(status="fresh", fetched_at=checked_at)
        record = {"version": CACHE_VERSION, "fetched_at": checked_at, "payload": payload}
        try:
            _write_cache(cache_path, record)
        except OSError:
            status["cache_write_error"] = "Datos actualizados; no fue posible guardar el caché local."
        return payload, status
    except (requests.RequestException, ValueError, TypeError, KeyError, etree.LxmlError) as error:
        status["error"] = ("La fuente no respondió dentro del tiempo límite." if isinstance(error, requests.Timeout)
                           else "No fue posible leer la fuente oficial en esta consulta.")
        if cached:
            status.update(status="cache", fetched_at=cached.get("fetched_at"), stale=True,
                          fallback_origin="local_cache")
            return cached["payload"], status
        snapshot = (_read_json(SNAPSHOT_PATH) or {}).get("sources", {}).get(spec.id)
        if isinstance(snapshot, dict) and _valid_payload(snapshot.get("payload")):
            verified_on = snapshot.get("verified_on")
            try:
                eligible = date.fromisoformat(verified_on) <= now.astimezone(TZ_CL).date()
            except (ValueError, TypeError):
                eligible = False
            if eligible:
                status.update(status="cache", stale=True, verified_on=verified_on,
                              fallback_origin="bundled_snapshot")
                return snapshot["payload"], status
        return {"articles": [], "events": []}, status


def _deduplicate_articles(articles: list[dict], now: datetime) -> list[dict]:
    result, seen_urls, seen_titles = [], set(), set()
    # Prefer a detailed decision over a generic listing of the very same URL.
    articles = sorted(articles, key=lambda item: (bool(item.get("change_bp") is not None),
                                                  len(item.get("summary", ""))), reverse=True)
    for original in articles:
        try:
            published = _now(original["published_at"])
            if published > now:
                continue
            url = _canonical_url(original["url"])
            if not _official_url(url, ("federalreserve.gov", "bcentral.cl", "bls.gov", "ine.gob.cl")):
                continue
            title_key = (_norm(original["title"]), published.astimezone(TZ_CL).date(), original["source"])
        except (KeyError, TypeError, ValueError):
            continue
        if not url or url in seen_urls or title_key in seen_titles:
            continue
        seen_urls.add(url)
        seen_titles.add(title_key)
        item = copy.deepcopy(original)
        item["url"] = url
        result.append(item)
    return sorted(result, key=lambda item: _now(item["published_at"]), reverse=True)


def load_news_context(refrescar: bool = False, now=None) -> dict:
    """Load all official sources; one failed endpoint never aborts the other sources.

    ``fresh`` means fetched in this call. ``cache`` preserves its real fetched_at,
    with ``stale=True`` when a refresh failed. ``bundled_snapshot`` is a small,
    manually verified historical fallback with verified_on, never a live claim.
    """
    now = _now(now)
    articles, events, statuses = [], [], []
    with ThreadPoolExecutor(max_workers=len(SOURCES)) as pool:
        results = list(pool.map(lambda spec: _load_source(spec, refrescar, now), SOURCES))
    for payload, status in results:
        source_articles = _deduplicate_articles(payload.get("articles", []), now)
        source_events = payload.get("events", [])
        status.update(article_count=len(source_articles), event_count=len(source_events))
        for item in source_articles:
            item["source_status"] = status["status"]
            item["data_stale"] = status["stale"]
            item["fetched_at"] = status["fetched_at"]
            item["fallback_origin"] = status.get("fallback_origin")
            if status.get("verified_on"):
                item["verified_on"] = status["verified_on"]
        articles.extend(source_articles)
        for original in source_events:
            item = copy.deepcopy(original)
            item.update(source_status=status["status"], data_stale=status["stale"],
                        fetched_at=status["fetched_at"], fallback_origin=status.get("fallback_origin"))
            if status.get("verified_on"):
                item["verified_on"] = status["verified_on"]
            events.append(item)
        statuses.append(status)
    unique_events = {}
    for event in events:
        if not _official_url(event.get("url", ""), ("federalreserve.gov", "bcentral.cl", "bls.gov")):
            continue
        key = (event.get("source"), event.get("title"), event.get("event_date") or event.get("event_at"))
        unique_events.setdefault(key, event)
    return {
        "articles": _deduplicate_articles(articles, now),
        "events": sorted(unique_events.values(), key=lambda item: item.get("event_date") or item.get("event_at", "")),
        "source_status": statuses, "checked_at": now.isoformat(),
        "scope": NEWS_SCOPE, "channels_note": CHANNELS_NOTE,
    }


def get_period_bounds(period: str, now=None) -> tuple[date, date]:
    """Inclusive local calendar bounds; a week starts on Monday in Chile."""
    today = _now(now).astimezone(TZ_CL).date()
    period = _norm(period).strip()
    if period in {"esta semana", "semana", "week"}:
        return today - timedelta(days=today.weekday()), today
    if period in {"este mes", "mes", "month"}:
        return today.replace(day=1), today
    if period in {"ultimos 7 dias", "7 dias"}:
        return today - timedelta(days=6), today
    if period in {"ultimos 30 dias", "30 dias"}:
        return today - timedelta(days=29), today
    raise ValueError("Período desconocido. Usa Esta semana, Este mes, Últimos 7 días o Últimos 30 días.")


def filter_articles(articles: list[dict], start: date, end: date,
                    country: str | None = None) -> list[dict]:
    """Filter inclusive days in America/Santiago without changing any record."""
    if isinstance(start, str):
        start = date.fromisoformat(start)
    if isinstance(end, str):
        end = date.fromisoformat(end)
    if isinstance(start, datetime):
        start = _now(start).astimezone(TZ_CL).date()
    if isinstance(end, datetime):
        end = _now(end).astimezone(TZ_CL).date()
    if start > end:
        return []
    result = []
    for item in articles:
        try:
            day = _now(item["published_at"]).astimezone(TZ_CL).date()
        except (ValueError, KeyError, TypeError):
            continue
        if start <= day <= end and (country in {None, "Todos", "Todos los países"} or item.get("country") == country):
            result.append(item)
    return sorted(result, key=lambda item: _now(item["published_at"]), reverse=True)

"""Expectativas publicadas por el Banco Central de Chile.

Se leen los cuadros HTML públicos de la BDE, sin credenciales. La frecuencia
diaria de una serie EOF identifica fechas de encuestas; no es una cotización
diaria. No se extrapolan probabilidades de decisiones a partir de medianas.

Una revisión sólo se calcula entre ediciones consecutivas para el mismo
indicador, unidad y período objetivo. Los horizontes EOF que el cuadro no
ancla a una fecha se conservan como tales, sin inventar un calendario.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit
from zoneinfo import ZoneInfo
import calendar
import copy
import hashlib
import json
import math
import os
import re
import tempfile
import unicodedata

import requests
from lxml import html


LOCAL_TZ = ZoneInfo("America/Santiago")
UTC = timezone.utc
BASE_URL = "https://si3.bcentral.cl"
SURVEYS_URL = "https://www.bcentral.cl/areas/encuestas-economicas"
SNAPSHOT_PATH = Path(__file__).parent / "data" / "expectations_snapshot.json"
CACHE_TTL = timedelta(hours=6)
SCHEMA_VERSION = 1

# Enlaces del menú público de la BDE, verificados el 10 de diciembre de 2026.
TABLES = (
    {"id": "eee_ipc", "survey": "EEE", "category": "ipc", "name": "EEE · Inflación",
     "path": "/Siete/ES/Siete/Cuadro/CAP_EXP_ECO/MN_EXP_EC11/EXE_BCCH_01/EXE_BCCH_01"},
    {"id": "eee_tpm", "survey": "EEE", "category": "tpm", "name": "EEE · TPM",
     "path": "/Siete/ES/Siete/Cuadro/CAP_EXP_ECO/MN_EXP_EC11/EXE_BCCH_02/EXE_BCCH_02"},
    {"id": "eee_fx", "survey": "EEE", "category": "fx", "name": "EEE · Tipo de cambio",
     "path": "/Siete/ES/Siete/Cuadro/CAP_EXP_ECO/MN_EXP_EC11/EXE_BCCH_04/EXE_BCCH_04"},
    {"id": "eee_activity", "survey": "EEE", "category": "activity", "name": "EEE · Actividad",
     "path": "/Siete/ES/Siete/Cuadro/CAP_EXP_ECO/MN_EXP_EC11/EXE_BCCH_05/EXE_BCCH_05"},
    {"id": "eof_ipc", "survey": "EOF", "category": "ipc", "name": "EOF · Inflación",
     "path": "/Siete/ES/Siete/Cuadro/CAP_EXP_ECO/MN_EXP_EC11/EXE_EOF_1/637680847754215978"},
    {"id": "eof_tpm", "survey": "EOF", "category": "tpm", "name": "EOF · TPM",
     "path": "/Siete/ES/Siete/Cuadro/CAP_EXP_ECO/MN_EXP_EC11/EXE_EOF_2/637680848079661572"},
    {"id": "eof_fx", "survey": "EOF", "category": "fx", "name": "EOF · Tipo de cambio",
     "path": "/Siete/ES/Siete/Cuadro/CAP_EXP_ECO/MN_EXP_EC11/EXE_EOF_3/637680848430261833"},
)

MONTHS = {"ene": 1, "feb": 2, "mar": 3, "abr": 4, "may": 5, "jun": 6,
          "jul": 7, "ago": 8, "sep": 9, "oct": 10, "nov": 11, "dic": 12}

# Fechas explícitamente acreditadas. La fecha de modificación de un archivo
# ni el mes de referencia de una serie reemplazan una fecha de publicación.
VERIFIED_PUBLICATIONS = {
    ("EEE", "2026-11"): {
        "date": "2026-11-10", "precision": "day",
        "url": "https://www.bcentral.cl/contenido/-/detalle/prensa/anuncio/encuesta-de-expectativas-economicas-noviembre-2026",
    },
    ("EEE", "2026-12"): {
        "date": "2026-12-10", "precision": "minute",
        "published_at": "2026-12-10T08:30:00-03:00",
        "url": "https://www.bcentral.cl/en/content/-/details/contenido-agenda-semanal-nuevo",
    },
    ("EOF", "2026-12-10"): {
        "date": "2026-12-10", "precision": "minute",
        "published_at": "2026-12-10T08:30:00-03:00",
        "url": "https://www.bcentral.cl/en/content/-/details/contenido-agenda-semanal-nuevo",
    },
}


class SourceFormatError(ValueError):
    """La respuesta no contiene el cuadro oficial esperado."""


def _normal(text: Any) -> str:
    value = unicodedata.normalize("NFKD", str(text))
    return " ".join("".join(c for c in value if not unicodedata.combining(c)).lower().split())


def _now(value: datetime | date | str | None = None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if isinstance(value, date) and not isinstance(value, datetime):
        value = datetime.combine(value, time.min, LOCAL_TZ)
    if value.tzinfo is None:
        value = value.replace(tzinfo=LOCAL_TZ)
    return value.astimezone(UTC)


def _number(value: Any) -> float | None:
    """Los cuadros BDE en español usan punto de miles y coma decimal."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        result = float(value)
    else:
        text = str(value).strip().replace("\xa0", "").replace(" ", "").replace("−", "-")
        if text in ("", "-", "--", "...", "n.d.", "ND", "N/D"):
            return None
        if not re.fullmatch(r"[-+]?\d[\d.,]*", text):
            return None
        result = float(text.replace(".", "").replace(",", "."))
    return result if math.isfinite(result) else None


def _period(text: str) -> str | None:
    match = re.fullmatch(r"(?:(\d{1,2})\.)?([A-Za-zÁÉÍÓÚáéíóú]{3})\.(\d{4})", text.strip())
    if not match:
        return None
    day, month, year = match.groups()
    month_number = MONTHS.get(_normal(month))
    if not month_number:
        return None
    try:
        parsed = date(int(year), month_number, int(day or 1))
    except ValueError:
        return None
    return parsed.isoformat() if day else parsed.strftime("%Y-%m")


def _add_months(period: str, months: int) -> str:
    year, month = map(int, period[:7].split("-"))
    total = year * 12 + month - 1 + months
    return f"{total // 12:04d}-{total % 12 + 1:02d}"


def _definition(spec: dict, series_id: str, label: str, period: str) -> dict | None:
    """Normaliza sólo lo que el rótulo/código permite identificar sin dudas."""
    label_normal = _normal(label)
    if "factores de incidencia" in label_normal or "percepcion" in label_normal:
        return None
    category = spec["category"]
    indicator = {"ipc": "IPC", "tpm": "TPM", "fx": "USD/CLP"}.get(category)
    unit = {"ipc": "% interanual", "tpm": "%", "fx": "CLP/USD"}.get(category)
    if category == "activity":
        if "IMCNM" in series_id or "imacec no minero" in label_normal:
            indicator = "IMACEC no minero"
        elif ".IMC." in series_id or label_normal.startswith("imacec"):
            indicator = "IMACEC"
        elif "PIBNM" in series_id or "pib no minero" in label_normal:
            indicator = "PIB no minero"
        elif ".PIB." in series_id or label_normal.startswith("pib"):
            indicator = "PIB"
        else:
            return None
        unit = "% interanual"
    if indicator is None or not series_id.startswith("F089."):
        return None

    target = "Período no especificado"
    comparable = False
    if spec["survey"] == "EEE":
        if category == "ipc" and ".VAR." in series_id:
            unit = "% mensual"
        year_match = re.search(r"(?:diciembre|ano)\s+(20\d{2})", label_normal)
        month_match = re.search(r"(?:en|dentro de)\s+(\d+)\s+meses", label_normal)
        if year_match:
            target = year_match.group(1) if category == "activity" else year_match.group(1) + "-12"
            comparable = True
        elif "trimestre calendario" in label_normal:
            target = f"{period[:4]}-Q{(int(period[5:7]) - 1) // 3 + 1}"
            comparable = True
        elif "un mes atras" in label_normal:
            target, comparable = _add_months(period, -1), True
        elif label_normal in ("en el mes", "mes actual"):
            target, comparable = period[:7], True
        elif label_normal in ("el mes siguiente", "el proximo mes"):
            target, comparable = _add_months(period, 1), True
        elif month_match:
            target, comparable = _add_months(period, int(month_match.group(1))), True
        elif "reunion" in label_normal:
            target = "Reunión sin fecha en este cuadro"
    else:
        # "Próximo IPC" depende de si ya se publicó el IPC anterior: asignar
        # siempre el mes de encuesta introduciría errores en las EOF pre IPC.
        if category == "ipc":
            unit = "% mensual" if series_id.endswith((".MA.D", ".MS.D", ".2MS.D")) else "% acumulado 12 meses"
        target = f"Horizonte relativo a la EOF del {period}"
    return {"indicator": indicator, "horizon": label, "target_period": target,
            "target_comparable": comparable, "unit": unit}


def _publication(survey: str, period: str) -> dict:
    verified = VERIFIED_PUBLICATIONS.get((survey, period))
    if verified:
        result = {"publication_date": verified["date"],
                  "publication_precision": verified["precision"],
                  "publication_date_source": verified["url"]}
        if verified.get("published_at"):
            result["published_at"] = verified["published_at"]
        return result
    return {"publication_date": period,
            "publication_precision": "day" if len(period) == 10 else "month"}


def parse_bde_table(document: bytes | str, spec: dict, source_url: str,
                    now: datetime | date | str | None = None) -> list[dict]:
    """Extrae el cuadro público; rechaza desafíos HTML, columnas y datos rotos.

    Las celdas vacías se preservan como ausencia, nunca se convierten en cero.
    La fecha de consulta no sustituye la fecha de publicación de la encuesta.
    """
    current = _now(now)
    try:
        root = html.fromstring(document)
    except (ValueError, TypeError, html.etree.ParserError) as exc:
        raise SourceFormatError("Respuesta HTML no interpretable") from exc
    tables = root.xpath('//table[@id="grilla"]')
    if len(tables) != 1:
        raise SourceFormatError("BDE no entregó la tabla esperada; puede estar bloqueada o haber cambiado")
    rows = tables[0].xpath(".//tr")
    if not rows:
        raise SourceFormatError("La tabla BDE está vacía")
    headings = rows[0].xpath("./th|./td")
    dates = [_period(" ".join(cell.text_content().split())) for cell in headings[2:]]
    if not dates or any(value is None for value in dates):
        raise SourceFormatError("Los encabezados de fecha de la BDE cambiaron")
    if len(set(dates)) != len(dates):
        raise SourceFormatError("Fechas duplicadas en el cuadro BDE")
    observations = []
    malformed = 0
    for row in rows[1:]:
        cells = row.xpath("./td")
        if not cells:
            continue
        if len(cells) != len(headings):
            raise SourceFormatError("Una fila BDE no coincide con sus fechas")
        label = " ".join(cells[1].text_content().split())
        ids = row.xpath(".//input/@data-serie")
        links = cells[1].xpath(".//a/@href")
        series_id = ids[0] if ids else (parse_qs(urlsplit(links[0]).query).get("idSerie", [""])[0] if links else "")
        if not series_id:
            continue
        for period, cell in zip(dates, cells[2:]):
            if period[:7] > current.astimezone(LOCAL_TZ).strftime("%Y-%m"):
                continue
            if len(period) == 10 and period > current.astimezone(LOCAL_TZ).date().isoformat():
                continue
            definition = _definition(spec, series_id, label, period)
            if definition is None:
                continue
            raw = " ".join(cell.text_content().split())
            value = _number(raw)
            if value is None:
                if raw not in ("", "-", "--", "...", "n.d.", "ND", "N/D"):
                    malformed += 1
                continue
            pub = _publication(spec["survey"], period)
            if pub.get("published_at") and _now(pub["published_at"]) > current:
                continue
            key = f"{spec['id']}|{series_id}|{period}"
            observations.append({
                "id": hashlib.sha256(key.encode()).hexdigest()[:20],
                "source_id": spec["id"], "survey": spec["survey"],
                "series_id": series_id, "survey_period": period,
                **definition, "value": value, "previous_value": None,
                "change": None, "change_unit": "pp" if unit_is_percent(definition["unit"]) else definition["unit"],
                **pub, "previous_publication_date": None,
                "source_url": urljoin(BASE_URL, links[0]) if links else source_url,
                "source": "Banco Central de Chile · BDE", "kind": "Encuesta",
                "statistic": "Mediana", "p10": None, "p90": None,
            })
    if malformed:
        raise SourceFormatError(f"BDE contiene {malformed} valores con formato desconocido")
    if not observations:
        raise SourceFormatError("La BDE no devolvió observaciones utilizables")
    return observations


def unit_is_percent(unit: str) -> bool:
    return unit.strip().startswith("%") or unit.lower() in ("porcentaje", "percent")


def compare_surprise(actual: float | None, expected: float | None, unit: str) -> dict:
    """Resta dato y expectativa en su escala. 4,75% − 4,50% = 0,25 pp.

    Si las entradas ya están expresadas en puntos base, la salida permanece en
    pb. El signo describe la diferencia estadística, no un efecto en fondos.
    """
    output_unit = "pp" if unit_is_percent(unit) else unit
    if actual is None or expected is None or isinstance(actual, bool) or isinstance(expected, bool):
        return {"difference": None, "unit": output_unit}
    try:
        actual_number, expected_number = float(actual), float(expected)
    except (TypeError, ValueError):
        return {"difference": None, "unit": output_unit}
    difference = actual_number - expected_number
    if not all(math.isfinite(value) for value in (actual_number, expected_number, difference)):
        difference = None
    return {"difference": round(difference, 10) if difference is not None else None, "unit": output_unit}


def _comparable_key(observation: dict) -> tuple | None:
    if observation.get("target_comparable") is False:
        return None
    target = observation.get("target_period")
    if not target or not re.fullmatch(r"\d{4}(?:-\d{2}(?:-\d{2})?|-Q[1-4])?", str(target)):
        return None
    return (observation.get("survey"), observation.get("indicator"), target, observation.get("unit"))


def add_previous_values(observations: list[dict]) -> list[dict]:
    """Compara sólo contra la edición anterior del mismo cuadro."""
    result = copy.deepcopy(observations)
    by_source: dict[str, dict[str, list[dict]]] = {}
    for observation in result:
        observation.update(previous_value=None, change=None, previous_publication_date=None)
        by_source.setdefault(observation["source_id"], {}).setdefault(observation["survey_period"], []).append(observation)
    for editions in by_source.values():
        previous = None
        for _, current in sorted(editions.items()):
            for observation in current:
                key = _comparable_key(observation)
                matches = [candidate for candidate in (previous or []) if key is not None and _comparable_key(candidate) == key]
                # Dos horizontes pueden apuntar al mismo cierre. Si difieren sus
                # medianas se evita escoger arbitrariamente una de las cifras.
                values = {candidate["value"] for candidate in matches}
                if matches and len(values) == 1:
                    candidate = matches[0]
                    delta = compare_surprise(observation["value"], candidate["value"], observation["unit"])
                    observation.update(previous_value=candidate["value"], change=delta["difference"],
                                       change_unit=delta["unit"], previous_publication_date=candidate["publication_date"],
                                       previous_horizon=candidate["horizon"], previous_source_url=candidate["source_url"])
            previous = current
    return result


def _latest_possible_publication(observation: dict) -> datetime | None:
    """Usa el extremo conservador si no se conoce la hora/día de publicación."""
    try:
        if observation.get("published_at"):
            value = datetime.fromisoformat(observation["published_at"].replace("Z", "+00:00"))
            if value.tzinfo is None:
                return None  # No atribuir una zona horaria desconocida.
            return value.astimezone(UTC)
        publication = observation.get("publication_date", "")
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", publication):
            day = date.fromisoformat(publication)
        elif re.fullmatch(r"\d{4}-\d{2}", publication):
            year, month = map(int, publication.split("-"))
            day = date(year, month, calendar.monthrange(year, month)[1])
        else:
            return None
        return datetime.combine(day, time.max, LOCAL_TZ).astimezone(UTC)
    except (ValueError, TypeError):
        return None


def select_prior_expectation(observations: list[dict], event_time: datetime | str,
                             indicator: str, target_period: str) -> dict | None:
    """Última encuesta demostrablemente previa, del mismo indicador y objetivo.

    Use indicadores precisos y revise ``unit``. Si dos unidades distintas
    compiten por el mismo período, no existe una selección inequívoca. Una
    fecha sin hora sólo permite usar la encuesta para eventos de días posteriores.
    """
    event = _now(event_time)
    candidates = []
    for observation in observations:
        if _normal(observation.get("indicator", "")) != _normal(indicator):
            continue
        if observation.get("target_period") != target_period or _comparable_key(observation) is None:
            continue
        if _number(observation.get("value")) is None:
            continue
        published = _latest_possible_publication(observation)
        if published is not None and published < event:
            candidates.append((published, observation))
    if not candidates or len({item[1].get("unit") for item in candidates}) > 1:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    tied = [item[1] for item in candidates if item[0] == candidates[0][0]]
    if len({item["value"] for item in tied}) != 1 or len({item.get("survey") for item in tied}) != 1:
        return None
    return copy.deepcopy(tied[0])


def _cache_path() -> Path:
    root = os.environ.get("MONITOR_MERCADOS_CACHE_DIR")
    return (Path(root) if root else Path.home() / ".cache" / "monitor-mercados") / "expectations-v1.json"


def _read_json(path: Path) -> dict:
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(result, dict) or result.get("schema_version") != SCHEMA_VERSION:
            return {}
        if not isinstance(result.get("sources"), dict):
            return {}
        return result
    except (OSError, ValueError, TypeError):
        return {}


def _atomic_write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(payload, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def _fetch_source(spec: dict, current: datetime) -> dict:
    url = urljoin(BASE_URL, spec["path"])
    # Parámetros del formulario público de la BDE. Dos años dan continuidad
    # a las comparaciones de enero y evitan descargar veinte años por visita.
    year = current.astimezone(LOCAL_TZ).year
    params = {"cbFechaInicio": str(year - 1), "cbFechaTermino": str(year)}
    if spec["survey"] == "EOF":
        params = {"cbFechaDiaria": str(year), "cbFrecuencia": "DAILY", "cbCalculo": "NONE"}
    response = requests.get(url, params=params, timeout=(8, 12))
    response.raise_for_status()
    if len(response.content) > 8_000_000:
        raise SourceFormatError("La respuesta BDE supera el tamaño esperado")
    observations = parse_bde_table(response.content, spec, response.url, current)
    # En enero la tabla EOF del año contiene pocas ediciones. El formulario
    # ofrece el año anterior, que se consulta sólo cuando es necesario.
    if spec["survey"] == "EOF" and len({row["survey_period"] for row in observations}) < 2:
        previous_response = requests.get(url, params={**params, "cbFechaDiaria": str(year - 1)}, timeout=(8, 12))
        previous_response.raise_for_status()
        prior = parse_bde_table(previous_response.content, spec, previous_response.url, current)
        observations = prior + observations
    for observation in observations:
        observation["retrieved_at"] = current.isoformat()
    return {"observations": observations, "checked_at": current.isoformat(),
            "source_url": response.url, "origin": "BDE pública"}


def _entry_is_valid(entry: Any) -> bool:
    if not isinstance(entry, dict) or not isinstance(entry.get("observations"), list) or not entry["observations"]:
        return False
    required = {"id", "source_id", "survey", "survey_period", "indicator", "horizon", "series_id",
                "target_period", "unit", "value", "publication_date", "source_url"}
    return all(isinstance(row, dict) and required <= row.keys() and _number(row.get("value")) is not None
               and isinstance(row.get("survey_period"), str) and isinstance(row.get("publication_date"), str)
               for row in entry["observations"])


def _merge_history(previous: dict, fetched: dict, current: datetime) -> dict:
    """Conserva historia al cambiar el año del formulario diario EOF."""
    cutoff = _add_months(current.astimezone(LOCAL_TZ).strftime("%Y-%m"), -24)
    rows = {}
    previous_rows = [{**row, "retrieved_at": row.get("retrieved_at", previous.get("checked_at"))}
                     for row in previous.get("observations", [])]
    for row in previous_rows + fetched["observations"]:
        if row["survey_period"][:7] >= cutoff:
            rows[row["id"]] = row
    return {**fetched, "observations": list(rows.values())}


def _enrich_verified_dispersion(observations: list[dict], seed: dict) -> None:
    """Añade deciles sólo si edición, serie y mediana coinciden con el PDF."""
    for observation in observations:
        key = f"{observation['survey']}|{observation['survey_period']}|{observation['series_id']}"
        record = seed.get("dispersion", {}).get(key, {})
        if record.get("value") != observation.get("value"):
            continue
        low, high = record.get("p10"), record.get("p90")
        if (isinstance(low, (int, float)) and isinstance(high, (int, float))
                and low <= observation["value"] <= high and record.get("source_url")):
            observation.update(p10=low, p90=high, dispersion_source_url=record["source_url"],
                               dispersion_note="Deciles de respuestas; no son un intervalo de confianza del pronóstico")


def load_expectations(refrescar: bool = False, now: datetime | date | str | None = None) -> dict:
    """Carga últimas ediciones, historia y estado independiente de cada fuente.

    Una falla conserva la última consulta correcta y muestra ``cached``. El
    snapshot distribuido se identifica siempre como tal, nunca como descarga
    nueva. ``history`` sirve para revisar qué se sabía antes de un evento.
    """
    current = _now(now)
    path = _cache_path()
    seed = _read_json(SNAPSHOT_PATH)
    cache = _read_json(path)
    sources: dict[str, dict] = {}
    to_fetch = []
    states = {}
    for spec in TABLES:
        entry = cache.get("sources", {}).get(spec["id"])
        origin = "cache"
        if not _entry_is_valid(entry):
            entry = seed.get("sources", {}).get(spec["id"])
            origin = "snapshot"
        if _entry_is_valid(entry):
            sources[spec["id"]] = copy.deepcopy(entry)
        try:
            age = current - _now(entry["checked_at"])
            reusable = origin == "cache" and timedelta(0) <= age < CACHE_TTL
        except (KeyError, TypeError, ValueError):
            reusable = False
        states[spec["id"]] = {"origin": origin, "cached_reused": reusable}
        if refrescar or not reusable:
            to_fetch.append(spec)
    with ThreadPoolExecutor(max_workers=4) as executor:
        jobs = {executor.submit(_fetch_source, spec, current): spec for spec in to_fetch}
        for future in as_completed(jobs):
            spec = jobs[future]
            try:
                fetched = future.result()
                if not _entry_is_valid(fetched):
                    raise SourceFormatError("La fuente devolvió una estructura incompleta")
                sources[spec["id"]] = _merge_history(sources.get(spec["id"], {}), fetched, current)
                states[spec["id"]] = {"origin": "live", "cached_reused": False}
            except (requests.RequestException, SourceFormatError, ValueError, TypeError, KeyError, OSError) as exc:
                states[spec["id"]]["error"] = str(exc)[:260]

    history, statuses = [], []
    for spec in TABLES:
        state = states[spec["id"]]
        entry = sources.get(spec["id"], {})
        rows = copy.deepcopy(entry.get("observations", []))
        # Un now histórico no puede mostrar ediciones futuras del snapshot.
        allowed = []
        for row in rows:
            period = row["survey_period"]
            if period[:7] > current.astimezone(LOCAL_TZ).strftime("%Y-%m"):
                continue
            if len(period) == 10 and period > current.astimezone(LOCAL_TZ).date().isoformat():
                continue
            if row.get("published_at") and _now(row["published_at"]) > current:
                continue
            row["data_origin"] = state["origin"]
            row["fetched_at"] = row.get("retrieved_at", entry.get("checked_at"))
            allowed.append(row)
        rows = allowed
        history.extend(rows)
        latest = max((row["survey_period"] for row in rows), default=None)
        latest_rows = [row for row in rows if row["survey_period"] == latest]
        latest_publication = latest_rows[0]["publication_date"] if latest_rows else None
        if not rows:
            status, message = "unavailable", "Fuente no disponible; no se muestran valores inventados."
        elif state.get("error"):
            status = "cached"
            message = ("Snapshot verificado incluido con la app" if state["origin"] == "snapshot" else "Última descarga correcta")
            message += "; la consulta actual falló."
        elif state["origin"] == "snapshot":
            status, message = "cached", "Snapshot verificado incluido con la app."
        elif state.get("cached_reused"):
            status, message = "cached", "Última descarga correcta reutilizada dentro de 6 horas."
        else:
            status, message = "ok", "Cuadro oficial BDE consultado correctamente."
        statuses.append({"source_id": spec["id"], "source": spec["name"], "survey": spec["survey"],
                         "source_url": entry.get("source_url", urljoin(BASE_URL, spec["path"])),
                         "status": status, "message": message, "checked_at": current.isoformat(),
                         "latest_publication": latest_publication,
                         "last_success_at": entry.get("checked_at") if state["origin"] != "snapshot" else None,
                         "verified_on": seed.get("verified_at", "")[:10] if state["origin"] == "snapshot" else None,
                         "origin": state["origin"],
                         "stale": bool(state.get("error")) or state["origin"] == "snapshot",
                         "fallback_origin": "bundled_snapshot" if state["origin"] == "snapshot" else None,
                         "error": state.get("error"), "observations": len(latest_rows)})

    # Sólo se persisten descargas correctas, nunca estados vacíos por fallas.
    successful_sources = {key: value for key, value in sources.items() if states[key]["origin"] != "snapshot"}
    cache_warning = None
    if any(state["origin"] == "live" for state in states.values()):
        try:
            _atomic_write(path, {"schema_version": SCHEMA_VERSION, "sources": successful_sources})
        except (OSError, ValueError) as exc:
            cache_warning = f"Los datos se descargaron, pero no se pudo guardar el caché: {exc}"
    _enrich_verified_dispersion(history, seed)
    history = add_previous_values(history)
    latest_by_source = {}
    for observation in history:
        key, period = observation["source_id"], observation["survey_period"]
        latest_by_source[key] = max(latest_by_source.get(key, ""), period)
    observations = [row for row in history if row["survey_period"] == latest_by_source[row["source_id"]]]
    return {"observations": observations, "history": history, "source_status": statuses,
            "checked_at": current.isoformat(), "cache_warning": cache_warning,
            "methodology": [
                "EEE y EOF son encuestas: se muestran medianas, no probabilidades implícitas en precios.",
                "La EEE se publica después del IPC: no sirve como expectativa previa de ese mismo anuncio.",
                "Revisiones: sólo ediciones consecutivas con indicador, unidad y período objetivo comparables.",
                "Los deciles 1 y 9 miden dispersión de respuestas, no confianza del pronóstico.",
                "La BDE mensual no siempre identifica el día de publicación. La precisión se conserva.",
            ]}

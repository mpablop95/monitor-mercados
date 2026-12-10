"""Exportaciones autocontenidas del corte que el usuario está viendo."""
from __future__ import annotations

from datetime import datetime
from html import escape
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import pandas as pd


def safe_url(value: object) -> str | None:
    """Sólo enlaces web; nunca ejecutar contenido recibido desde una fuente."""
    value = str(value or "").strip()
    parsed = urlparse(value)
    return value if parsed.scheme in {"https", "http"} and parsed.netloc else None


def build_html_report(title: str, sections: list[dict], metadata: dict) -> bytes:
    """Cada sección acepta title, text, table y links. Todo texto se escapa."""
    esc = lambda value: escape(str(value), quote=True)
    details = "".join(f"<dt>{esc(k)}</dt><dd>{esc(v)}</dd>" for k, v in metadata.items())
    blocks = []
    for section in sections:
        content = f"<section><h2>{esc(section.get('title', ''))}</h2>"
        if section.get("text"):
            content += f"<p class='note'>{esc(section['text'])}</p>"
        frame = section.get("table")
        if isinstance(frame, pd.DataFrame):
            if frame.empty:
                content += "<p>Sin datos disponibles para este corte.</p>"
            else:
                frame = frame.loc[:, [c for c in frame.columns if not str(c).startswith("_")]]
                frame = frame.where(pd.notna(frame), float("nan"))
                content += frame.to_html(index=False, border=0, na_rep="N/D", escape=True,
                                         float_format=lambda v: f"{v:,.4f}".rstrip("0").rstrip("."))
        for link in section.get("links", []):
            url = safe_url(link.get("url"))
            if url:
                content += f'<p><a href="{esc(url)}" rel="noopener noreferrer">{esc(link.get("label", url))}</a></p>'
        blocks.append(content + "</section>")
    created = datetime.now(ZoneInfo("America/Santiago")).isoformat(timespec="seconds")
    doc = f"""<!doctype html>
<html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title><style>
body{{font-family:system-ui,Arial,sans-serif;max-width:1200px;margin:32px auto;padding:0 24px;color:#172438;background:#f5f7fb}}
h1{{font-size:28px}}h2{{font-size:20px;color:#15395c}}section{{background:white;padding:20px;margin:20px 0;border:1px solid #dbe2eb;border-radius:10px;overflow:auto}}
dl{{display:grid;grid-template-columns:minmax(130px,230px) 1fr;gap:6px 20px}}dt{{font-weight:600}}dd{{margin:0;overflow-wrap:anywhere}}
table{{border-collapse:collapse;width:100%;font-size:13px}}th,td{{padding:9px;border-bottom:1px solid #dbe2eb;text-align:left;vertical-align:top}}th{{background:#eef3f9}}
.note{{white-space:pre-wrap;line-height:1.55}}footer{{font-size:12px;color:#475569}}a{{color:#1461a8}}
@media print{{body{{margin:0;background:white}}section{{break-inside:avoid}}}}
</style></head><body><h1>{esc(title)}</h1><dl>{details}</dl>{''.join(blocks)}
<footer>Archivo generado: {esc(created)}. N/D indica ausencia de un dato o de una base comparable.
Las fechas de observación y de publicación pertenecen a sus fuentes. La fecha de generación no las reemplaza.
Las lecturas de mercado son mecanismos condicionales; no son una atribución cuantitativa de rentabilidad.</footer>
</body></html>"""
    return doc.encode("utf-8")


def csv_bytes(frame: pd.DataFrame) -> bytes:
    """CSV compatible con Excel en español, con protección ante fórmulas."""
    clean = frame.copy()
    for col in clean.select_dtypes(include=["object", "string"]).columns:
        clean[col] = clean[col].map(
            lambda v: "'" + v if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@")) else v
        )
    return clean.to_csv(index=False, sep=";", decimal=",", na_rep="N/D").encode("utf-8-sig")

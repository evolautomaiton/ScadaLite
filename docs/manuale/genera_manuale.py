"""Genera il manuale utente in PDF (e HTML) dai capitoli in Markdown di questa cartella.

    python docs/manuale/genera_manuale.py [--pdf FILE] [--html-only] [--no-images]

Passi:
  1. illustrazioni degli oggetti HMI, disegnate dalle classi vere (`illustrazioni.py`, offscreen);
  2. capitoli `capitoli/*.md` in ordine; i segnaposto `{{proprieta:<tipo oggetto>}}` e
     `{{impostazioni:<driver>}}` diventano tabelle generate dal codice, così proprietà e impostazioni
     restano allineate al programma; i blocchi `::: nota` / `::: attenzione` diventano riquadri;
  3. un unico HTML con copertina e indice (`build/manuale/manuale.html`);
  4. PDF stampato con Chrome/Chromium headless (`--pdf`, default `dist/Manuale_utente_scada-lite.pdf`).
Serve il pacchetto `markdown` (dipendenze di sviluppo) e, per il PDF, Chrome o Chromium.
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import os
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BUILD = ROOT / "build" / "manuale"
sys.path.insert(0, str(ROOT / "src"))

KINDS = {
    "str": "testo", "text": "testo su più righe", "int": "numero intero", "float": "numero", "bool": "sì / no",
    "color": "colore", "font": "carattere", "file": "file immagine", "series": "elenco di serie (tag e colore)",
    "page": "pagina", "macro": "macro", "recipe": "ricetta", "literal": "valore", "states": "elenco di stati",
    "pointers": "elenco di indicatori", "points": "vertici", "polyline": "punti", "animations": "animazioni",
    "password": "password",
}


# ---- tabelle generate dal codice -------------------------------------------------------------------
def _number(value: float) -> str:
    text = f"{value:g}" if isinstance(value, float) else str(value)
    return text.replace(".", ",")


def _default(value: object, kind: str) -> str:
    if value is None or value == "":
        return "vuoto"
    if isinstance(value, bool):
        return "sì" if value else "no"
    if isinstance(value, (int, float)):
        return _number(value)
    if kind == "color":
        return f'<span class="colore" style="background:{html.escape(str(value))}"></span> `{value}`'
    return f"`{value}`"


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def props_table(type_name: str) -> str:
    from hmi.widgets.base import WIDGET_TYPES
    import hmi.widgets  # noqa: F401  registra i tipi

    cls = WIDGET_TYPES[type_name]
    tag = {"bool": "Bool", "numeric": "numerico", "any": "qualunque", "none": "nessuno (facoltativo)"}.get(
        getattr(cls, "tag_kind", "any"), getattr(cls, "tag_kind", ""))
    if getattr(cls, "needs_writable", False):
        tag += ", scrivibile"
    width, height = getattr(cls, "default_size", (0, 0))
    rows = [f"*{cls.display_name}* · tag: {tag} · dimensioni iniziali {width} × {height} px", "",
            "| Proprietà | Tipo | Predefinito | Note |", "|---|---|---|---|"]
    for prop in cls.props_schema:
        kind = KINDS.get(prop.kind, prop.kind)
        note = prop.help
        if prop.choices:
            kind = "scelta"
            values = ", ".join(f"`{c}`" for c in prop.choices if c != "")
            note = f"{values}{' — ' + note if note else ''}"
        rows.append(f"| {_cell(prop.label)} | {kind} | {_cell(_default(prop.default, prop.kind))} | {_cell(note)} |")
    return "\n".join(rows)


def settings_table(driver: str) -> str:
    from scada_core.connections import DRIVERS

    info = DRIVERS[driver]
    if not info.fields:
        return f"La connessione (driver `{driver}`) non ha impostazioni: bastano nome e descrizione."
    rows = [f"Impostazioni della connessione (driver `{driver}`):", "",
            "| Impostazione | Chiave | Predefinito | Descrizione |", "|---|---|---|---|"]
    for item in info.fields:
        note = item.help
        if item.choices:
            values = ", ".join(f"`{c}`" for c in item.choices if c != "")
            note = f"{note}{'. ' if note else ''}Valori: {values}"
        default = "vuoto" if item.default in (None, "") else f"`{item.default}`"
        rows.append(f"| {_cell(item.label)} | `{item.key}` | {default} | {_cell(note)} |")
    return "\n".join(rows)


# ---- Markdown → HTML --------------------------------------------------------------------------------
def _boxes(text: str) -> str:
    """`::: nota` … `:::` → riquadro (il contenuto resta Markdown)."""
    def repl(match: re.Match[str]) -> str:
        kind, body = match.group(1), match.group(2)
        title = {"nota": "Nota", "attenzione": "Attenzione"}.get(kind, kind.title())
        return f'\n<div class="box {kind}" markdown="1">\n<p class="box-title">{title}</p>\n\n{body}\n</div>\n'
    return re.sub(r"^::: *(\w+)\s*\n(.*?)\n:::\s*$", repl, text, flags=re.S | re.M)


def _png_width(path: Path) -> int | None:
    try:
        with path.open("rb") as handle:
            head = handle.read(24)
        if head[:8] == b"\x89PNG\r\n\x1a\n":
            return struct.unpack(">I", head[16:20])[0]
    except OSError:
        pass
    return None


def _figures(body: str, images: Path) -> str:
    """Immagine da sola in un paragrafo → figura numerata con didascalia; PNG a doppia risoluzione
    mostrati a metà della larghezza in pixel."""
    counter = {"n": 0}

    def repl(match: re.Match[str]) -> str:
        tag = match.group(1)
        alt = re.search(r'alt="([^"]*)"', tag)
        src = re.search(r'src="([^"]*)"', tag)
        classes = re.search(r'class="([^"]*)"', tag)
        style = ""
        if src and src.group(1).endswith(".png"):
            width = _png_width(images / Path(src.group(1)).name)
            if width and not (classes and "largo" in classes.group(1)):
                style = f' style="width:{width / 2:.0f}px"'
        counter["n"] += 1
        caption = alt.group(1) if alt else ""
        css = classes.group(1) if classes else ""
        return (f'<figure class="{css}">{tag.replace("<img ", f"<img{style} ", 1)}'
                f'<figcaption><b>Figura {counter["n"]}.</b> {caption}</figcaption></figure>')

    return re.sub(r"<p>(<img [^>]*>)</p>", repl, body)


def build_html(images: Path, out_dir: Path = BUILD) -> Path:
    import markdown

    chapters = sorted((HERE / "capitoli").glob("*.md"))
    text = "\n\n".join(path.read_text(encoding="utf-8") for path in chapters)
    text = re.sub(r"\{\{proprieta:(\w+)\}\}", lambda m: props_table(m.group(1)), text)
    text = re.sub(r"\{\{impostazioni:(\w+)\}\}", lambda m: settings_table(m.group(1)), text)
    text = _boxes(text)
    md = markdown.Markdown(extensions=["tables", "attr_list", "fenced_code", "md_in_html", "toc", "sane_lists"],
                           extension_configs={"toc": {"toc_depth": "1-2"}})
    body = md.convert(text)
    body = _figures(body, images)
    toc = _toc(md.toc_tokens)
    version = _version()
    today = dt.date.today().strftime("%d/%m/%Y")
    page = TEMPLATE.format(css=(HERE / "stile.css").read_text(encoding="utf-8"), toc=toc, body=body,
                           version=html.escape(version), date=today)
    out = out_dir / "manuale.html"
    out.write_text(page, encoding="utf-8")
    return out


def _toc(tokens: list[dict]) -> str:
    items = []
    for number, chapter in enumerate(tokens, start=1):
        children = "".join(f'<li><a href="#{c["id"]}">{number}.{k} {c["name"]}</a></li>'
                           for k, c in enumerate(chapter.get("children", []), start=1))
        items.append(f'<li class="cap"><a href="#{chapter["id"]}">{number}. {chapter["name"]}</a>'
                     f'{"<ol>" + children + "</ol>" if children else ""}</li>')
    return "<ol class=\"indice\">" + "".join(items) + "</ol>"


def _version() -> str:
    try:
        return subprocess.run(["git", "-C", str(ROOT), "describe", "--always", "--dirty"], capture_output=True,
                              text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


TEMPLATE = """<!DOCTYPE html>
<html lang="it"><head><meta charset="utf-8"><title>scada-lite — Manuale utente</title>
<style>{css}</style></head>
<body>
<section class="copertina">
  <div class="marchio">scada-lite</div>
  <h1 class="titolo">Manuale utente</h1>
  <p class="sottotitolo">Installazione · Configurazione · Oggetti HMI · Driver · Collegamenti hardware</p>
  <p class="edizione">Versione {version} — {date}</p>
  <p class="copyright">Copyright © 2026 Frederic Alfano. Tutti i diritti riservati.</p>
</section>
<section class="sommario"><h2 class="no-num">Indice</h2>{toc}</section>
<main>{body}</main>
</body></html>
"""


# ---- PDF ------------------------------------------------------------------------------------------------
def find_chrome() -> str | None:
    candidates = [os.environ.get("CHROME", ""), "google-chrome", "google-chrome-stable", "chromium", "chromium-browser"]
    for name in candidates:
        if name and shutil.which(name):
            return shutil.which(name)
    return None


def print_pdf(source: Path, target: Path) -> None:
    chrome = find_chrome()
    if chrome is None:
        raise SystemExit("Chrome o Chromium non trovato: impossibile creare il PDF (variabile CHROME per indicarlo)")
    target.parent.mkdir(parents=True, exist_ok=True)
    profile = BUILD / "chrome-profile"
    cmd = [chrome, "--headless=new", "--disable-gpu", "--no-first-run", f"--user-data-dir={profile}",
           "--no-pdf-header-footer", "--generate-pdf-document-outline", f"--print-to-pdf={target}",
           "--virtual-time-budget=10000", source.as_uri()]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180)
    if not target.is_file() or target.stat().st_size < 10_000:
        raise SystemExit(f"PDF non creato: {target}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pdf", type=Path, default=ROOT / "dist" / "Manuale_utente_scada-lite.pdf")
    parser.add_argument("--html-only", action="store_true", help="solo build/manuale/manuale.html")
    parser.add_argument("--no-images", action="store_true", help="riusa le illustrazioni già generate")
    args = parser.parse_args()

    images = BUILD / "img"
    images.mkdir(parents=True, exist_ok=True)
    if not args.no_images:
        env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "QT_LOGGING_RULES": "qt.qpa.*=false"}
        subprocess.run([sys.executable, str(HERE / "illustrazioni.py"), str(images)], check=True, env=env,
                       stdout=subprocess.DEVNULL)
    for svg in (HERE / "img").glob("*"):
        shutil.copy2(svg, images / svg.name)
    page = build_html(images, BUILD)
    print(f"HTML: {page}")
    if not args.html_only:
        print_pdf(page, args.pdf.resolve())
        print(f"PDF:  {args.pdf}")


if __name__ == "__main__":
    main()

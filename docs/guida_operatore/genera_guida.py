"""Genera la guida breve in PDF per l'operatore: collegarsi da remoto passo per passo, con il codice
dell'app di autenticazione.

    python docs/guida_operatore/genera_guida.py [--pdf FILE] [--html-only]

- testo: `guida.md` (i titoli `##` sono i passi numerati);
- immagini: i disegni generici dell'app in `img/*.svg` e la schermata di accesso, fotografata con
  Chrome headless dalla vera pagina dell'accesso remoto (`web_remote/static`), con dati d'esempio;
- PDF stampato con Chrome/Chromium headless, come il manuale (`docs/manuale/genera_manuale.py`).
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BUILD = ROOT / "build" / "guida_operatore"
STATIC = ROOT / "src" / "web_remote" / "static"
sys.path.insert(0, str(HERE.parent / "manuale"))

import genera_manuale as manuale  # noqa: E402  (stesse funzioni: riquadri, figure, Chrome)

DEFAULT_PDF = ROOT / "dist" / "Guida_operatore_accesso_remoto.pdf"
EXAMPLE = {"login-user": "mario", "login-password": "password", "login-code": "482913"}


def login_page(target: Path) -> Path:
    """HTML con la sola schermata di accesso, presa da index.html e style.css, già compilata."""
    index = (STATIC / "index.html").read_text(encoding="utf-8")
    match = re.search(r'<section id="login" class="login hidden">.*?</section>', index, re.S)
    if match is None:
        raise SystemExit("schermata di accesso non trovata in index.html")
    section = match.group(0).replace('class="login hidden"', 'class="login"')
    section = section.replace('src="/static/icons/icon.svg"', f'src="{(STATIC / "icons" / "icon.svg").as_uri()}"')
    for field, value in EXAMPLE.items():
        section = re.sub(rf'(<input id="{field}"[^>]*?)>', rf'\1 value="{html.escape(value)}">', section, count=1)
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    target.write_text(f'<!DOCTYPE html><html lang="it"><head><meta charset="utf-8"><style>{css}</style></head>'
                      f"<body>{section}</body></html>", encoding="utf-8")
    return target


def screenshot(page: Path, target: Path, width: int = 400, height: int = 500) -> None:
    chrome = manuale.find_chrome()
    if chrome is None:
        raise SystemExit("Chrome o Chromium non trovato: impossibile fotografare la schermata di accesso")
    cmd = [chrome, "--headless=new", "--disable-gpu", "--no-first-run", f"--user-data-dir={BUILD / 'chrome-profile'}",
           "--hide-scrollbars", "--force-device-scale-factor=2", f"--window-size={width},{height}",
           f"--screenshot={target}", page.as_uri()]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
    if not target.is_file():
        raise SystemExit(f"schermata non creata: {target}")


TEMPLATE = """<!DOCTYPE html>
<html lang="it"><head><meta charset="utf-8"><title>scada-lite — Accesso remoto, guida per l'operatore</title>
<style>{css}</style></head>
<body>
<main>{body}</main>
<p class="piede" style="margin-top:8mm;color:#7f8c8d;font-size:8pt">Versione {version} — {date} ·
Copyright © 2026 Frederic Alfano. Tutti i diritti riservati.</p>
</body></html>
"""


def build_html(images: Path, out_dir: Path = BUILD) -> Path:
    import markdown

    text = manuale._boxes((HERE / "guida.md").read_text(encoding="utf-8"))
    md = markdown.Markdown(extensions=["tables", "attr_list", "md_in_html", "sane_lists"])
    body = manuale._figures(md.convert(text), images)
    body = re.sub(r"<figcaption><b>Figura \d+\.</b> ", "<figcaption>", body)   # guida breve: niente numeri
    page = TEMPLATE.format(css=(HERE / "stile.css").read_text(encoding="utf-8"), body=body,
                           version=html.escape(manuale._version()), date=dt.date.today().strftime("%d/%m/%Y"))
    out = out_dir / "guida.html"
    out.write_text(page, encoding="utf-8")
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pdf", type=Path, default=DEFAULT_PDF)
    parser.add_argument("--html-only", action="store_true", help="solo build/guida_operatore/guida.html")
    args = parser.parse_args()

    images = BUILD / "img"
    images.mkdir(parents=True, exist_ok=True)
    for svg in (HERE / "img").glob("*.svg"):
        shutil.copy2(svg, images / svg.name)
    if not args.html_only:
        screenshot(login_page(BUILD / "accesso.html"), images / "schermata_accesso.png")
    page = build_html(images, BUILD)
    print(f"HTML: {page}")
    if not args.html_only:
        manuale.print_pdf(page, args.pdf.resolve())
        print(f"PDF:  {args.pdf}")


if __name__ == "__main__":
    main()

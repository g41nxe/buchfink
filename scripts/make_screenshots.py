"""Nimmt die Bilder der README auf, hell und dunkel, Telefon und Schreibtisch.

    uv run python scripts/make_screenshots.py
    uv run python scripts/make_screenshots.py --book 155 --find overdrive:123

Voraussetzung: die Oberfläche läuft (``uv run ebw serve``, Port 8437). Die
Bilder zeigen die **echte** Oberfläche mit den echten Daten; ändert sich eine
Seite, sind sie mit einem Befehl neu gemacht. Es wird nur gelesen, nie geklickt.

Aufgenommen mit demselben Playwright, das die Browser-Tests benutzen, und im
Browser nach WebP gewandelt — eine Bildbibliothek nur dafür wäre zu viel.
"""

from __future__ import annotations

import argparse
import base64
import re
from pathlib import Path

from playwright.sync_api import Browser, Error, Page, Playwright, sync_playwright

TARGET = Path(__file__).resolve().parent.parent / "docs" / "bilder" / "readme"

#: Ansicht -> (Breite, Höhe, Maßstab). Doppelt aufgenommen, halb so groß gezeigt.
VIEWS = {"telefon": (390, 844, 2), "desktop": (1100, 690, 2)}
#: Welche Seite es in welcher Ansicht gibt. Aufnehmen nur mit der eigenen
#: Fassung des Vokabulars (`EBW_VOCABULARY_DIR`, #59): Urteil und Profil nennen
#: die Merkmale beim Namen.
SHOTS = {
    "telefon": ("home", "vorschlaege", "fund", "profil"),
    "desktop": ("home", "vorschlaege", "fund", "profil", "watchlist", "buch"),
}
#: Hier beginnt das Bild, nicht am Seitenanfang: das Urteil steht weiter unten.
FROM = {"fund": "h2:has-text('Bewertung')", "watchlist": "text=Reihen, denen du folgst"}

TO_WEBP = """async (png) => {
  const image = new Image();
  image.src = "data:image/png;base64," + png;
  await image.decode();
  const canvas = document.createElement("canvas");
  canvas.width = image.width;
  canvas.height = image.height;
  canvas.getContext("2d").drawImage(image, 0, 0);
  return canvas.toDataURL("image/webp", 0.86).split(",")[1];
}"""


def _browser(play: Playwright) -> Browser:
    """Chromium, wenn Playwright eins hat, sonst das installierte Edge."""
    try:
        return play.chromium.launch()
    except Error:
        return play.chromium.launch(channel="msedge")


def _best_find(page: Page, base: str) -> str:
    """Der erste Vorschlag — sortiert wird nach Übereinstimmung."""
    page.goto(f"{base}/suggestions?sort=stars")
    hit = re.search(r'href="(/discovery/[^"/]+/[^"/]+)"', page.content())
    if hit is None:
        raise SystemExit("kein Vorschlag da — die Fundseite braucht einen (--find)")
    return hit.group(1)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="http://localhost:8437")
    parser.add_argument("--book", help="Nummer des Buchs für die Buchseite", required=True)
    parser.add_argument("--find", help="Fund für die Fundseite, als quelle:nummer")
    options = parser.parse_args()

    with sync_playwright() as play:
        browser = _browser(play)
        helper = browser.new_page()
        find = (f"/discovery/{options.find.replace(':', '/')}" if options.find
                else _best_find(helper, options.base))
        paths = {"home": "/", "vorschlaege": "/suggestions", "fund": find, "profil": "/profile",
                 "watchlist": "/watchlist", "buch": f"/book/{options.book}"}
        for view, (width, height, scale) in VIEWS.items():
            for scheme, word in (("light", "hell"), ("dark", "dunkel")):
                context = browser.new_context(
                    viewport={"width": width, "height": height}, device_scale_factor=scale,
                    color_scheme=scheme, reduced_motion="reduce")
                page = context.new_page()
                for name in SHOTS[view]:
                    page.goto(options.base + paths[name], wait_until="load")
                    page.evaluate("document.fonts.ready")
                    if name in FROM:
                        page.locator(FROM[name]).first.evaluate(
                            "h => window.scrollTo(0, h.getBoundingClientRect().top + scrollY - 90)")
                    page.wait_for_timeout(400)
                    shot = base64.b64encode(page.screenshot()).decode()
                    data = base64.b64decode(helper.evaluate(TO_WEBP, shot))
                    file = TARGET / f"{view}-{name}-{word}.webp"
                    file.write_bytes(data)
                    print(f"{file.name}  {len(data) // 1024} KB")
                context.close()
        browser.close()


if __name__ == "__main__":
    main()

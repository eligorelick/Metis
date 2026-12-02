"""README screenshots of the running interface, at twice the pixel density so text stays sharp.

python tools/screenshots.py home|progress RUN_ID|report RUN_ID [--dark]   (the interface must be running)
python tools/screenshots.py comparison BEFORE_HTML AFTER_HTML OUTPUT_DIR
"""

from __future__ import annotations

import sys
from pathlib import Path

from playwright.sync_api import Browser, sync_playwright

ROOT = Path(__file__).resolve().parent.parent
BASE = "http://127.0.0.1:8642/"
DESKTOP = {"width": 1280, "height": 820}


def comparison(browser: Browser, before: Path, after: Path, out: Path) -> None:
    """Capture standalone reports at the same viewport sizes and print settings."""
    out.mkdir(parents=True, exist_ok=True)
    for label, file in (("before", before), ("after", after)):
        for profile, viewport, scale in (("desktop", DESKTOP, 2), ("phone", {"width": 390, "height": 844}, 3)):
            page = browser.new_page(viewport=viewport, device_scale_factor=scale, color_scheme="dark")
            page.goto(file.resolve().as_uri(), wait_until="load")
            page.evaluate("document.fonts.ready.then(() => true)")
            page.screenshot(path=str(out / f"{label}-{profile}.png"))
            if profile == "desktop":
                page.emulate_media(media="print")
                page.pdf(path=str(out / f"{label}-print.pdf"), format="Letter", display_header_footer=False)
            page.close()


def main(argv: list[str]) -> int:
    if argv[0] == "comparison":
        with sync_playwright() as p:
            browser = p.chromium.launch()
            comparison(browser, *(Path(arg) for arg in argv[1:]))
        return 0
    screen, run = argv[0], (argv[1] if len(argv) > 1 and not argv[1].startswith("--") else "")
    theme = "dark" if "--dark" in argv else "light"
    out = ROOT / "docs" / "screens" / f"{screen}{'-dark' if theme == 'dark' else ''}.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport=DESKTOP, device_scale_factor=2)
        page.add_init_script(f"localStorage.setItem('metis-workspace-theme', '{theme}')")
        if screen == "home":
            page.goto(BASE)
            page.locator(".entry").first.wait_for()
        elif screen == "progress":
            page.goto(f"{BASE}#/run/{run}")
            page.locator(".steps li").first.wait_for()
        else:
            page.goto(f"{BASE}#/report/{run}")
            page.locator("#toc a").first.wait_for()
            frame = next(f for f in page.frames if "-report.html" in f.url)
            target = next(
                (i for i, t in enumerate(page.locator("#toc a").all_inner_texts()) if t == "Financial results"), 1
            )
            page.locator("#toc a").nth(target).click()
            page.wait_for_timeout(1200)
            sentence = frame.locator("#financials ~ p .s").first
            sentence.click()
            frame.locator(".panel.open").wait_for()
        page.wait_for_timeout(700)
        page.screenshot(path=str(out))
        browser.close()
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

"""Contrast of the rendered report text, link and focus colors on screen and paper."""

import re

import pytest
from test_app import browser as browser

from metis_lite import brand, report


def _luminance(color: str) -> float:
    rgb = [int(channel) / 255 for channel in re.findall(r"\d+", color)]
    channels = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in rgb]
    return sum(x * weight for x, weight in zip(channels, (0.2126, 0.7152, 0.0722), strict=True))


@pytest.mark.parametrize(("theme", "media"), [("dark", "screen"), ("light", "screen"), ("dark", "print")])
def test_report_text_contrast(browser, theme, media):
    page = browser.new_page()
    try:
        page.emulate_media(media=media)
        page.set_content(
            f'<html data-theme="{theme}"><style>{report.CSS}{brand.PALETTE}</style><main><a href="#">Source</a></main></html>'
        )
        palette = page.evaluate("""() => {
            const sample = document.createElement("span");
            document.body.append(sample);
            return Object.fromEntries(["paper","surface","ink","muted","accent","stop","border"].map(name => {
                sample.style.color = "var(--" + name + ")";
                return [name, getComputedStyle(sample).color];
            }));
        }""")
        assert page.locator("a").evaluate("(el) => getComputedStyle(el).color") == palette["accent"]
        if media == "print" or theme == "dark":
            assert palette["paper"] == ("rgb(255, 255, 255)" if media == "print" else "rgb(0, 0, 0)")
        for background in ("paper", "surface"):
            low, high = sorted(map(_luminance, (palette[background], palette["border"])))
            assert (high + 0.05) / (low + 0.05) >= 3, (theme, media, background, "control border")
            for text in ("ink", "muted", "accent", "stop"):
                low, high = sorted(map(_luminance, (palette[background], palette[text])))
                assert (high + 0.05) / (low + 0.05) >= 4.5, (theme, media, background, text)
    finally:
        page.close()

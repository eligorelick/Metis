"""Contrast of the report's text and focus colors on both surfaces."""

import re

import pytest

from metis_lite.report import CSS


def _luminance(color: str) -> float:
    rgb = [int(color[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    channels = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in rgb]
    return sum(x * weight for x, weight in zip(channels, (0.2126, 0.7152, 0.0722), strict=True))


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_report_text_contrast(theme):
    tokens = re.findall(r"--([\w-]+):light-dark\(#([\da-f]{6}),\s*#([\da-f]{6})\)", CSS)
    palette = {name: _luminance(light if theme == "light" else dark) for name, light, dark in tokens}
    assert set(palette) >= {"bg", "surface", "ink", "muted", "accent", "neg"}
    for background in ("bg", "surface"):
        for text in ("ink", "muted", "accent", "neg"):
            low, high = sorted((palette[background], palette[text]))
            ratio = (high + 0.05) / (low + 0.05)
            assert ratio >= 4.5, (theme, text, background, ratio)

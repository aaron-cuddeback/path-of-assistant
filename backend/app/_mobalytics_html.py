"""Linear-time HTML text stripping and __PRELOADED_STATE__ extraction for Mobalytics pages."""

from __future__ import annotations

import json
from html.parser import HTMLParser

_PRELOADED_MARKER = "window.__PRELOADED_STATE__"


class _HtmlTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def strip_html_linear(body: str) -> str:
    parser = _HtmlTextExtractor()
    parser.feed(body)
    parser.close()
    return " ".join(" ".join(parser.parts).split())[:800]


def _brace_after_marker(html: str, after: int) -> int | None:
    eq = html.find("=", after)
    brace = html.find("{", eq + 1)
    if brace == -1:
        return None
    return brace if not html[eq + 1 : brace].strip() else None


def _find_preloaded_brace(html: str) -> int | None:
    last_eq = html.rfind("=")
    if last_eq == -1:
        return None
    pos = html.find(_PRELOADED_MARKER, 0, last_eq)
    while pos != -1:
        after = pos + len(_PRELOADED_MARKER)
        if (brace := _brace_after_marker(html, after)) is not None:
            return brace
        pos = html.find(_PRELOADED_MARKER, after, last_eq)
    return None


def extract_preloaded_state(html: str) -> object:
    brace = _find_preloaded_brace(html)
    if brace is None:
        raise ValueError("Could not find build data (__PRELOADED_STATE__) on this Mobalytics page.")
    parsed, _end = json.JSONDecoder().raw_decode(html, brace)
    return parsed

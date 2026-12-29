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


def _skip_ws(html: str, idx: int) -> int:
    n = len(html)
    while idx < n and html[idx].isspace():
        idx += 1
    return idx


def _match_char_after_ws(html: str, idx: int, ch: str) -> int | None:
    pos = _skip_ws(html, idx)
    return pos if html[pos : pos + 1] == ch else None


def _brace_after_marker(html: str, after: int) -> int | None:
    eq = _match_char_after_ws(html, after, "=")
    return None if eq is None else _match_char_after_ws(html, eq + 1, "{")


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

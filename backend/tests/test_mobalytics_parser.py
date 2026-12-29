from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from types import SimpleNamespace

import httpx
import pytest

from app import mobalytics_parser
from app.mobalytics_parser import (
    MOBALYTICS_BLOCKED_MESSAGE,
    SLOT_ORDER,
    MobalyticsBlockedError,
    _collect_rich_text,
    _extract_item,
    _extract_skills,
    _extract_slug_label,
    _is_bot_challenge,
    _resolve_passive_nodes,
    _validate_mobalytics_url,
    fetch_and_parse_mobalytics_build,
    parse_mobalytics_html,
)

BUILD_URL = "https://mobalytics.gg/poe-2/builds/example-frost-build"


class _MemoryCache:
    def __init__(self, initial: dict[str, dict[str, object]] | None = None) -> None:
        self.store: dict[str, dict[str, object]] = dict(initial or {})
        self.set_calls: list[tuple[str, dict[str, object]]] = []

    def make_key(self, namespace: str, raw: str) -> str:
        return f"{namespace}:{raw}"

    async def get(self, key: str) -> dict[str, object] | None:
        return self.store.get(key)

    async def set(self, key: str, value: dict[str, object]) -> None:
        self.set_calls.append((key, value))
        self.store[key] = value


def _wrap_preloaded_html(state: dict[str, object]) -> str:
    payload = json.dumps(state)
    return f"<html><head><script>window.__PRELOADED_STATE__ = {payload};</script></head><body></body></html>"


def _make_state(doc: dict[str, object]) -> dict[str, object]:
    return {
        "poe2State": {
            "apollo": {
                "graphqlV2": {
                    "queries": [
                        {"state": {"data": ["ignore-non-dict", {"game": {}}]}},
                        {
                            "state": {
                                "data": [
                                    {
                                        "game": {
                                            "documents": {
                                                "userGeneratedDocumentBySlug": {
                                                    "data": doc,
                                                }
                                            }
                                        }
                                    }
                                ]
                            }
                        },
                    ]
                }
            }
        }
    }


def _fake_passive_tree() -> SimpleNamespace:
    nodes: dict[str, dict[str, object]] = {
        "100": {"name": "Chaos Inoculation", "isKeystone": True, "stats": ["Maximum Life becomes 1"]},
    }
    for i in range(45):
        nodes[str(200 + i)] = {"name": f"Notable {i}", "isNotable": True, "stats": [f"+{i}% Damage"]}
    nodes["999"] = {"name": "Small Travel Node", "stats": ["+5 to Intelligence"]}

    tree_obj = SimpleNamespace(
        nodes=nodes,
        class_start_ids={"witch": "1", "monk": "2"},
        ascendancy_to_class={"lich": "witch", "invoker": "monk"},
        canonical_id=lambda nid: "100" if nid == "alt-100" else nid,
    )
    tree_obj.for_character = lambda _cls="", _asc="": tree_obj
    return tree_obj


def _patch_mock_transport(
    monkeypatch: pytest.MonkeyPatch,
    handler: object,
) -> list[str]:
    requested: list[str] = []
    real_client = httpx.AsyncClient

    def tracking_handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        assert callable(handler)
        resp = handler(request)
        assert isinstance(resp, httpx.Response)
        return resp

    transport = httpx.MockTransport(tracking_handler)

    def make_client(**kwargs: object) -> httpx.AsyncClient:
        timeout = kwargs.get("timeout", 30.0)
        follow = kwargs.get("follow_redirects", True)
        headers = kwargs.get("headers")
        return real_client(
            transport=transport,
            timeout=timeout if isinstance(timeout, (int, float)) else 30.0,
            follow_redirects=bool(follow),
            headers=headers if isinstance(headers, dict) else None,
        )

    monkeypatch.setattr(mobalytics_parser.httpx, "AsyncClient", make_client)
    return requested


def test_validate_mobalytics_url_accepts_valid_and_rejects_invalid() -> None:
    assert _validate_mobalytics_url(f"  {BUILD_URL}  ") == BUILD_URL
    with pytest.raises(ValueError, match="valid https://mobalytics.gg"):
        _validate_mobalytics_url("http://www.mobalytics.gg/poe-2/builds/test")
    with pytest.raises(ValueError, match="valid https://mobalytics.gg"):
        _validate_mobalytics_url("https://user:pass@mobalytics.gg:9999/poe-2/builds/x")
    with pytest.raises(ValueError, match="valid https://mobalytics.gg"):
        _validate_mobalytics_url("ftp://mobalytics.gg/poe-2/builds/x")
    with pytest.raises(ValueError, match="Only mobalytics.gg"):
        _validate_mobalytics_url("https://example.com/poe-2/builds/x")
    with pytest.raises(ValueError, match="poe-2"):
        _validate_mobalytics_url("https://mobalytics.gg/diablo-4/builds/x")
    with pytest.raises(ValueError, match="poe-2"):
        _validate_mobalytics_url("https://mobalytics.gg/poe-2/builds/../admin")


def test_extract_slug_label_variants() -> None:
    assert _extract_slug_label(None) == ""
    assert _extract_slug_label("") == ""
    assert _extract_slug_label("two-hand_maces") == "Two Hand Maces"
    assert _extract_slug_label("  body-armour  ") == "Body Armour"


def _weapon_set1_payload() -> dict[str, object]:
    return {
        "set1": {
            "uniqueItem": {
                "slug": "storm-blade",
                "itemClassSlug": "one-hand_swords",
                "isUnique": True,
                "iconUrl": "https://example.com/weapon.png",
                "stats": [
                    {"name": "Physical Damage", "value": "50-80"},
                    {"name": "Attacks", "value": ""},
                    {"name": "", "value": "1.5"},
                    {"name": "", "value": ""},
                    "+10% Quality",
                    42,
                ],
                "modifiers": ["  +50 to Life  ", "   ", {"text": " +20% Fire Res "}],
                "explicitDescriptions": [{"description": "Adds 5 Cold Damage"}, {"name": "Shocking"}],
                "implicitDescriptions": [{}, "ignored-check", 123],
            },
            "runes": [
                {"name": "Iron Rune"},
                {"slug": "storm-rune"},
                {},
                "Soul Core",
                99,
            ],
        }
    }


def test_extract_item_handles_weapon_set1_stats_mods_and_runes() -> None:
    assert _extract_item("helmet", "not-a-dict") is None
    assert _extract_item("helmet", {"stats": []}) is None

    item = _extract_item("mainHand", _weapon_set1_payload())
    assert item is not None
    assert item["slot"] == "mainHand"
    assert item["slot_label"] == "Main Hand"
    assert item["name"] == "Storm Blade"
    assert item["item_class"] == "One Hand Swords"
    assert item["is_unique"] is True
    assert item["rarity"] == "Unique"
    assert item["icon_url"] == "https://example.com/weapon.png"
    assert item["stats"] == ["Physical Damage: 50-80", "Attacks", "1.5", "+10% Quality"]
    assert item["modifiers"] == [
        "+50 to Life",
        "+20% Fire Res",
        "Adds 5 Cold Damage",
        "Shocking",
        "ignored-check",
    ]
    assert item["runes"] == ["Iron Rune", "Storm Rune", "Soul Core"]


def test_extract_item_handles_weapon_set2_and_flat_slots() -> None:
    set2_item = _extract_item(
        "offHand",
        {
            "set2": {
                "iconURL": "https://example.com/shield.png",
                "stats": "not-a-list",
                "runes": "not-a-list",
            }
        },
    )
    assert set2_item is not None
    assert set2_item["name"] == "Unknown Item"
    assert set2_item["rarity"] == "Rare / Base"
    assert set2_item["stats"] == []
    assert set2_item["runes"] == []

    flat_item = _extract_item("customSlot", {"commonItem": {"name": "Plain Helm"}})
    assert flat_item is not None
    assert flat_item["slot_label"] == "customSlot"
    assert flat_item["name"] == "Plain Helm"


def test_extract_skills_filters_defaults_and_maps_supports() -> None:
    assert _extract_skills(None) == []
    assert _extract_skills({"gems": "not-a-list"}) == []

    skills = _extract_skills(
        {
            "gems": [
                "not-a-dict",
                {"activeSkill": "bad"},
                {"activeSkill": {"name": "Punch"}},
                {"activeSkill": {"name": "Bow Shot"}},
                {"activeSkill": {"name": ""}},
                {
                    "activeSkill": {
                        "gemSlug": "lightning-arrow",
                        "gemIconURL": "https://example.com/la.png",
                    },
                    "subSkills": [
                        "skip",
                        {"name": ""},
                        {"name": "Chain", "iconURL": "https://example.com/chain.png"},
                        {"gemSlug": "fork-support", "gemIconURL": "https://example.com/fork.png"},
                    ],
                },
            ]
        }
    )
    assert skills == [
        {
            "name": "Lightning Arrow",
            "icon_url": "https://example.com/la.png",
            "gem_icon_url": "https://example.com/la.png",
            "supports": [
                {"name": "Chain", "icon_url": "https://example.com/chain.png"},
                {"name": "Fork Support", "icon_url": "https://example.com/fork.png"},
            ],
        }
    ]


def test_resolve_passive_nodes_empty_and_populated(monkeypatch: pytest.MonkeyPatch) -> None:
    empty = {"total_selected": 0, "selected_ids": [], "keystones": [], "notables": []}
    assert _resolve_passive_nodes(None) == empty
    assert _resolve_passive_nodes({}) == empty
    assert _resolve_passive_nodes({"mainTree": {"selectedSlugs": []}}) == empty
    assert _resolve_passive_nodes({"mainTree": {"selectedSlugs": "bad"}}) == empty

    monkeypatch.setattr(mobalytics_parser, "get_passive_tree", _fake_passive_tree)
    slugs = ["node-alt-100", "node-missing", "node-999", *[f"node-{200 + i}" for i in range(45)]]
    resolved = _resolve_passive_nodes({"mainTree": {"selectedSlugs": slugs}}, class_name="Witch", ascendancy="Lich")
    assert resolved["total_selected"] == len(slugs)
    selected_ids = resolved["selected_ids"]
    keystones = resolved["keystones"]
    notables = resolved["notables"]
    assert isinstance(selected_ids, list) and selected_ids[0] == "100"
    assert keystones == [{"id": "100", "name": "Chaos Inoculation", "stats": ["Maximum Life becomes 1"]}]
    assert isinstance(notables, list) and len(notables) == 40


def test_collect_rich_text_strips_html_and_truncates() -> None:
    blocks: list[object] = [
        "skip",
        {"__typename": "OtherWidget", "data": {"simplifiedContent": "ignore"}},
        {"__typename": "NgfDocumentCmWidgetRichTextSimplifiedV2", "data": {"simplifiedContent": "   "}},
        {
            "__typename": "NgfDocumentCmWidgetRichTextSimplifiedV2",
            "data": {"title": "Leveling", "simplifiedContent": "<p>Use <b>Spark</b>   early.</p>"},
        },
        {
            "__typename": "NgfDocumentCmWidgetRichTextSimplifiedV2",
            "data": {"simplifiedContent": "<span>" + ("word " * 300) + "</span>"},
        },
        *[
            {
                "__typename": "NgfDocumentCmWidgetRichTextSimplifiedV2",
                "data": {"title": f"S{i}", "simplifiedContent": "x" * 900},
            }
            for i in range(5)
        ],
    ]
    notes = _collect_rich_text(blocks)
    assert notes.startswith("**Leveling:** Use Spark early.\n")
    assert len(notes) == 3500
    assert "<p>" not in notes and "<b>" not in notes


def test_parse_mobalytics_html_errors() -> None:
    with pytest.raises(ValueError, match="__PRELOADED_STATE__"):
        parse_mobalytics_html("<html><body>No state here</body></html>", BUILD_URL)

    with pytest.raises(json.JSONDecodeError):
        parse_mobalytics_html("<script>window.__PRELOADED_STATE__ = {broken};</script>", BUILD_URL)

    empty_state: dict[str, object] = {
        "poe2State": {"apollo": {"graphqlV2": {"queries": [{"state": {"data": [{}]}}]}}}
    }
    with pytest.raises(ValueError, match="No valid PoE 2 Mobalytics build document"):
        parse_mobalytics_html(_wrap_preloaded_html(empty_state), BUILD_URL)


def _sample_multi_variant_doc() -> dict[str, object]:
    return {
        "author": {"name": "Guide Author"},
        "seo": {"title": "SEO Frost Lich"},
        "slugifiedName": "slug-fallback",
        "tags": {"data": [{"name": "Lich"}, {"name": ""}, "skip"]},
        "content": [
            {
                "__typename": "NgfDocumentCmWidgetContentVariantsV1",
                "data": {"childrenVariants": [{"id": "v1", "title": "Mapping"}, {"id": "v2"}]},
            },
            {
                "__typename": "NgfDocumentCmWidgetRichTextSimplifiedV2",
                "data": {"title": "Overview", "simplifiedContent": "<p>Freeze everything.</p>"},
            },
        ],
        "data": {
            "buildVariants": {
                "values": [
                    "skip-non-dict",
                    {
                        "id": "v1",
                        "equipment": {
                            "boots": {"commonItem": {"name": "Fast Boots"}},
                            "helmet": {"commonItem": {}},
                            "mainHand": {"commonItem": {"name": "Frost Wand"}},
                        },
                        "skillGems": {
                            "gems": [{"activeSkill": {"name": "Spark"}}],
                            "gemRequirements": {"int": 120},
                        },
                        "passiveTree": {"mainTree": {"selectedSlugs": ["node-alt-100"]}},
                    },
                    {"id": "v2", "equipment": "not-a-dict"},
                    {"id": "v3", "equipment": {}},
                ]
            }
        },
    }


def test_parse_mobalytics_html_multi_variant(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mobalytics_parser, "get_passive_tree", _fake_passive_tree)
    parsed = parse_mobalytics_html(_wrap_preloaded_html(_make_state(_sample_multi_variant_doc())), BUILD_URL)
    assert parsed["url"] == BUILD_URL
    assert parsed["title"] == "SEO Frost Lich"
    assert parsed["author"] == "Guide Author"
    assert parsed["tags"] == ["Lich"]
    assert parsed["class_name"] == "Witch"
    assert parsed["ascendancy"] == "Lich"
    assert parsed["guide_notes"] == "**Overview:** Freeze everything."

    variants = parsed["variants"]
    assert isinstance(variants, list) and len(variants) == 3
    assert [v["title"] for v in variants] == ["Mapping", "Default", "Variant 3"]
    v1_items = variants[0]["items"]
    assert [it["slot"] for it in v1_items] == [
        slot for slot in SLOT_ORDER if slot in {"mainHand", "boots"}
    ]
    assert variants[0]["gem_requirements"] == {"int": 120}
    assert variants[1]["items"] == []


def test_parse_mobalytics_html_title_and_variant_fallbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mobalytics_parser, "get_passive_tree", _fake_passive_tree)
    minimal_doc: dict[str, object] = {
        "slugifiedName": "slug-only-title",
        "data": {"buildVariants": {"values": [{"id": "solo"}]}},
    }
    minimal = parse_mobalytics_html(_wrap_preloaded_html(_make_state(minimal_doc)), BUILD_URL)
    assert minimal["title"] == "Slug Only Title"
    assert minimal["variants"][0]["title"] == "Main Build"

    untitled_doc: dict[str, object] = {"data": {"buildVariants": {"values": []}}}
    untitled = parse_mobalytics_html(_wrap_preloaded_html(_make_state(untitled_doc)), BUILD_URL)
    assert untitled["title"] == "Mobalytics PoE 2 Build"


def test_is_bot_challenge_detection() -> None:
    assert _is_bot_challenge(httpx.Response(200, text="Just a moment")) is False
    assert _is_bot_challenge(httpx.Response(404, headers={"server": "cloudflare"}, text="Not found")) is False
    assert _is_bot_challenge(httpx.Response(429, headers={"cf-mitigated": "challenge"}, text="")) is True
    assert _is_bot_challenge(httpx.Response(403, text="<title>Attention Required</title>")) is True
    assert _is_bot_challenge(httpx.Response(503, headers={"server": "cloudflare"}, text="Busy")) is False
    assert _is_bot_challenge(httpx.Response(403, headers={"server": "cloudflare"}, text="Blocked")) is True

    class _UnreadStream(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b""

    unread = httpx.Response(503, stream=_UnreadStream())
    assert _is_bot_challenge(unread) is False


def test_fetch_and_parse_mobalytics_build_with_mock_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mobalytics_parser, "get_passive_tree", _fake_passive_tree)
    mem_cache = _MemoryCache()
    monkeypatch.setattr(mobalytics_parser, "cache", mem_cache)

    valid_doc: dict[str, object] = {
        "data": {"name": "Cached Test Build", "buildVariants": {"values": [{"id": "v1"}]}},
    }
    html = _wrap_preloaded_html(_make_state(valid_doc))
    requested = _patch_mock_transport(monkeypatch, lambda _req: httpx.Response(200, text=html))

    first = asyncio.run(fetch_and_parse_mobalytics_build(BUILD_URL))
    assert first["title"] == "Cached Test Build"
    assert first["cached"] is False
    assert requested == [BUILD_URL]
    assert len(mem_cache.set_calls) == 1

    # Second call hits cache and makes no additional request.
    second = asyncio.run(fetch_and_parse_mobalytics_build(BUILD_URL))
    assert second["title"] == "Cached Test Build"
    assert second["cached"] is True
    assert requested == [BUILD_URL]


@pytest.mark.parametrize(
    "response, exc_type, match",
    [
        (httpx.Response(403, headers={"cf-mitigated": "challenge"}, text=""), MobalyticsBlockedError, MOBALYTICS_BLOCKED_MESSAGE[:20]),
        (httpx.Response(404, text="Missing"), httpx.HTTPStatusError, "404"),
        (httpx.Response(200, text=""), ValueError, "Could not fetch HTML"),
    ],
)
def test_fetch_and_parse_mobalytics_build_errors_not_cached(
    monkeypatch: pytest.MonkeyPatch,
    response: httpx.Response,
    exc_type: type[BaseException],
    match: str,
) -> None:
    mem_cache = _MemoryCache()
    monkeypatch.setattr(mobalytics_parser, "cache", mem_cache)
    _patch_mock_transport(monkeypatch, lambda _req: response)

    with pytest.raises(exc_type, match=match):
        asyncio.run(fetch_and_parse_mobalytics_build(BUILD_URL))
    assert mem_cache.set_calls == []

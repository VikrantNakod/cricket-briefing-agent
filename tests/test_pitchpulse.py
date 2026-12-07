from datetime import date, datetime, timezone
import time
import pytest
import pydantic_ai.models
from pydantic_ai import ModelRetry
from pydantic_ai.models.test import TestModel
from starlette.testclient import TestClient

from agent import curator
from agent.cricket_agent import cricket_agent
from agent.curator import BriefStory, DailyBrief, verify_brief_grounding
from app import web
from ingestion.boards import _is_valid_headline
from mcp_server import server as mcp_srv
from storage.db import CricketStore

# Hard guardrail: block any real LLM network calls during pytest runs
pydantic_ai.models.ALLOW_MODEL_REQUESTS = False


@pytest.fixture
def temp_store(tmp_path) -> CricketStore:
    """Isolated temporary DuckDB populated with media, official board, score, and weather rows."""
    db = CricketStore(db_path=tmp_path / "test_cricket.duckdb")
    now = datetime.now(timezone.utc).isoformat()
    today = date.today().isoformat()

    db.upsert_live_scores(
        [
            {
                "match_id": "m1",
                "title": "South Australia vs Queensland, Sheffield Shield",
                "summary": "Weatherald hits 148 in Adelaide.",
                "url": "https://www.espncricinfo.com/match/m1",
                "fetched_at": now,
            }
        ]
    )
    db.upsert_news(
        [
            {
                "article_id": "bcci-1",
                "title": "India squads for white-ball series against Sri Lanka announced",
                "summary": "Official BCCI press release for India vs Sri Lanka white-ball series.",
                "published": "Fri, 04 Dec 2026 13:23:00 GMT",
                "url": "https://bcci.tv/news/ind-sl-squads-2026",
                "source": "BCCI Official",
                "source_tier": "official_board",
                "fetched_at": now,
            },
            {
                "article_id": "slc-1",
                "title": "Sri Lanka Tour of India 2026 - Tour Schedule",
                "summary": "Official SLC release confirming December 2026 ODI and T20I tour.",
                "published": "Thu, 03 Dec 2026 10:00:00 GMT",
                "url": "https://srilankacricket.lk/news/ind-tour-2026",
                "source": "SLC Official",
                "source_tier": "official_board",
                "fetched_at": now,
            },
            {
                "article_id": "espn-1",
                "title": "India leave out Sanju Samson for Sri Lanka T20Is",
                "summary": "Selectors weigh Samson omission and Vaibhav Sooryavanshi rise.",
                "published": "Fri, 04 Dec 2026 15:00:00 GMT",
                "url": "https://www.espncricinfo.com/story/samson-sl-2026",
                "source": "ESPNcricinfo",
                "source_tier": "media",
                "fetched_at": now,
            },
            {
                "article_id": "espn-2",
                "title": "ECB blocks NOCs for Afghanistan Premier League",
                "summary": "Eight English players denied NOCs following legal advice.",
                "published": "Sat, 05 Dec 2026 11:00:00 GMT",
                "url": "https://www.espncricinfo.com/story/ecb-apl-nocs",
                "source": "ESPNcricinfo",
                "source_tier": "media",
                "fetched_at": now,
            },
            {
                "article_id": "espn-3",
                "title": "Ash Gardner stars as Sixers win WBBL title",
                "summary": "Sydney Sixers end WBBL drought in dramatic final.",
                "published": "Sun, 06 Dec 2026 09:00:00 GMT",
                "url": "https://www.espncricinfo.com/story/wbbl-final-2026",
                "source": "ESPNcricinfo",
                "source_tier": "media",
                "fetched_at": now,
            },
        ]
    )
    db.upsert_weather(
        {
            "city": "Visakhapatnam",
            "country": "India",
            "timezone": "Asia/Kolkata",
            "forecast": [
                {
                    "date": today,
                    "temp_max_c": 29.5,
                    "temp_min_c": 21.0,
                    "rain_prob_pct": 10,
                    "rain_mm": 0.0,
                    "wind_max_kmh": 14.2,
                }
            ],
        },
        now,
    )
    return db


def _make_story(rank: int, url: str, source_tier: str = "media") -> BriefStory:
    return BriefStory(
        rank=rank,
        tag="Squad News",
        headline=f"Headline {rank}",
        takeaway=f"Grounded takeaway for story {rank}.",
        source_url=url,
        source_name="Spoofed Source",
        source_tier=source_tier,  # type: ignore[arg-type]
        follow_up_chips=["Chip one?", "Chip two?"],
    )


def test_store_metadata_and_idempotent_upserts(temp_store: CricketStore):
    meta = temp_store.get_url_metadata()
    assert meta["https://bcci.tv/news/ind-sl-squads-2026"] == {
        "source": "BCCI Official",
        "source_tier": "official_board",
    }
    assert meta["https://www.espncricinfo.com/story/samson-sl-2026"]["source_tier"] == "media"
    assert "https://www.espncricinfo.com/match/m1" in meta


@pytest.mark.parametrize(
    "headline,expected",
    [
        ("India squads for white-ball series against SL announced", True),
        ("Harshitha Samarawickrama Appointed Sri Lanka Women Captain", True),
        ("Muhammad Kamal | Pakistan Cricket Board | Powered by Crickslab", False),
        ("Baroda vs Andhra, Final | Match Centre", False),
        ("Kalam Siddiki Aleen", False),
        ("- England and Wales Cricket Board (ECB)", False),
    ],
)
def test_board_headline_noise_filter(headline: str, expected: bool):
    assert _is_valid_headline(headline) is expected


def test_mcp_search_prioritizes_official_boards_and_fallbacks(temp_store: CricketStore, monkeypatch):
    monkeypatch.setattr(mcp_srv, "store", temp_store)

    t0 = time.perf_counter()
    res = mcp_srv.search_cricket_news(["Sri Lanka", "India"])
    elapsed_ms = (time.perf_counter() - t0) * 1000

    assert elapsed_ms < 250.0
    assert res["match_mode"] == "AND"
    assert len(res["matching_news"]) >= 3
    # Official board releases must sort ahead of media articles
    assert res["matching_news"][0]["source_tier"] == "official_board"

    official_only = mcp_srv.search_cricket_news(["Sri Lanka", "India"], official_only=True)
    assert all(a["source_tier"] == "official_board" for a in official_only["matching_news"])

    # Multi-keyword AND with one missing term should gracefully trigger OR_fallback
    fallback = mcp_srv.search_cricket_news(["Samson", "NonExistentTokenXYZ"])
    assert fallback["match_mode"] == "OR_fallback"
    assert len(fallback["matching_news"]) == 1


def test_curator_validator_blocks_hallucinations_and_stamps_canonical_tier(
    temp_store: CricketStore, monkeypatch
):
    monkeypatch.setattr(curator, "store", temp_store)

    valid_urls = [
        "https://bcci.tv/news/ind-sl-squads-2026",
        "https://srilankacricket.lk/news/ind-tour-2026",
        "https://www.espncricinfo.com/story/samson-sl-2026",
        "https://www.espncricinfo.com/story/ecb-apl-nocs",
        "https://www.espncricinfo.com/story/wbbl-final-2026",
    ]

    # 1. Valid URLs pass AND validator deterministically overwrites spoofed source_name/tier
    good_brief = DailyBrief(
        editor_note="Big day in international cricket.",
        stories=[_make_story(i + 1, u, source_tier="media") for i, u in enumerate(valid_urls)],
        weather_alerts=["Visakhapatnam: Clear, 29.5°C"],
    )
    verified = verify_brief_grounding(None, good_brief)  # type: ignore[arg-type]
    assert verified.stories[0].source_name == "BCCI Official"
    assert verified.stories[0].source_tier == "official_board"
    assert verified.stories[2].source_name == "ESPNcricinfo"
    assert verified.stories[2].source_tier == "media"

    # 2. Hallucinated URL triggers ModelRetry
    bad_url_brief = DailyBrief(
        editor_note="Hallucinated citation test.",
        stories=[_make_story(1, "https://fake-cricket-site.example/invented")]
        + [_make_story(i + 2, u) for i, u in enumerate(valid_urls[:4])],
    )
    with pytest.raises(ModelRetry, match="invalid source_url"):
        verify_brief_grounding(None, bad_url_brief)  # type: ignore[arg-type]

    # 3. Duplicate URL triggers ModelRetry
    dup_brief = DailyBrief(
        editor_note="Duplicate story test.",
        stories=[
            _make_story(1, valid_urls[0]),
            _make_story(2, valid_urls[0]),
            _make_story(3, valid_urls[2]),
            _make_story(4, valid_urls[3]),
            _make_story(5, valid_urls[4]),
        ],
    )
    with pytest.raises(ModelRetry, match="Duplicate story URL"):
        verify_brief_grounding(None, dup_brief)  # type: ignore[arg-type]


def test_cricket_agent_zero_network_override():
    """Confirm Pydantic AI agent executes cleanly offline via TestModel override."""
    with cricket_agent.override(
        model=TestModel(call_tools=[], custom_output_text="Grounded offline test response.")
    ):
        result = cricket_agent.run_sync("Who plays the 1st ODI?")
        assert result.output == "Grounded offline test response."


def test_pwa_routes_manifest_and_saved_brief(temp_store: CricketStore, monkeypatch):
    monkeypatch.setattr(web, "store", temp_store)
    today = date.today().isoformat()
    temp_store.save_daily_briefing(
        today,
        {"editor_note": "Test brief", "stories": [], "weather_alerts": []},
        [{"step": "verified", "label": "ok", "ms": 12.3}],
        datetime.now(timezone.utc).isoformat(),
    )

    client = TestClient(web.app)
    assert client.get("/").status_code == 200
    assert client.get("/sw.js").status_code == 200
    assert client.get("/static/icon.svg").status_code == 200

    manifest = client.get("/static/manifest.json")
    assert manifest.status_code == 200
    assert manifest.json()["short_name"] == "PitchPulse"

    brief_resp = client.get("/api/brief")
    assert brief_resp.status_code == 200
    assert brief_resp.json()["brief"]["editor_note"] == "Test brief"
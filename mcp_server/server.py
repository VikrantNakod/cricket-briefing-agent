from datetime import date, datetime, timezone
import os
from pathlib import Path
import time
from dotenv import load_dotenv
from fastmcp import FastMCP
from google import genai
from google.genai import types
from mcp.types import ToolAnnotations

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

from ingestion.refresh import DEFAULT_VENUES, refresh_all
from ingestion.weather import fetch_venue_weather
from storage.db import CricketStore

store = CricketStore()

READ_ONLY = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)

LIVE_SYNC = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)

mcp = FastMCP(
    name="cricket-briefing-mcp",
    instructions=(
        "Cricket briefing MCP server backed by DuckDB, ESPNcricinfo, official cricket boards "
        "(BCCI, ECB, PCB, ACB, CA, SLC, CSA, NZC), live web search escalation, and Open-Meteo forecasts. "
        "Use `search_cricket_news` first for cached DuckDB lookups; escalate to `search_live_web` "
        "whenever exact upcoming fixture dates, host cities, full squads, or breaking news are missing "
        "from DuckDB; use `get_venue_weather` (up to 16 days ahead) for verified host cities."
    ),
)


def _serialize(rows: list[dict]) -> list[dict]:
    return [
        {
            k: (v.isoformat() if isinstance(v, (date, datetime)) else v)
            for k, v in row.items()
        }
        for row in rows
    ]


def _ddgs_fallback(query: str, max_results: int = 6) -> list[dict]:
    """Live web + news fallback with automatic quote-stripping retry on zero hits."""
    from ddgs import DDGS

    def _run(q: str) -> list[dict]:
        rows: list[dict] = []
        with DDGS() as ddgs:
            try:
                for item in ddgs.news(q, max_results=max_results):
                    rows.append(
                        {
                            "title": item.get("title", ""),
                            "date": item.get("date", ""),
                            "source": item.get("source", ""),
                            "snippet": item.get("body", ""),
                            "url": item.get("url", ""),
                        }
                    )
            except Exception as exc:
                print(f"[MCP] DDGS news warning: {exc}")

            if len(rows) < 3:
                for item in ddgs.text(q, max_results=max_results):
                    rows.append(
                        {
                            "title": item.get("title", ""),
                            "snippet": item.get("body", ""),
                            "url": item.get("href", ""),
                        }
                    )
        return rows

    hits = _run(query)
    if not hits and '"' in query:
        relaxed = query.replace('"', "")
        print(f"[MCP] Relaxing zero-hit quoted query -> {relaxed!r}")
        hits = _run(relaxed)
    return hits


@mcp.tool(annotations=READ_ONLY)
def get_morning_briefing(
    limit_scores: int = 10, limit_news: int = 12, limit_official: int = 10
) -> dict:
    """Return live/recent scores, a balanced mix of official board releases and media news, and cached venue weather."""
    scores = store.query(
        """
        SELECT title, summary, url, fetched_at
        FROM live_scores
        ORDER BY fetched_at DESC
        LIMIT ?
        """,
        [limit_scores],
    )
    official_news = store.query(
        """
        SELECT title, summary, published, url, source, source_tier, fetched_at
        FROM news_articles
        WHERE source_tier = 'official_board'
        ORDER BY fetched_at DESC
        LIMIT ?
        """,
        [limit_official],
    )
    media_news = store.query(
        """
        SELECT title, summary, published, url, source, source_tier, fetched_at
        FROM news_articles
        WHERE source_tier != 'official_board' OR source_tier IS NULL
        ORDER BY fetched_at DESC
        LIMIT ?
        """,
        [limit_news],
    )
    weather = store.query(
        """
        SELECT city, country, forecast_date, temp_max_c, temp_min_c,
               rain_prob_pct, rain_mm, wind_max_kmh, fetched_at
        FROM venue_weather
        WHERE forecast_date >= CURRENT_DATE
        ORDER BY city, forecast_date
        """
    )
    return {
        "scores": _serialize(scores),
        "official_board_news": _serialize(official_news),
        "news": _serialize(official_news + media_news),
        "weather": _serialize(weather),
    }


@mcp.tool(annotations=READ_ONLY)
def search_cricket_news(
    keywords: list[str],
    match_all: bool = True,
    official_only: bool = False,
    limit: int = 8,
) -> dict:
    """Search cached DuckDB headlines, official board announcements, and scores by keywords."""
    t0 = time.perf_counter()
    cleaned = [k.strip() for k in keywords if k.strip()]
    if not cleaned:
        return {"keywords": [], "matching_scores": [], "matching_news": []}

    tier_filter = " AND source_tier = 'official_board'" if official_only else ""

    def _run_search(joiner: str) -> tuple[list[dict], list[dict]]:
        clause = f" {joiner} ".join(
            "(title ILIKE ? OR summary ILIKE ? OR source ILIKE ?)" for _ in cleaned
        )
        article_params = [p for k in cleaned for p in (f"%{k}%", f"%{k}%", f"%{k}%")] + [limit]
        articles = store.query(
            f"""
            SELECT title, summary, published, url, source, source_tier, fetched_at
            FROM news_articles
            WHERE ({clause}){tier_filter}
            ORDER BY CASE WHEN source_tier = 'official_board' THEN 0 ELSE 1 END, fetched_at DESC
            LIMIT ?
            """,
            article_params,
        )
        if official_only:
            return [], articles

        score_clause = f" {joiner} ".join("(title ILIKE ? OR summary ILIKE ?)" for _ in cleaned)
        score_params = [p for k in cleaned for p in (f"%{k}%", f"%{k}%")] + [limit]
        matches = store.query(
            f"""
            SELECT title, summary, url, fetched_at
            FROM live_scores
            WHERE {score_clause}
            ORDER BY fetched_at DESC
            LIMIT ?
            """,
            score_params,
        )
        return matches, articles

    matches, articles = _run_search("AND" if match_all else "OR")
    mode = "AND" if match_all else "OR"
    if match_all and not matches and not articles and len(cleaned) > 1:
        matches, articles = _run_search("OR")
        mode = "OR_fallback"

    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
    print(f"[MCP] search_cricket_news({cleaned}, official_only={official_only}, mode={mode}) -> {elapsed_ms} ms")
    return {
        "keywords": cleaned,
        "official_only": official_only,
        "match_mode": mode,
        "matching_scores": _serialize(matches),
        "matching_news": _serialize(articles),
    }


@mcp.tool(annotations=LIVE_SYNC)
def search_live_web(query: str) -> dict:
    """Search the live web for verified up-to-date cricket schedules, venues, squads, and breaking news."""
    t0 = time.perf_counter()
    today_str = date.today().isoformat()

    # Optional Paid-Tier path: only enabled when ENABLE_GOOGLE_GROUNDING=true
    if os.getenv("ENABLE_GOOGLE_GROUNDING", "").lower() == "true":
        api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if api_key:
            try:
                client = genai.Client(api_key=api_key)
                resp = client.models.generate_content(
                    model="gemini-3.5-flash-lite",
                    contents=(
                        f"Today's date is {today_str}. Search the live web and return concise, verified "
                        f"facts (exact dates, venues, squads, quotes, and source names) for:\n{query}"
                    ),
                    config=types.GenerateContentConfig(
                        tools=[types.Tool(google_search=types.GoogleSearch())],
                        temperature=0.0,
                    ),
                )
                sources = []
                if resp.candidates:
                    gm = getattr(resp.candidates[0], "grounding_metadata", None)
                    chunks = getattr(gm, "grounding_chunks", None) or []
                    for ch in chunks:
                        web = getattr(ch, "web", None)
                        if web and getattr(web, "uri", None):
                            sources.append({"title": web.title or "", "url": web.uri})

                if sources and resp.text:
                    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
                    print(f"[MCP] search_live_web(google_grounding, {len(sources)} sources) -> {elapsed_ms} ms")
                    return {
                        "source": "google_search_grounding",
                        "as_of": today_str,
                        "query": query,
                        "findings": resp.text,
                        "sources": sources[:6],
                    }
            except Exception as exc:
                print(f"[MCP] Google grounding error ({exc}); falling back to DDGS.")

    # Fast $0 live web + news search
    try:
        hits = _ddgs_fallback(query)
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        print(f"[MCP] search_live_web(ddgs_live_web, {len(hits)} hits) -> {elapsed_ms} ms")
        return {
            "source": "ddgs_live_web",
            "as_of": today_str,
            "query": query,
            "results": hits,
        }
    except Exception as exc:
        print(f"[MCP] search_live_web failed completely: {exc}")
        return {"source": "error", "query": query, "error": str(exc), "results": []}

    # 2. Guaranteed live fallback: DuckDuckGo news + web search
    try:
        hits = _ddgs_fallback(query)
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        print(f"[MCP] search_live_web(ddgs_fallback, {len(hits)} hits) -> {elapsed_ms} ms")
        return {
            "source": "ddgs_live_web",
            "as_of": today_str,
            "query": query,
            "results": hits,
        }
    except Exception as exc:
        print(f"[MCP] search_live_web failed completely: {exc}")
        return {"source": "error", "query": query, "error": str(exc), "results": []}


@mcp.tool(annotations=LIVE_SYNC)
def get_venue_weather(city: str, days: int = 7, force_refresh: bool = False) -> dict:
    """Get a cricket match weather forecast for any venue city (up to 16 days ahead). Fetches live from Open-Meteo if not cached."""
    days = max(1, min(days, 16))
    cached = []
    if not force_refresh:
        cached = store.query(
            """
            SELECT city, country, timezone, forecast_date, temp_max_c, temp_min_c,
                   rain_prob_pct, rain_mm, wind_max_kmh, fetched_at
            FROM venue_weather
            WHERE LOWER(city) = LOWER(?) AND forecast_date >= CURRENT_DATE
            ORDER BY forecast_date
            LIMIT ?
            """,
            [city.strip(), days],
        )

    if len(cached) >= days:
        return {"source": "duckdb_cache", "city": city, "forecast": _serialize(cached)}

    live_payload = fetch_venue_weather(city.strip(), days=days)
    now = datetime.now(timezone.utc).isoformat()
    store.upsert_weather(live_payload, now)
    return {"source": "open_meteo_live", **live_payload, "fetched_at": now}


@mcp.tool(annotations=LIVE_SYNC)
def refresh_cricket_data(venues: list[str] | None = None) -> dict:
    """Pull fresh live scores, latest ESPNcricinfo + official board announcements, and venue forecasts into DuckDB."""
    target_venues = venues if venues else DEFAULT_VENUES
    return refresh_all(venues=target_venues)
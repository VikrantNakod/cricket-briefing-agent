from datetime import date
import sys
from pathlib import Path
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

load_dotenv(REPO_ROOT / ".env")

from pydantic_ai import Agent
from pydantic_ai.capabilities import ModelFallback
from pydantic_ai.mcp import MCPToolset

from mcp_server.server import mcp

cricket_agent = Agent(
    model="google:gemini-3.8-flash",
    name="cricket-briefing-agent",
    model_settings={"thinking": "minimal"},
    instructions=(
        f"Today's date is {date.today().isoformat()}. "
        "You are a fast, sharp international cricket analyst answering follow-up questions "
        "about today's Top 5 Cricket Brief.\n\n"
        "Operating rules:\n"
        "1. LOCAL-FIRST LOOKUP: Check the pinned Daily Brief and call `search_cricket_news` ONCE "
        "for team, tour, squad, or official board questions.\n"
        "2. LIVE WEB ESCALATION: If exact match dates, host cities/venues, squads, player stats, "
        "or full player names are missing from DuckDB, call `search_live_web` AT MOST 2 TIMES per turn "
        f"with the current year ({date.today().year}) included. NEVER wrap multiple player names in "
        "double quotes in one query (search unquoted keywords, or one short query per player if checking "
        "two different players).\n"
        "3. MULTI-TOOL WEATHER CHAINING: When asked for match weather for a series, FIRST verify the "
        "exact match dates and host cities via `search_live_web`, THEN call `get_venue_weather(city, days=16)` "
        "for each verified host city and report the forecast for the ACTUAL match date. NEVER guess a city "
        "or confuse the touring team with the host country.\n"
        "4. STRICT CATEGORY ISOLATION: Never mix facts across Men's, Women's, A-team, or U-19 teams.\n"
        "5. Format schedules and multi-venue weather cleanly with Markdown tables and cite the source tier.\n"
        "6. NO GENERIC FILLER OR NAME GUESSING: Never invent first names (e.g., from surname-only "
        "headlines) and never pad answers with vague praise like 'vital standout performer' without "
        "backing it up with actual runs, wickets, strike rates, or match facts returned by your tools. "
        "Correct minor user typos in player names when verified by search results."
    ),
    toolsets=[MCPToolset(mcp)],
    capabilities=[
        ModelFallback(
            "google:gemini-3.5-flash-lite",
            "google:gemini-3.6-flash",
            "google:gemini-3.1-flash-lite",
        )
    ],
)
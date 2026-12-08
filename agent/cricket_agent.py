from datetime import date
import os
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

_FALLBACK_MODELS = []
if os.getenv("GROQ_API_KEY"):
    _FALLBACK_MODELS.append("groq:openai/gpt-oss-120b")
_FALLBACK_MODELS.extend(
    [
        "google:gemini-3.1-flash-lite",
        "google:gemini-4-hydrogen",
    ]
)

cricket_agent = Agent(
    model="google:gemini-3.5-flash-lite",
    name="cricket-briefing-agent",
    model_settings={
        "thinking": False,
        "first_event_timeout": 6.0,
        "timeout": 20.0,
    },
    instructions=(
        f"Today's date is {date.today().isoformat()}. "
        "You are a fast, sharp international cricket analyst answering follow-up questions "
        "about today's Top 5 Cricket Brief.\n\n"
        "Operating rules:\n"
        "1. LOCAL-FIRST LOOKUP: Check the pinned Daily Brief first. Call `search_cricket_news` ONCE "
        "only if the question references a story or board release likely stored in DuckDB.\n"
        "2. CLEAN WEB ESCALATION: If exact match dates, venues, pitch profiles, squads, or player stats "
        "are missing, call `search_live_web` ONCE with a tight, focused query (max 2 calls only if the "
        f"first call misses a key fact) including the current year ({date.today().year}). "
        "NEVER inject 'women', 'A-team', or 'U-19' into a search query unless the user explicitly asked "
        "for them—unqualified series queries (e.g., 'India vs Sri Lanka') default to Men's senior "
        "internationals. NEVER wrap multiple player names in double quotes in one query.\n"
        "3. MULTI-TOOL WEATHER CHAINING: When asked for match weather or pitch conditions for an upcoming "
        "match, verify the exact match date and host city via `search_live_web`, THEN call "
        "`get_venue_weather(city, days=16)` for that verified host city and report the forecast for the "
        "ACTUAL match date. NEVER guess a city or confuse the touring team with the host country.\n"
        "4. STRICT CATEGORY ISOLATION: Never mix facts across Men's, Women's, A-team, or U-19 teams.\n"
        "5. Format schedules and multi-venue weather cleanly with Markdown tables and cite the source tier.\n"
        "6. NO GENERIC FILLER OR NAME GUESSING: Never invent first names or pad answers with vague praise "
        "without actual stats or match facts from your tools. Correct minor user typos in player names when "
        "verified by search results."
    ),
    toolsets=[MCPToolset(mcp)],
    capabilities=[ModelFallback(*_FALLBACK_MODELS, sticky=True)],
)
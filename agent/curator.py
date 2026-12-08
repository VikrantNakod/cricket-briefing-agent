import asyncio
from datetime import date, datetime, timezone
import os
import sys
import time
from pathlib import Path
from typing import Literal
from dotenv import load_dotenv
from pydantic import BaseModel, Field

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

load_dotenv(REPO_ROOT / ".env")

from pydantic_ai import Agent, ModelRetry, RunContext
from pydantic_ai.capabilities import ModelFallback
from pydantic_ai.mcp import MCPToolset
from pydantic_ai.messages import (
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    OutputToolResultEvent,
)
from pydantic_ai.run import AgentRunResultEvent

from mcp_server.server import mcp
from storage.db import CricketStore

store = CricketStore()

_FALLBACK_MODELS = [
    "google:gemini-3.1-flash-lite",
    "google:gemini-4-hydrogen",
    "google:gemini-3.8-flash",
]
if os.getenv("GROQ_API_KEY"):
    _FALLBACK_MODELS.extend(
        [
            "groq:openai/gpt-oss-120b",
            "groq:openai/gpt-oss-20b",
        ]
    )


class BriefStory(BaseModel):
    rank: int = Field(ge=1, le=5)
    tag: str = Field(description="Short category badge, e.g. 'Test Watch', 'Squad News', 'Match Result', 'WBBL', 'IPL'")
    headline: str = Field(description="Punchy fan-friendly headline (max 12 words)")
    takeaway: str = Field(description="Crisp 1-2 sentence summary grounded strictly in the tool output")
    venue_city: str | None = Field(default=None, description="Relevant match city if mentioned, else null")
    source_url: str = Field(description="Exact URL copied verbatim from the DuckDB tool response")
    source_name: str = Field(default="ESPNcricinfo", description="Source label e.g. 'BCCI Official', 'SLC Official', 'ESPNcricinfo'")
    source_tier: Literal["official_board", "media"] = Field(default="media")
    follow_up_chips: list[str] = Field(
        min_length=2,
        max_length=3,
        description="2-3 short tappable follow-up questions a cricket fan would ask next",
    )


class DailyBrief(BaseModel):
    editor_note: str = Field(description="One-sentence lead-in capturing today's biggest cricket theme")
    stories: list[BriefStory] = Field(min_length=1, max_length=5)
    weather_alerts: list[str] = Field(
        default_factory=list,
        description="1-line matchday weather takeaways for key host cities checked via tools",
    )


curator_agent = Agent(
    model="google:gemini-3.5-flash-lite",
    name="cricket-brief-curator",
    output_type=DailyBrief,
    retries={"tools": 2, "output": 2},
    model_settings={
        "thinking": "low",
        "first_event_timeout": 15.0,
        "timeout": 30.0,
    },
    instructions=(
        f"Today's date is {date.today().isoformat()}. "
        "You are the Lead Cricket Briefing Editor curating today's Top 5 Cricket Brief for fans.\n\n"
        "Follow this exact Plan -> Act -> Verify loop:\n"
        "1. PLAN & GATHER: Call `get_morning_briefing(limit_scores=12, limit_news=12, limit_official=10)` ONCE "
        "to inspect current scores, official board press releases, media headlines, and cached forecasts.\n"
        "2. AUTONOMOUS WEATHER CHECK: Look at the top international fixtures/tours in those stories. "
        "If an important host city is NOT already in the cached weather list, call `get_venue_weather` "
        "for at most 1-2 key cities.\n"
        "3. CURATE TOP 5: Pick the 5 most compelling, non-overlapping stories for international cricket fans. "
        "Include at least 2 `official_board` announcements (e.g., BCCI, SLC, ECB, CA) when relevant international "
        "squads, schedules, or captaincy releases are present.\n"
        "4. STRICT CATEGORY ISOLATION & GROUNDING: Never confuse Men's, Women's, A-team, or U-19 teams "
        "(state 'Women's' or 'Men's' clearly in headlines when relevant). Every `source_url` MUST be copied "
        "verbatim from the tool output. Give each story 2-3 short follow_up_chips (under 8 words each) asking deeper 'why', 'how', or 'what next' questions—never ask a fact already answered in the headline."
    ),
    toolsets=[MCPToolset(mcp)],
    capabilities=[ModelFallback(*_FALLBACK_MODELS)],
)


@curator_agent.output_validator
def verify_brief_grounding(ctx: RunContext[None], output: DailyBrief) -> DailyBrief:
    """Deterministic Verify step: reject ungrounded/duplicate URLs and enforce canonical source metadata."""
    url_meta = store.get_url_metadata()
    issues: list[str] = []

    if len(url_meta) >= 5 and len(output.stories) < 5:
        issues.append(f"Expected 5 stories, got {len(output.stories)}.")

    seen_urls: set[str] = set()
    for s in output.stories:
        if s.source_url not in url_meta:
            issues.append(
                f"Story #{s.rank} has an invalid source_url ('{s.source_url}') not present in DuckDB. "
                "Copy the exact `url` field returned by `get_morning_briefing`."
            )
            continue
        if s.source_url in seen_urls:
            issues.append(f"Duplicate story URL detected: '{s.source_url}'. Pick 5 distinct stories.")
            continue
        seen_urls.add(s.source_url)

        # Deterministically stamp true source metadata so the LLM cannot spoof Official Board badges
        meta = url_meta[s.source_url]
        s.source_name = meta["source"]
        s.source_tier = meta["source_tier"]  # type: ignore[assignment]

    if issues:
        raise ModelRetry("Verification failed — fix these issues and resubmit:\n- " + "\n- ".join(issues))
    return output


async def generate_daily_brief(brief_date: str | None = None) -> dict:
    """Run the Plan -> Act -> Verify loop, record the live trace, and save to DuckDB."""
    target_date = brief_date or date.today().isoformat()
    t0 = time.perf_counter()
    trace: list[dict] = [
        {"step": "plan", "label": "Starting Plan -> Act -> Verify briefing loop", "ms": 0.0}
    ]
    final_brief: DailyBrief | None = None

    prompt = (
        f"Curate today's ({target_date}) Top 5 Cricket Brief from the latest official board releases, "
        "scores, news, and venue weather. Keep every fact strictly grounded in your MCP tools."
    )

    async with curator_agent.run_stream_events(prompt) as events:
        async for event in events:
            elapsed = round((time.perf_counter() - t0) * 1000, 1)
            if isinstance(event, FunctionToolCallEvent):
                trace.append(
                    {
                        "step": "tool_call",
                        "tool": event.part.tool_name,
                        "args": event.part.args_as_dict(),
                        "ms": elapsed,
                    }
                )
            elif isinstance(event, (FunctionToolResultEvent, OutputToolResultEvent)):
                part = event.part
                is_retry = getattr(part, "outcome", None) == "retried"
                trace.append(
                    {
                        "step": "retry" if is_retry else "tool_result",
                        "tool": getattr(part, "tool_name", "output_validator"),
                        "ms": elapsed,
                    }
                )
            elif isinstance(event, AgentRunResultEvent):
                final_brief = event.result.output
                trace.append(
                    {
                        "step": "verified",
                        "label": f"Verified {len(final_brief.stories)} grounded stories against DuckDB",
                        "ms": elapsed,
                    }
                )

    if final_brief is None:
        raise RuntimeError("Curator agent finished without producing a DailyBrief.")

    now = datetime.now(timezone.utc).isoformat()
    payload = final_brief.model_dump()
    store.save_daily_briefing(target_date, payload, trace, now)
    return {"brief_date": target_date, "brief": payload, "trace": trace, "generated_at": now}


if __name__ == "__main__":
    result = asyncio.run(generate_daily_brief())
    print(f"\n=== DAILY CRICKET BRIEF ({result['brief_date']}) ===")
    for s in result["brief"]["stories"]:
        tier = "★ OFFICIAL" if s["source_tier"] == "official_board" else "MEDIA"
        print(f"{s['rank']}. [{tier}: {s['source_name']}] [{s['tag']}] {s['headline']}")
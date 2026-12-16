import asyncio
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import re
import time

from pydantic_ai.messages import (
    FunctionToolCallEvent,
    FunctionToolResultEvent,
    OutputToolResultEvent,
    PartDeltaEvent,
    PartStartEvent,
    TextPart,
    TextPartDelta,
)
from pydantic_ai.run import AgentRunResultEvent
from starlette.applications import Starlette
from starlette.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from agent.cricket_agent import cricket_agent
from agent.curator import curator_agent
from ingestion.cricinfo import fetch_live_scores
from ingestion.refresh import refresh_all
from storage.db import CricketStore

APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"

store = CricketStore()

INTERNATIONAL_TEAMS = (
    "india", "australia", "england", "south africa", "new zealand", "pakistan",
    "sri lanka", "bangladesh", "west indies", "afghanistan", "zimbabwe", "ireland",
    "netherlands", "scotland", "namibia", "nepal", "uae", "united arab emirates",
    "usa", "canada", "oman", "kuwait", "jersey", "italy", "uganda", "bahrain",
    "maldives", "bhutan", "thailand", "singapore", "papua new guinea",
)

DOMESTIC_EXCLUSIONS = (
    "under-19", "u19", "u-19", " a ", "women's a", "sheffield shield", "plunket",
    "ranji", "syed mushtaq ali", "wbbl", "bbl", "ipl", "ilt20", "psl", "cpl",
    "county", "vitality", "super smash", "quaid-e-azam", "csa 4-day",
)

FINISHED_MARKERS = ("won by", "match drawn", "match tied", "no result", "abandoned")

REFRESH_COOLDOWN_SECONDS = int(os.getenv("REFRESH_COOLDOWN_SECONDS", "300"))
CHAT_RATE_LIMIT_PER_MIN = int(os.getenv("CHAT_RATE_LIMIT_PER_MIN", "12"))
MAX_CHAT_CHARS = 500
MAX_HISTORY_TURNS = 4
MAX_HISTORY_TURN_CHARS = 450

_last_score_sync = 0.0
_last_brief_refresh = 0.0
_refresh_lock = asyncio.Lock()
_chat_hits_by_ip: dict[str, list[float]] = defaultdict(list)
_seed_task: asyncio.Task | None = None


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"


def _client_ip(request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _check_chat_rate_limit(ip: str) -> bool:
    """Return True if request is allowed, False if rate limit exceeded."""
    if os.getenv("PYTEST_CURRENT_TEST") or CHAT_RATE_LIMIT_PER_MIN <= 0:
        return True
    now = time.time()
    recent = [ts for ts in _chat_hits_by_ip[ip] if now - ts < 60.0]
    if len(recent) >= CHAT_RATE_LIMIT_PER_MIN:
        _chat_hits_by_ip[ip] = recent
        return False
    recent.append(now)
    _chat_hits_by_ip[ip] = recent
    return True


def _unpack_errors(exc: Exception) -> list[BaseException]:
    if isinstance(exc, BaseExceptionGroup):
        return list(exc.exceptions)
    return [exc]


def _is_transient_model_error(exc: Exception) -> bool:
    text = " ".join(str(e) for e in _unpack_errors(exc)).lower()
    return any(
        k in text
        for k in ("503", "unavailable", "high demand", "429", "resource_exhausted", "overloaded", "quota")
    )


def _format_model_error(exc: Exception, context: str = "Scout") -> str:
    """Log unpacked FallbackExceptionGroup details to Render and show clean UI text."""
    details = " | ".join(f"{type(e).__name__}: {e}" for e in _unpack_errors(exc))
    print(f"[{context.lower()}] Model failure details: {details}")

    low = details.lower()
    if "503" in low or "unavailable" in low or "high demand" in low or "overloaded" in low:
        return "AI providers are seeing a brief high-demand spike (503). Give it a few seconds and try again."
    if "429" in low or "resource_exhausted" in low or "quota" in low:
        return "Provider rate limit was just hit. Wait ~15 seconds and try again."
    return f"{context} error: {details}"


def _is_international(text: str) -> bool:
    low = f" {text.lower()} "
    if any(ex in low for ex in DOMESTIC_EXCLUSIONS):
        return False
    team_hits = sum(1 for t in INTERNATIONAL_TEAMS if re.search(rf"\b{re.escape(t)}\b", low))
    return team_hits >= 2 or any(k in low for k in ("test", "odi", "t20i", "icc"))


def _is_live_match(title: str, summary: str) -> bool:
    combined = f"{title} {summary}".lower()
    if any(m in combined for m in FINISHED_MARKERS):
        return False
    return bool(re.search(r"\b\d+/\d+\b|\b\d+-\d+\b|\*", title))


async def index(request):
    return FileResponse(STATIC_DIR / "index.html")


async def healthz(request):
    return JSONResponse({"status": "ok"})


async def service_worker(request):
    return FileResponse(STATIC_DIR / "sw.js", media_type="application/javascript")


async def get_brief(request):
    today = date.today().isoformat()
    saved = store.get_daily_briefing(today)
    return JSONResponse(saved or {"brief_date": today, "brief": None, "trace": []})


async def get_live_international_scores(request):
    global _last_score_sync
    now_ts = time.time()
    if now_ts - _last_score_sync > 120:
        try:
            fresh = await asyncio.to_thread(fetch_live_scores, 25)
            store.upsert_live_scores(fresh)
            _last_score_sync = now_ts
        except Exception as exc:
            print(f"[scores] Live RSS refresh skipped: {exc}")

    rows = store.query(
        """
        SELECT match_id, title, summary, url, fetched_at
        FROM live_scores
        ORDER BY fetched_at DESC
        LIMIT 25
        """
    )

    live_intl = []
    for r in rows:
        combined = f"{r['title']} {r['summary']}"
        if _is_international(combined) and _is_live_match(r["title"], r["summary"]):
            live_intl.append(
                {
                    "title": r["title"],
                    "summary": r["summary"],
                    "url": r["url"],
                }
            )

    return JSONResponse({"live_count": len(live_intl), "matches": live_intl})


async def refresh_brief(request):
    """Stream the live ingestion + Plan -> Act -> Verify curator loop via SSE."""

    async def event_stream():
        global _last_brief_refresh
        target_date = date.today().isoformat()
        t0 = time.perf_counter()
        trace: list[dict] = []

        def emit_step(step: dict) -> str:
            trace.append(step)
            return _sse({"type": "trace", "step": step})

        if _refresh_lock.locked():
            yield _sse({"type": "error", "message": "A brief refresh is already running—try again in a few seconds."})
            return

        if not os.getenv("PYTEST_CURRENT_TEST") and REFRESH_COOLDOWN_SECONDS > 0:
            elapsed_since_last = time.time() - _last_brief_refresh
            saved = store.get_daily_briefing(target_date)
            if saved and saved.get("brief") and elapsed_since_last < REFRESH_COOLDOWN_SECONDS:
                wait_left = int(REFRESH_COOLDOWN_SECONDS - elapsed_since_last)
                yield emit_step(
                    {
                        "step": "verified",
                        "label": f"Served fresh cached brief (next live refresh available in {wait_left}s)",
                        "ms": 0.0,
                    }
                )
                yield _sse({"type": "done", "payload": saved})
                return

        async with _refresh_lock:
            try:
                yield emit_step({"step": "ingest", "label": "Syncing ESPNcricinfo, official boards & weather", "ms": 0.0})
                sync_stats = await asyncio.to_thread(refresh_all)
                elapsed = round((time.perf_counter() - t0) * 1000, 1)
                yield emit_step(
                    {
                        "step": "plan",
                        "label": (
                            f"Synced {sync_stats.get('news_articles_upserted', 0)} articles "
                            f"({sync_stats.get('official_board_articles', 0)} official boards) — starting Curator"
                        ),
                        "ms": elapsed,
                    }
                )

                prompt = (
                    f"Curate today's ({target_date}) Top 5 Cricket Brief from the latest official board releases, "
                    "scores, news, and venue weather. Keep every fact strictly grounded in your MCP tools."
                )
                final_brief = None

                async with curator_agent.run_stream_events(prompt) as events:
                    async for event in events:
                        elapsed = round((time.perf_counter() - t0) * 1000, 1)
                        if isinstance(event, FunctionToolCallEvent):
                            yield emit_step(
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
                            yield emit_step(
                                {
                                    "step": "retry" if is_retry else "tool_result",
                                    "tool": getattr(part, "tool_name", "output_validator"),
                                    "ms": elapsed,
                                }
                            )
                        elif isinstance(event, AgentRunResultEvent):
                            final_brief = event.result.output
                            yield emit_step(
                                {
                                    "step": "verified",
                                    "label": f"Verified {len(final_brief.stories)} grounded stories against DuckDB",
                                    "ms": elapsed,
                                }
                            )

                if final_brief is None:
                    yield _sse({"type": "error", "message": "Curator finished without producing a brief."})
                    return

                now = datetime.now(timezone.utc).isoformat()
                payload = final_brief.model_dump()
                store.save_daily_briefing(target_date, payload, trace, now)
                _last_brief_refresh = time.time()

                yield _sse(
                    {
                        "type": "done",
                        "payload": {
                            "brief_date": target_date,
                            "brief": payload,
                            "trace": trace,
                            "generated_at": now,
                        },
                    }
                )
            except Exception as exc:
                yield _sse({"type": "error", "message": _format_model_error(exc, context="Refresh")})

    return StreamingResponse(event_stream(), media_type="text/event-stream")


async def chat_followup(request):
    """Stream AI Cricket Scout follow-ups with live MCP tool call traces and transient retry."""
    client_ip = _client_ip(request)
    if not _check_chat_rate_limit(client_ip):
        return JSONResponse(
            {"error": "Too many questions in a minute — pause a few seconds and try again."},
            status_code=429,
        )

    body = await request.json()
    message = (body.get("message") or "").strip()
    story_context = body.get("story_context")
    history = body.get("history") or []

    if not message:
        return JSONResponse({"error": "Empty message"}, status_code=400)
    if len(message) > MAX_CHAT_CHARS:
        message = message[:MAX_CHAT_CHARS]

    today = date.today().isoformat()
    saved = store.get_daily_briefing(today)
    brief_summary = ""
    if saved and saved.get("brief"):
        stories = saved["brief"].get("stories", [])
        lines = [
            f"#{s['rank']} [{s.get('source_name', 'Media')}] {s['headline']} — {s['takeaway']}"
            for s in stories
        ]
        brief_summary = "Pinned Today's Top 5 Brief:\n" + "\n".join(lines) + "\n\n"

    history_block = ""
    if history:
        turns = []
        for h in history[-MAX_HISTORY_TURNS:]:
            role = h.get("role", "user").upper()
            content = str(h.get("content", "")).strip()
            if len(content) > MAX_HISTORY_TURN_CHARS:
                content = content[:MAX_HISTORY_TURN_CHARS] + "..."
            turns.append(f"{role}: {content}")
        history_block = "Recent conversation (for follow-up context only; do not carry facts across different players):\n" + "\n".join(turns) + "\n\n"

    focus_block = f"Selected story context: {story_context}\n\n" if story_context else ""
    full_prompt = f"Current date: {today}\n\n{brief_summary}{history_block}{focus_block}User question: {message}"

    async def event_stream():
        t0 = time.perf_counter()
        final_output = ""
        emitted_text = False
        max_attempts = 3

        for attempt in range(1, max_attempts + 1):
            try:
                async with cricket_agent.run_stream_events(full_prompt) as events:
                    async for event in events:
                        if isinstance(event, FunctionToolCallEvent):
                            yield _sse(
                                {
                                    "type": "tool_call",
                                    "tool": event.part.tool_name,
                                    "args": event.part.args_as_dict(),
                                }
                            )
                        elif isinstance(event, PartStartEvent) and isinstance(event.part, TextPart):
                            if event.part.content:
                                emitted_text = True
                                yield _sse({"type": "delta", "text": event.part.content})
                        elif isinstance(event, PartDeltaEvent) and isinstance(event.delta, TextPartDelta):
                            if event.delta.content_delta:
                                emitted_text = True
                                yield _sse({"type": "delta", "text": event.delta.content_delta})
                        elif isinstance(event, AgentRunResultEvent):
                            final_output = str(event.result.output)
                            used_model = getattr(event.result.response, "model_name", "unknown")
                            print(f"[scout] Completed via {used_model} in {round(time.perf_counter() - t0, 2)}s")

                elapsed_s = round(time.perf_counter() - t0, 2)
                yield _sse({"type": "done", "output": final_output, "elapsed_s": elapsed_s})
                return
            except Exception as exc:
                if not emitted_text and _is_transient_model_error(exc) and attempt < max_attempts:
                    wait_s = attempt * 2
                    print(f"[scout] Transient error (attempt {attempt}/{max_attempts}), retrying in {wait_s}s: {exc}")
                    await asyncio.sleep(wait_s)
                    continue
                yield _sse({"type": "error", "message": _format_model_error(exc, context="Scout")})
                return

    return StreamingResponse(event_stream(), media_type="text/event-stream")


async def _auto_seed_on_boot():
    """Populate DuckDB + today's brief on a fresh cloud container without blocking startup."""
    global _last_brief_refresh
    if os.getenv("PYTEST_CURRENT_TEST") or os.getenv("DISABLE_AUTO_SEED") == "1":
        return

    today = date.today().isoformat()
    if store.get_daily_briefing(today):
        return

    t0 = time.perf_counter()
    try:
        sync_stats = await asyncio.to_thread(refresh_all)
        ingest_ms = round((time.perf_counter() - t0) * 1000, 1)

        if not os.getenv("GEMINI_API_KEY"):
            print("[startup] Seeded feeds only (GEMINI_API_KEY not set).")
            return

        prompt = (
            f"Curate today's ({today}) Top 5 Cricket Brief from the latest official board releases, "
            "scores, news, and venue weather. Keep every fact strictly grounded in your MCP tools."
        )
        result = await curator_agent.run(prompt)
        total_ms = round((time.perf_counter() - t0) * 1000, 1)

        trace = [
            {
                "step": "ingest",
                "label": (
                    f"Auto-seeded {sync_stats.get('news_articles_upserted', 0)} articles "
                    f"({sync_stats.get('official_board_articles', 0)} official boards)"
                ),
                "ms": ingest_ms,
            },
            {
                "step": "verified",
                "label": f"Verified {len(result.output.stories)} grounded stories on cold start",
                "ms": total_ms,
            },
        ]
        now = datetime.now(timezone.utc).isoformat()
        store.save_daily_briefing(today, result.output.model_dump(), trace, now)
        _last_brief_refresh = time.time()
        print(f"[startup] Auto-seeded brief for {today} in {total_ms}ms")
    except Exception as exc:
        print(f"[startup] Auto-seed skipped: {_format_model_error(exc, context='Startup')}")


@asynccontextmanager
async def lifespan(app):
    global _seed_task
    _seed_task = asyncio.create_task(_auto_seed_on_boot())
    yield
    if _seed_task and not _seed_task.done():
        _seed_task.cancel()


routes = [
    Route("/", index),
    Route("/healthz", healthz, methods=["GET", "HEAD"]),
    Route("/sw.js", service_worker),
    Route("/api/brief", get_brief),
    Route("/api/brief/refresh", refresh_brief, methods=["POST"]),
    Route("/api/chat", chat_followup, methods=["POST"]),
    Route("/api/scores", get_live_international_scores),
    Mount("/static", app=StaticFiles(directory=str(STATIC_DIR)), name="static"),
]

app = Starlette(routes=routes, lifespan=lifespan)
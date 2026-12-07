# PitchPulse — Agentic AI Cricket Brief (PWA)

An end-to-end **Plan → Act → Verify** cricket intelligence PWA backed by **DuckDB**, **FastMCP**, **Pydantic AI**, official cricket board feeds, live web escalation, and Open-Meteo 16-day venue weather.

## Key Features
- **Verified Top 5 Daily Brief:** Curated via a streaming `Plan → Act → Verify` loop with deterministic URL citation checks (`ModelRetry`) and canonical `★ Official Board` badges (BCCI, SLC, ECB, CA, PCB, etc.).
- **Live International Scoreboard:** Auto-polling strip for active international matches via ESPNcricinfo RSS, hidden automatically when no international fixtures are live.
- **AI Cricket Scout (Split-Screen Chat):** Tiered retrieval — checks local DuckDB first (~10ms), escalates to live web search (`ddgs` / optional Gemini Google Search grounding) for missing dates, venues, or player stats, and chains verified host cities into 16-day Open-Meteo forecasts.
- **Offline Guardrail Test Suite:** 11 deterministic `pytest` tests with `ALLOW_MODEL_REQUESTS = False` and `TestModel` overrides.

## Quick Start
```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env        # Add your GEMINI_API_KEY
uvicorn app.web:app --host 127.0.0.1 --port 7933
```

## Run Guardrail Tests
```bash
pytest -v
```

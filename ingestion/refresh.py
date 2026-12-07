from datetime import datetime, timezone
from ingestion.boards import fetch_board_news
from ingestion.cricinfo import fetch_latest_news, fetch_live_scores
from ingestion.weather import fetch_venue_weather
from storage.db import CricketStore

DEFAULT_VENUES = ["Perth", "Mumbai", "Johannesburg"]


def refresh_all(venues: list[str] = DEFAULT_VENUES) -> dict:
    store = CricketStore()
    now = datetime.now(timezone.utc).isoformat()

    scores_count = store.upsert_live_scores(fetch_live_scores(limit=25))
    cricinfo_news = fetch_latest_news(limit=20)
    board_news = fetch_board_news(days_back=14, limit_per_board=4)
    news_count = store.upsert_news(cricinfo_news + board_news)

    weather_rows = 0
    for city in venues:
        weather_rows += store.upsert_weather(fetch_venue_weather(city, days=5), now)

    return {
        "live_scores_upserted": scores_count,
        "news_articles_upserted": news_count,
        "official_board_articles": len(board_news),
        "weather_rows_upserted": weather_rows,
        "refreshed_at": now,
    }


if __name__ == "__main__":
    summary = refresh_all()
    print("Refresh complete:", summary)
from datetime import datetime, timezone
import feedparser
import httpx

LIVE_SCORES_FEED = "https://static.cricinfo.com/rss/livescores.xml"
NEWS_FEED = "https://www.espncricinfo.com/rss/content/story/feeds/0.xml"
HEADERS = {"User-Agent": "cricket-briefing-agent/0.1 (local portfolio app)"}


def _fetch_feed(url: str, timeout: float = 15.0) -> feedparser.FeedParserDict:
    response = httpx.get(url, headers=HEADERS, timeout=timeout, follow_redirects=True)
    response.raise_for_status()
    return feedparser.parse(response.text)


def fetch_live_scores(limit: int = 20) -> list[dict]:
    """Fetch current live and recently completed match summaries from ESPNcricinfo."""
    feed = _fetch_feed(LIVE_SCORES_FEED)
    fetched_at = datetime.now(timezone.utc).isoformat()
    matches = []
    for entry in feed.entries[:limit]:
        matches.append(
            {
                "match_id": entry.get("guid") or entry.get("link", ""),
                "title": entry.get("title", "").strip(),
                "summary": entry.get("description", "").strip(),
                "url": entry.get("link", ""),
                "fetched_at": fetched_at,
            }
        )
    return matches


def fetch_latest_news(limit: int = 15) -> list[dict]:
    """Fetch latest cricket headlines and summaries from ESPNcricinfo."""
    feed = _fetch_feed(NEWS_FEED)
    fetched_at = datetime.now(timezone.utc).isoformat()
    articles = []
    for entry in feed.entries[:limit]:
        articles.append(
            {
                "article_id": entry.get("guid") or entry.get("link", ""),
                "title": entry.get("title", "").strip(),
                "summary": entry.get("summary", "").strip(),
                "published": entry.get("published", ""),
                "url": entry.get("link", ""),
                "fetched_at": fetched_at,
            }
        )
    return articles
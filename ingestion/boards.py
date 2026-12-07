from datetime import datetime, timezone
from urllib.parse import quote_plus
import feedparser
import httpx

BOARD_QUERIES: dict[str, tuple[str, str]] = {
    "BCCI": ("bcci.tv", "site:bcci.tv/news"),
    "ECB": ("ecb.co.uk", "site:ecb.co.uk/news"),
    "PCB": ("pcb.com.pk", "site:pcb.com.pk -crickslab -profile -profiles"),
    "ACB": ("cricket.af", "site:cricket.af"),
    "CA": ("cricket.com.au", "site:cricket.com.au/news"),
    "SLC": ("srilankacricket.lk", "site:srilankacricket.lk"),
    "CSA": ("cricket.co.za", "site:cricket.co.za/news"),
    "NZC": ("nzc.nz", "site:nzc.nz/news"),
}

NOISE_SUBSTRINGS = (
    "official cricket profiles",
    "powered by crickslab",
    "match centre",
    "points table",
    "live scores",
    "england and wales cricket board (ecb)",
)

HEADERS = {"User-Agent": "cricket-briefing-agent/0.2 (local portfolio app)"}


def _is_valid_headline(title: str) -> bool:
    cleaned = title.strip(" -|–—")
    lower = cleaned.lower()
    if len(cleaned.split()) < 4:
        return False
    return not any(bad in lower for bad in NOISE_SUBSTRINGS)


def fetch_board_news(
    boards: list[str] | None = None,
    days_back: int = 14,
    limit_per_board: int = 4,
) -> list[dict]:
    """Fetch clean official announcements from national cricket board news portals."""
    selected = boards or list(BOARD_QUERIES.keys())
    fetched_at = datetime.now(timezone.utc).isoformat()
    articles: list[dict] = []

    with httpx.Client(headers=HEADERS, timeout=15.0, follow_redirects=True) as client:
        for code in selected:
            entry_cfg = BOARD_QUERIES.get(code.upper())
            if not entry_cfg:
                continue
            domain, site_expr = entry_cfg

            query = quote_plus(f"{site_expr} when:{days_back}d")
            rss_url = (
                f"https://news.google.com/rss/search?q={query}"
                "&hl=en-US&gl=US&ceid=US:en"
            )
            try:
                resp = client.get(rss_url)
                resp.raise_for_status()
                feed = feedparser.parse(resp.text)
            except httpx.HTTPError as exc:
                print(f"[boards] Skipped {code} ({domain}): {exc}")
                continue

            kept = 0
            for entry in feed.entries:
                if kept >= limit_per_board:
                    break
                raw_title = entry.get("title", "").strip()
                clean_title = (
                    raw_title.rsplit(" - ", 1)[0].strip()
                    if " - " in raw_title
                    else raw_title
                )
                if not _is_valid_headline(clean_title):
                    continue

                articles.append(
                    {
                        "article_id": entry.get("guid") or entry.get("link", ""),
                        "title": clean_title,
                        "summary": f"Official {code} ({domain}) press release: {clean_title}",
                        "published": entry.get("published", ""),
                        "url": entry.get("link", ""),
                        "source": f"{code} Official",
                        "source_tier": "official_board",
                        "fetched_at": fetched_at,
                    }
                )
                kept += 1

    return articles
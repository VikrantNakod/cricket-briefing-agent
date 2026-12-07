import json
from pathlib import Path
import duckdb

DB_PATH = Path(__file__).resolve().parent.parent / "cricket.duckdb"


class CricketStore:
    """Local DuckDB store for cricket scores, news, venue weather, and daily briefings."""

    def __init__(self, db_path: Path = DB_PATH) -> None:
        self.db_path = Path(db_path)
        self._init_schema()

    def _connect(self, read_only: bool = False) -> duckdb.DuckDBPyConnection:
        return duckdb.connect(str(self.db_path), read_only=read_only)

    def _init_schema(self) -> None:
        with self._connect() as con:
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS live_scores (
                    match_id VARCHAR PRIMARY KEY,
                    title VARCHAR,
                    summary VARCHAR,
                    url VARCHAR,
                    fetched_at TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS news_articles (
                    article_id VARCHAR PRIMARY KEY,
                    title VARCHAR,
                    summary VARCHAR,
                    published VARCHAR,
                    url VARCHAR,
                    source VARCHAR DEFAULT 'ESPNcricinfo',
                    source_tier VARCHAR DEFAULT 'media',
                    fetched_at TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS venue_weather (
                    city VARCHAR,
                    forecast_date DATE,
                    country VARCHAR,
                    timezone VARCHAR,
                    temp_max_c DOUBLE,
                    temp_min_c DOUBLE,
                    rain_prob_pct INTEGER,
                    rain_mm DOUBLE,
                    wind_max_kmh DOUBLE,
                    fetched_at TIMESTAMP,
                    PRIMARY KEY (city, forecast_date)
                );
                CREATE TABLE IF NOT EXISTS daily_briefings (
                    brief_date DATE PRIMARY KEY,
                    payload_json VARCHAR,
                    trace_json VARCHAR,
                    generated_at TIMESTAMP
                );
                """
            )
            # Safely migrate existing cricket.duckdb files created before source columns existed
            con.execute(
                """
                ALTER TABLE news_articles
                    ADD COLUMN IF NOT EXISTS source VARCHAR DEFAULT 'ESPNcricinfo';
                ALTER TABLE news_articles
                    ADD COLUMN IF NOT EXISTS source_tier VARCHAR DEFAULT 'media';
                """
            )

    def upsert_live_scores(self, matches: list[dict]) -> int:
        if not matches:
            return 0
        with self._connect() as con:
            con.executemany(
                """
                INSERT INTO live_scores (match_id, title, summary, url, fetched_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (match_id) DO UPDATE SET
                    title = EXCLUDED.title,
                    summary = EXCLUDED.summary,
                    url = EXCLUDED.url,
                    fetched_at = EXCLUDED.fetched_at
                """,
                [
                    (m["match_id"], m["title"], m["summary"], m["url"], m["fetched_at"])
                    for m in matches
                ],
            )
        return len(matches)

    def upsert_news(self, articles: list[dict]) -> int:
        if not articles:
            return 0
        with self._connect() as con:
            con.executemany(
                """
                INSERT INTO news_articles (
                    article_id, title, summary, published, url, source, source_tier, fetched_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (article_id) DO UPDATE SET
                    title = EXCLUDED.title,
                    summary = EXCLUDED.summary,
                    published = EXCLUDED.published,
                    url = EXCLUDED.url,
                    source = EXCLUDED.source,
                    source_tier = EXCLUDED.source_tier,
                    fetched_at = EXCLUDED.fetched_at
                """,
                [
                    (
                        a["article_id"],
                        a["title"],
                        a["summary"],
                        a["published"],
                        a["url"],
                        a.get("source", "ESPNcricinfo"),
                        a.get("source_tier", "media"),
                        a["fetched_at"],
                    )
                    for a in articles
                ],
            )
        return len(articles)

    def upsert_weather(self, weather_payload: dict, fetched_at: str) -> int:
        rows = [
            (
                weather_payload["city"],
                d["date"],
                weather_payload["country"],
                weather_payload["timezone"],
                d["temp_max_c"],
                d["temp_min_c"],
                d["rain_prob_pct"],
                d["rain_mm"],
                d["wind_max_kmh"],
                fetched_at,
            )
            for d in weather_payload["forecast"]
        ]
        if not rows:
            return 0
        with self._connect() as con:
            con.executemany(
                """
                INSERT INTO venue_weather (
                    city, forecast_date, country, timezone,
                    temp_max_c, temp_min_c, rain_prob_pct, rain_mm, wind_max_kmh, fetched_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (city, forecast_date) DO UPDATE SET
                    temp_max_c = EXCLUDED.temp_max_c,
                    temp_min_c = EXCLUDED.temp_min_c,
                    rain_prob_pct = EXCLUDED.rain_prob_pct,
                    rain_mm = EXCLUDED.rain_mm,
                    wind_max_kmh = EXCLUDED.wind_max_kmh,
                    fetched_at = EXCLUDED.fetched_at
                """,
                rows,
            )
        return len(rows)

    def query(self, sql: str, params: list | None = None) -> list[dict]:
        """Run a read-only parameterized query and return rows as dicts."""
        with self._connect(read_only=True) as con:
            cursor = con.execute(sql, params or [])
            cols = [desc[0] for desc in cursor.description]
            return [dict(zip(cols, row)) for row in cursor.fetchall()]

    def get_url_metadata(self) -> dict[str, dict[str, str]]:
        """Return {url: {source, source_tier}} across ingested scores and news (board metadata takes priority)."""
        rows = self.query(
            """
            SELECT url, 'ESPNcricinfo' AS source, 'media' AS source_tier
            FROM live_scores
            WHERE url IS NOT NULL AND url != ''
            UNION ALL
            SELECT url,
                   COALESCE(source, 'ESPNcricinfo') AS source,
                   COALESCE(source_tier, 'media') AS source_tier
            FROM news_articles
            WHERE url IS NOT NULL AND url != ''
            """
        )
        return {
            r["url"]: {"source": r["source"], "source_tier": r["source_tier"]}
            for r in rows
        }

    def get_known_urls(self) -> set[str]:
        """Return all ingested article and match URLs for deterministic citation checks."""
        return set(self.get_url_metadata().keys())    

    
        return {r["url"] for r in rows}

    def save_daily_briefing(
        self, brief_date: str, payload: dict, trace: list[dict], generated_at: str
    ) -> None:
        with self._connect() as con:
            con.execute(
                """
                INSERT INTO daily_briefings (brief_date, payload_json, trace_json, generated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT (brief_date) DO UPDATE SET
                    payload_json = EXCLUDED.payload_json,
                    trace_json = EXCLUDED.trace_json,
                    generated_at = EXCLUDED.generated_at
                """,
                [brief_date, json.dumps(payload), json.dumps(trace), generated_at],
            )

    def get_daily_briefing(self, brief_date: str) -> dict | None:
        rows = self.query(
            """
            SELECT brief_date, payload_json, trace_json, generated_at
            FROM daily_briefings
            WHERE brief_date = ?
            """,
            [brief_date],
        )
        if not rows:
            return None
        row = rows[0]
        gen_at = row["generated_at"]
        return {
            "brief_date": str(row["brief_date"]),
            "brief": json.loads(row["payload_json"]),
            "trace": json.loads(row["trace_json"]),
            "generated_at": gen_at.isoformat() if hasattr(gen_at, "isoformat") else str(gen_at),
        }
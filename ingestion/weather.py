import httpx

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"


def fetch_venue_weather(city: str, days: int = 5) -> dict:
    """Resolve a cricket venue city and return a multi-day match weather forecast."""
    geo_resp = httpx.get(
        GEOCODE_URL,
        params={"name": city, "count": 1, "language": "en", "format": "json"},
        timeout=15.0,
    )
    geo_resp.raise_for_status()
    results = geo_resp.json().get("results") or []
    if not results:
        raise ValueError(f"Could not geocode city: {city}")

    loc = results[0]
    forecast_resp = httpx.get(
        FORECAST_URL,
        params={
            "latitude": loc["latitude"],
            "longitude": loc["longitude"],
            "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,precipitation_sum,wind_speed_10m_max",
            "timezone": "auto",
            "forecast_days": days,
        },
        timeout=15.0,
    )
    forecast_resp.raise_for_status()
    daily = forecast_resp.json()["daily"]

    days_out = []
    for i, date_str in enumerate(daily["time"]):
        days_out.append(
            {
                "date": date_str,
                "temp_max_c": daily["temperature_2m_max"][i],
                "temp_min_c": daily["temperature_2m_min"][i],
                "rain_prob_pct": daily["precipitation_probability_max"][i],
                "rain_mm": daily["precipitation_sum"][i],
                "wind_max_kmh": daily["wind_speed_10m_max"][i],
            }
        )

    return {
        "city": loc["name"],
        "country": loc.get("country", ""),
        "timezone": forecast_resp.json().get("timezone", ""),
        "forecast": days_out,
    }
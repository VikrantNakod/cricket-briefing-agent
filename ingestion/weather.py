from collections import defaultdict
import httpx

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
MET_NO_URL = "https://api.met.no/weatherapi/locationforecast/2.0/compact"

USER_AGENT = "PitchPulse/1.0 (+https://github.com/VikrantNakod/cricket-briefing-agent)"

# Built-in coordinates for major cricket hubs to avoid burning geocoding calls on Render
KNOWN_VENUES: dict[str, tuple[str, str, float, float, str]] = {
    "perth": ("Perth", "Australia", -31.9522, 115.8614, "Australia/Perth"),
    "melbourne": ("Melbourne", "Australia", -37.8136, 144.9631, "Australia/Melbourne"),
    "sydney": ("Sydney", "Australia", -33.8688, 151.2093, "Australia/Sydney"),
    "adelaide": ("Adelaide", "Australia", -34.9285, 138.6007, "Australia/Adelaide"),
    "brisbane": ("Brisbane", "Australia", -27.4698, 153.0251, "Australia/Brisbane"),
    "hobart": ("Hobart", "Australia", -42.8821, 147.3272, "Australia/Hobart"),
    "mumbai": ("Mumbai", "India", 19.0760, 72.8777, "Asia/Kolkata"),
    "delhi": ("New Delhi", "India", 28.6139, 77.2090, "Asia/Kolkata"),
    "new delhi": ("New Delhi", "India", 28.6139, 77.2090, "Asia/Kolkata"),
    "bengaluru": ("Bengaluru", "India", 12.9716, 77.5946, "Asia/Kolkata"),
    "bangalore": ("Bengaluru", "India", 12.9716, 77.5946, "Asia/Kolkata"),
    "chennai": ("Chennai", "India", 13.0827, 80.2707, "Asia/Kolkata"),
    "kolkata": ("Kolkata", "India", 22.5726, 88.3639, "Asia/Kolkata"),
    "ahmedabad": ("Ahmedabad", "India", 23.0225, 72.5714, "Asia/Kolkata"),
    "hyderabad": ("Hyderabad", "India", 17.3850, 78.4867, "Asia/Kolkata"),
    "pune": ("Pune", "India", 18.5204, 73.8567, "Asia/Kolkata"),
    "johannesburg": ("Johannesburg", "South Africa", -26.2041, 28.0473, "Africa/Johannesburg"),
    "cape town": ("Cape Town", "South Africa", -33.9249, 18.4241, "Africa/Johannesburg"),
    "centurion": ("Centurion", "South Africa", -25.8603, 28.1894, "Africa/Johannesburg"),
    "durban": ("Durban", "South Africa", -29.8587, 31.0218, "Africa/Johannesburg"),
    "london": ("London", "United Kingdom", 51.5074, -0.1278, "Europe/London"),
    "manchester": ("Manchester", "United Kingdom", 53.4808, -2.2426, "Europe/London"),
    "birmingham": ("Birmingham", "United Kingdom", 52.4862, -1.8904, "Europe/London"),
    "leeds": ("Leeds", "United Kingdom", 53.8008, -1.5491, "Europe/London"),
    "colombo": ("Colombo", "Sri Lanka", 6.9271, 79.8612, "Asia/Colombo"),
    "galle": ("Galle", "Sri Lanka", 6.0535, 80.2210, "Asia/Colombo"),
    "kandy": ("Kandy", "Sri Lanka", 7.2906, 80.6337, "Asia/Colombo"),
    "pallekele": ("Kandy", "Sri Lanka", 7.2804, 80.7222, "Asia/Colombo"),
    "auckland": ("Auckland", "New Zealand", -36.8485, 174.7633, "Pacific/Auckland"),
    "wellington": ("Wellington", "New Zealand", -41.2865, 174.7762, "Pacific/Auckland"),
    "christchurch": ("Christchurch", "New Zealand", -43.5321, 172.6362, "Pacific/Auckland"),
    "lahore": ("Lahore", "Pakistan", 31.5204, 74.3587, "Asia/Karachi"),
    "karachi": ("Karachi", "Pakistan", 24.8607, 67.0011, "Asia/Karachi"),
    "rawalpindi": ("Rawalpindi", "Pakistan", 33.5651, 73.0169, "Asia/Karachi"),
    "dhaka": ("Dhaka", "Bangladesh", 23.8103, 90.4125, "Asia/Dhaka"),
    "dubai": ("Dubai", "United Arab Emirates", 25.2048, 55.2708, "Asia/Dubai"),
    "abu dhabi": ("Abu Dhabi", "United Arab Emirates", 24.4539, 54.3773, "Asia/Dubai"),
    "sharjah": ("Sharjah", "United Arab Emirates", 25.3463, 55.4209, "Asia/Dubai"),
    "bridgetown": ("Bridgetown", "Barbados", 13.1132, -59.5988, "America/Barbados"),
    "harare": ("Harare", "Zimbabwe", -17.8252, 31.0335, "Africa/Harare"),
    "dublin": ("Dublin", "Ireland", 53.3498, -6.2603, "Europe/Dublin"),
}


def _resolve_city(city: str) -> dict:
    """Resolve a city name to coordinates via cache -> Open-Meteo -> Nominatim."""
    key = city.strip().lower()
    short_key = key.split(",")[0].strip()
    if key in KNOWN_VENUES or short_key in KNOWN_VENUES:
        name, country, lat, lon, tz = KNOWN_VENUES.get(key) or KNOWN_VENUES[short_key]
        return {"name": name, "country": country, "latitude": lat, "longitude": lon, "timezone": tz}

    # Primary: Open-Meteo Geocoding
    try:
        geo_resp = httpx.get(
            GEOCODE_URL,
            params={"name": city, "count": 1, "language": "en", "format": "json"},
            timeout=10.0,
        )
        if geo_resp.status_code == 200:
            results = geo_resp.json().get("results") or []
            if results:
                loc = results[0]
                return {
                    "name": loc["name"],
                    "country": loc.get("country", ""),
                    "latitude": float(loc["latitude"]),
                    "longitude": float(loc["longitude"]),
                    "timezone": loc.get("timezone", ""),
                }
    except httpx.HTTPError as exc:
        print(f"[weather] Open-Meteo geocode failed for {city}: {exc}")

    # Fallback: OpenStreetMap Nominatim
    try:
        nom_resp = httpx.get(
            NOMINATIM_URL,
            params={"q": city, "format": "json", "limit": 1, "addressdetails": 1},
            headers={"User-Agent": USER_AGENT},
            timeout=10.0,
        )
        if nom_resp.status_code == 200:
            items = nom_resp.json() or []
            if items:
                item = items[0]
                addr = item.get("address") or {}
                return {
                    "name": addr.get("city") or addr.get("town") or item.get("name") or city,
                    "country": addr.get("country", ""),
                    "latitude": float(item["lat"]),
                    "longitude": float(item["lon"]),
                    "timezone": "UTC",
                }
    except httpx.HTTPError as exc:
        print(f"[weather] Nominatim geocode failed for {city}: {exc}")

    raise ValueError(f"Could not geocode city: {city}")


def _fetch_open_meteo(loc: dict, days: int) -> dict | None:
    """Primary forecast source (up to 16 days)."""
    try:
        resp = httpx.get(
            FORECAST_URL,
            params={
                "latitude": round(loc["latitude"], 4),
                "longitude": round(loc["longitude"], 4),
                "daily": (
                    "temperature_2m_max,temperature_2m_min,"
                    "precipitation_probability_max,precipitation_sum,wind_speed_10m_max"
                ),
                "timezone": "auto",
                "forecast_days": max(1, min(days, 16)),
            },
            timeout=10.0,
        )
        if resp.status_code == 429:
            print(f"[weather] Open-Meteo 429 rate-limited for {loc['name']}; switching to MET Norway")
            return None
        resp.raise_for_status()
        payload = resp.json()
        daily = payload["daily"]

        days_out = [
            {
                "date": date_str,
                "temp_max_c": daily["temperature_2m_max"][i],
                "temp_min_c": daily["temperature_2m_min"][i],
                "rain_prob_pct": daily["precipitation_probability_max"][i],
                "rain_mm": daily["precipitation_sum"][i],
                "wind_max_kmh": daily["wind_speed_10m_max"][i],
            }
            for i, date_str in enumerate(daily["time"])
        ]
        return {
            "city": loc["name"],
            "country": loc.get("country", ""),
            "timezone": payload.get("timezone", loc.get("timezone", "")),
            "forecast": days_out,
        }
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        print(f"[weather] Open-Meteo forecast failed for {loc['name']}: {exc}")
        return None


def _fetch_met_norway(loc: dict, days: int) -> dict | None:
    """Free, no-key fallback via MET Norway Locationforecast 2.0 (compact)."""
    try:
        resp = httpx.get(
            MET_NO_URL,
            params={
                "lat": round(loc["latitude"], 4),
                "lon": round(loc["longitude"], 4),
            },
            headers={"User-Agent": USER_AGENT},
            timeout=10.0,
        )
        resp.raise_for_status()
        timeseries = resp.json().get("properties", {}).get("timeseries") or []
        if not timeseries:
            return None

        buckets: dict[str, dict] = defaultdict(
            lambda: {"temps": [], "winds_kmh": [], "rain_mm": 0.0, "wet_symbol": False}
        )

        for entry in timeseries:
            day_str = entry["time"][:10]
            data = entry.get("data") or {}
            instant = (data.get("instant") or {}).get("details") or {}

            temp = instant.get("air_temperature")
            if temp is not None:
                buckets[day_str]["temps"].append(float(temp))

            wind_ms = instant.get("wind_speed")
            if wind_ms is not None:
                buckets[day_str]["winds_kmh"].append(float(wind_ms) * 3.6)

            # Avoid double-counting: hourly steps have next_1_hours, 6-hourly steps have next_6_hours
            period = data.get("next_1_hours") or data.get("next_6_hours") or {}
            precip = (period.get("details") or {}).get("precipitation_amount")
            if precip is not None:
                buckets[day_str]["rain_mm"] += float(precip)

            sym = (period.get("summary") or {}).get("symbol_code", "")
            if any(k in sym for k in ("rain", "shower", "sleet", "thunder")):
                buckets[day_str]["wet_symbol"] = True

        days_out = []
        for day_str in sorted(buckets.keys())[: max(1, days)]:
            b = buckets[day_str]
            if not b["temps"]:
                continue
            rain_mm = round(b["rain_mm"], 1)
            if rain_mm >= 5.0:
                rain_prob = 85
            elif rain_mm >= 1.0:
                rain_prob = 65
            elif rain_mm > 0.0:
                rain_prob = 35
            elif b["wet_symbol"]:
                rain_prob = 40
            else:
                rain_prob = 5

            days_out.append(
                {
                    "date": day_str,
                    "temp_max_c": round(max(b["temps"]), 1),
                    "temp_min_c": round(min(b["temps"]), 1),
                    "rain_prob_pct": rain_prob,
                    "rain_mm": rain_mm,
                    "wind_max_kmh": round(max(b["winds_kmh"]), 1) if b["winds_kmh"] else 0.0,
                }
            )

        if not days_out:
            return None

        return {
            "city": loc["name"],
            "country": loc.get("country", ""),
            "timezone": loc.get("timezone", "UTC"),
            "forecast": days_out,
        }
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        print(f"[weather] MET Norway fallback failed for {loc['name']}: {exc}")
        return None


def fetch_venue_weather(city: str, days: int = 5) -> dict:
    """Resolve a cricket venue city and return a multi-day match weather forecast."""
    loc = _resolve_city(city)

    result = _fetch_open_meteo(loc, days)
    if result is not None:
        return result

    result = _fetch_met_norway(loc, days)
    if result is not None:
        return result

    raise RuntimeError(f"Weather services unavailable for {loc['name']} (Open-Meteo and MET Norway failed)")
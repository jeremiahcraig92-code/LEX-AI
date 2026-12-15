"""Small optional Open-Meteo weather lookup (no API key required)."""
from __future__ import annotations
import json
from urllib.parse import urlencode
from urllib.request import Request, urlopen

WEATHER_CODES = {
    0: "Clear", 1: "Mostly clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Fog", 48: "Rime fog", 51: "Light drizzle", 53: "Drizzle", 55: "Dense drizzle",
    61: "Light rain", 63: "Rain", 65: "Heavy rain", 71: "Light snow", 73: "Snow",
    75: "Heavy snow", 80: "Rain showers", 81: "Showers", 82: "Heavy showers",
    95: "Thunderstorm", 96: "Thunderstorm with hail", 99: "Severe thunderstorm",
}

def _get_json(url: str):
    req = Request(url, headers={"User-Agent": "LEX-Desktop-Assistant/1.0"})
    with urlopen(req, timeout=8) as resp:
        return json.loads(resp.read().decode("utf-8"))

def current_weather(location: str) -> str:
    if not location.strip():
        return "Set LEX_HOME_LOCATION in .env to enable weather."
    geo_url = "https://geocoding-api.open-meteo.com/v1/search?" + urlencode({"name": location, "count": 1, "language": "en", "format": "json"})
    geo = _get_json(geo_url)
    results = geo.get("results") or []
    if not results:
        return f"Could not find weather location: {location}"
    place = results[0]
    params = {"latitude": place["latitude"], "longitude": place["longitude"], "current": "temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m", "timezone": "auto"}
    data = _get_json("https://api.open-meteo.com/v1/forecast?" + urlencode(params))
    cur = data.get("current") or {}
    code = cur.get("weather_code")
    condition = WEATHER_CODES.get(code, "Weather")
    where = ", ".join(x for x in (place.get("name"), place.get("admin1"), place.get("country")) if x)
    return f"{where}: {cur.get('temperature_2m', '—')}°C · {condition} · feels like {cur.get('apparent_temperature', '—')}°C · wind {cur.get('wind_speed_10m', '—')} km/h"

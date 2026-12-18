"""Send a daily weather and top-news email."""
import html
import logging
import os
import smtplib
import ssl
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import requests

# ---------------- SETTINGS ----------------
LATITUDE, LONGITUDE = 11.0168, 76.9558
PLACE_NAME = "Coimbatore"
TIMEZONE = "Asia/Kolkata"
LOOKAHEAD_HOURS = 12
# ------------------------------------------

BASE = Path(__file__).resolve().parent
TZ = ZoneInfo(TIMEZONE)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(BASE / "agent.log", encoding="utf-8"),
    ],
)
log = logging.getLogger("agent")

WMO = {
    0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Fog", 48: "Rime fog", 51: "Light drizzle", 53: "Drizzle",
    55: "Dense drizzle", 56: "Freezing drizzle", 57: "Freezing drizzle",
    61: "Light rain", 63: "Rain", 65: "Heavy rain", 66: "Freezing rain",
    67: "Freezing rain", 71: "Light snow", 73: "Snow", 75: "Heavy snow",
    77: "Snow grains", 80: "Light showers", 81: "Showers",
    82: "Violent showers", 85: "Snow showers", 86: "Snow showers",
    95: "Thunderstorm", 96: "Thunderstorm with hail",
    99: "Thunderstorm with hail",
}

NEWS_FEEDS = {
    "International news": (
        "https://news.google.com/rss/headlines/section/topic/WORLD"
        "?hl=en-US&gl=US&ceid=US:en"
    ),
    "India news": (
        "https://news.google.com/rss/headlines/section/country/IN"
        "?hl=en-IN&gl=IN&ceid=IN:en"
    ),
}


def load_env():
    values = {}
    for path in (BASE / ".env.txt", BASE / ".env"):
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                key, value = line.split("=", 1)
                key, value = key.strip(), value.strip().strip("\"'")
                if key and value:
                    values[key] = value
    for key, value in values.items():
        os.environ.setdefault(key, value)


def env(name):
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(
            f"Missing {name}. Set it as a GitHub Actions secret or in the .env file."
        )
    return value


def request_response(method, url, tries=3, **kwargs):
    for attempt in range(1, tries + 1):
        try:
            response = requests.request(method, url, timeout=20, **kwargs)
            if response.status_code >= 400:
                raise RuntimeError(f"HTTP {response.status_code}: {response.text[:200]}")
            return response
        except (requests.RequestException, RuntimeError) as exc:
            if attempt == tries:
                raise RuntimeError(str(exc)) from exc
            time.sleep(2 * attempt)


def request_json(method, url, **kwargs):
    try:
        return request_response(method, url, **kwargs).json()
    except ValueError as exc:
        raise RuntimeError(f"Invalid JSON response from {url}") from exc


def request_text(method, url, **kwargs):
    return request_response(method, url, **kwargs).text


def fetch_weather(when):
    params = {
        "latitude": LATITUDE,
        "longitude": LONGITUDE,
        "timezone": TIMEZONE,
        "forecast_days": 3,
        "current": "temperature_2m,relative_humidity_2m,apparent_temperature,"
                   "precipitation,weather_code,wind_speed_10m,wind_gusts_10m",
        "hourly": "temperature_2m,apparent_temperature,precipitation_probability,"
                  "precipitation,weather_code,wind_speed_10m",
        "daily": "temperature_2m_max,temperature_2m_min,sunrise,sunset",
    }
    raw = request_json(
        "GET", "https://api.open-meteo.com/v1/forecast", params=params
    )
    hourly = raw["hourly"]
    start = when.strftime("%Y-%m-%dT%H:00")
    first = next(i for i, value in enumerate(hourly["time"]) if value >= start)
    rows = [
        {key: values[i] for key, values in hourly.items()}
        for i in range(first, min(first + LOOKAHEAD_HOURS, len(hourly["time"])))
    ]
    day = raw["daily"]["time"].index(when.strftime("%Y-%m-%d"))
    return {
        "current": raw["current"],
        "hours": rows,
        "day": {key: values[day] for key, values in raw["daily"].items()},
    }


def parse_news_feed(xml_text):
    root = ET.fromstring(xml_text)
    channel = root.find("channel")
    if channel is None:
        raise ValueError("News RSS feed has no channel.")
    stories = []
    for item in channel.findall("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        source_element = item.find("source")
        source = (
            (source_element.text or "").strip()
            if source_element is not None else "News source"
        )
        if title and link:
            stories.append({"title": title, "link": link, "source": source})
        if len(stories) == 2:
            break
    if not stories:
        raise ValueError("News RSS feed contains no headlines.")
    return stories


def fetch_news():
    return {
        section: parse_news_feed(
            request_text("GET", url, headers={"User-Agent": "weather-news-agent/1.0"})
        )
        for section, url in NEWS_FEEDS.items()
    }


def table(title, rows, header=None):
    cell = "border:1px solid #d9dde2;padding:7px 10px;text-align:left;font-size:13px;"
    out = [
        f'<h3 style="font-size:14px;color:#3f4a56;margin:20px 0 6px">'
        f'{html.escape(title)}</h3>',
        '<table style="border-collapse:collapse;width:100%">',
    ]
    if header:
        out.append("<tr>" + "".join(
            f'<th style="{cell}background:#eef0f3">{html.escape(h)}</th>'
            for h in header
        ) + "</tr>")
    for row in rows:
        out.append("<tr>" + "".join(
            f'<td style="{cell}">{html.escape(str(value))}</td>'
            for value in row
        ) + "</tr>")
    return "".join(out) + "</table>"


def news_section_html(news):
    sections = []
    for section, stories in news.items():
        items = []
        for story in stories[:2]:
            link = story["link"]
            parsed = urlsplit(link)
            title = html.escape(story["title"])
            if parsed.scheme == "https" and parsed.netloc:
                title = f'<a href="{html.escape(link, quote=True)}">{title}</a>'
            items.append(
                f'<li style="margin:8px 0">{title} '
                f'<span style="color:#666">— {html.escape(story["source"])}</span></li>'
            )
        sections.append(
            f'<h3 style="font-size:14px;color:#3f4a56;margin:20px 0 6px">'
            f'{html.escape(section)}</h3><ol>{"".join(items)}</ol>'
        )
    return "".join(sections)


def news_section_text(news):
    lines = []
    for section, stories in news.items():
        lines.append(f"\n{section}")
        lines.extend(
            f"  {index}. {story['title']} — {story['source']} ({story['link']})"
            for index, story in enumerate(stories[:2], start=1)
        )
    return "\n".join(lines)


def build_report(when):
    weather = fetch_weather(when)
    news = fetch_news()
    current, day = weather["current"], weather["day"]
    sections = [
        (
            f"Conditions as of {current['time'][11:16]}",
            [
                ("Sky", WMO.get(current["weather_code"], "Unknown")),
                ("Temperature", f"{current['temperature_2m']} °C "
                                f"(feels {current['apparent_temperature']} °C)"),
                ("Humidity", f"{current['relative_humidity_2m']}%"),
                ("Wind", f"{current['wind_speed_10m']} km/h, "
                         f"gusts {current['wind_gusts_10m']} km/h"),
                ("Day range", f"{day['temperature_2m_min']} to "
                              f"{day['temperature_2m_max']} °C"),
                ("Sunrise / Sunset", f"{day['sunrise'][11:]} / {day['sunset'][11:]}"),
            ],
            None,
        ),
        (
            "Hourly outlook",
            [
                (
                    hour["time"][11:],
                    WMO.get(hour["weather_code"], "Unknown"),
                    f"{hour['temperature_2m']:.0f} °C",
                    f"{hour['precipitation_probability'] or 0}%",
                    f"{hour['precipitation']} mm",
                    f"{hour['wind_speed_10m']:.0f} km/h",
                )
                for hour in weather["hours"]
            ],
            ("Time", "Sky", "Temp", "Rain chance", "Rain", "Wind"),
        ),
    ]
    title = f"Weather and news brief: {PLACE_NAME}, {when:%d %b %Y}"
    note = f"Weather data: Open-Meteo. News: Google News RSS."
    body = (
        '<div style="font-family:Arial,sans-serif;color:#333;max-width:640px">'
        f'<h2 style="font-size:18px;color:#3f4a56">{html.escape(title)}</h2>'
        + "".join(table(*section) for section in sections)
        + news_section_html(news)
        + f'<p style="font-size:11px;color:#777;margin-top:18px">'
          f'{html.escape(note)}</p></div>'
    )
    text = "\n".join(
        [title]
        + [
            f"\n{name}\n" + "\n".join(
                "  " + " | ".join(map(str, row)) for row in rows
            )
            for name, rows, _ in sections
        ]
        + [news_section_text(news), "", note]
    )
    return {"subject": title, "html": body, "text": text}


def smtp_login():
    server = smtplib.SMTP_SSL(
        "smtp.gmail.com",
        465,
        timeout=20,
        context=ssl.create_default_context(),
    )
    server.login(
        env("GMAIL_ADDRESS"),
        env("GMAIL_APP_PASSWORD").replace(" ", "")
    )
    return server

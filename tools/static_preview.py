#!/usr/bin/env python3
"""Build a static, server-free preview of dashboard pages that read only JSON feeds.

Prototype for the static-site migration (docs/architecture/STATIC_SITE_PLAN.md).
It renders templates without the 5-minute dashboard.py build: the page is the
template with its placeholders filled by constants, and every number comes from
the JSON feeds the publisher already writes.

  python3 tools/static_preview.py --feeds /path/to/feeds --out /tmp/hws-static --serve
"""
from __future__ import annotations

import argparse
import ast
import datetime as dt
import functools
import http.server
import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "weathercam_dashboard" / "templates"
ASSETS = ("site.css", "site.js", "favicon.svg", "favicon.png", "logo.svg", "logo.png", "banner.jpg")
HEAD = (
    '<link rel="icon" href="favicon.png" type="image/png">'
    '<link rel="stylesheet" href="site.css"><script src="site.js"></script></head>'
)
# Pages whose data comes entirely from feeds fetched in the browser.
PAGES = {"rainfall.html": "Rainfall", "mobile.html": "Mobile", "compare.html": "Compare", "records.html": "Records", "wind.html": "Wind", "graphs.html": "Graphs",
         "almanac.html": "Almanac", "forecast.html": "Forecast", "radar.html": "Radar", "webcam.html": "Webcam",
         "news.html": "News", "reports.html": "Reports", "health.html": "HWS Health", "about.html": "About"}
# Pages that load <page>.data.json (their embedded data in the live build), and templates shared between pages.
DATA_PAGES = ("almanac.html", "forecast.html", "radar.html", "webcam.html", "news.html", "about.html")
HEALTH_VIEWS = (("overview", "Overview"), ("webcam", "Webcam"), ("meteobridge", "Meteobridge"), ("pi", "Raspberry Pi"),
                ("live", "Current details"), ("events", "Events"), ("reports", "Reports"), ("weather", "Weather"), ("insights", "Insights"), ("quality", "Data quality"))
HEALTH_NAV = ('<nav id="viewNav" class="health-nav" aria-label="Health sections">'
              + "".join(f'<label class="health-tab" for="view-{k}">{v}</label>' for k, v in HEALTH_VIEWS) + "</nav>")
TEMPLATE_FOR = {"about.html": "info.html", "health.html": "dashboard.html"}
FEEDS = (
    "weather-live.json",
    "weather_minute_records.json",
    "weather_rainfall_daily.json",
    "weather_rainfall_minute.json",
    "weather_rainfall_today.json",
    "weather_stations_compare.json",
    "dashboard_forecast.json",
    "weather_wind_rose.json",
    "weather_graphs.json",
)


def _dashboard_records():
    """Pull records_data and LEGACY_RECORDS out of the dashboard include files.

    Those files are exec'd into dashboard.py's namespace and are not importable, so
    only the two definitions needed here are extracted and evaluated.
    """
    pkg = ROOT / "weathercam_dashboard"
    ns: dict = {"num": _num}
    for filename, names in (("forecast.py", {"records_data", "PLAUSIBLE"}), ("extras.py", {"LEGACY_RECORDS"})):
        tree = ast.parse((pkg / filename).read_text())
        keep = [
            n for n in tree.body
            if (isinstance(n, ast.FunctionDef) and n.name in names)
            or (isinstance(n, ast.Assign) and any(getattr(x, "id", None) in names for x in n.targets))
        ]
        exec(compile(ast.Module(keep, []), filename, "exec"), ns)
    return ns["LEGACY_RECORDS"], ns["records_data"]


def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v == v else None


def derive_feeds(feeds: Path, out: Path) -> None:
    """Write the feeds compare/records need from weather_daily_history.json.

    In production the publisher would write these two files itself.
    """
    source = feeds / "weather_daily_history.json"
    if not source.exists():
        print(f"warning: {source.name} not found; compare and records will be empty", file=sys.stderr)
        return
    LEGACY_RECORDS, records_data = _dashboard_records()

    history = json.loads(source.read_text())
    daily = [{"date": d, **v} for d, v in sorted(history.get("days", {}).items())]
    now = dt.datetime.now(dt.timezone.utc)
    (out / "weather_daily_series.json").write_text(json.dumps(daily))
    extra = feeds / "weather_minute_records.json"
    minute = None
    if extra.exists():
        data = json.loads(extra.read_text())
        minute = {"since": data.get("since"), "archive": bool(data.get("archive")), "records": data.get("records")}
    (out / "weather_records.json").write_text(json.dumps({
        "legacy": LEGACY_RECORDS,
        "records": records_data(daily, now),
        "year_records": history.get("year_records"),
        "minute_records": minute,
    }))


def derive_page_data(feeds: Path, out: Path) -> None:
    """Write <page>.data.json for each data page.

    The publisher writes these itself once the new release is installed; until then
    the data is read from the embedded JSON of the already published page.
    """
    for name in DATA_PAGES:
        target = out / (name[:-5] + ".data.json")
        published = feeds / target.name
        page = feeds / name
        if published.exists():
            shutil.copyfile(published, target)
        elif page.exists():
            match = re.search(r'<script type="application/json" id="data">(.*?)</script>', page.read_text(), re.S)
            if match:
                target.write_text(match.group(1).replace("<\\/", "</"))
                continue
            print(f"warning: no embedded data in {name}", file=sys.stderr)
        else:
            print(f"warning: no data for {name}", file=sys.stderr)


def derive_graphs_feed(feeds: Path, out: Path) -> None:
    """weather_graphs.json is published by the live build; otherwise lift it from the published graphs page."""
    target = out / "weather_graphs.json"
    if (feeds / target.name).exists():
        shutil.copyfile(feeds / target.name, target)
        return
    page = feeds / "graphs.html"
    match = page.exists() and re.search(r'<script type="application/json" id="graph-data">(.*?)</script>', page.read_text(), re.S)
    if match:
        target.write_text(match.group(1).replace("<\\/", "</"))
    else:
        print("warning: no graphs data found", file=sys.stderr)


def derive_health_data(feeds: Path, out: Path) -> None:
    """dashboard-data.json is published by the live build; otherwise lift it from the published health page."""
    target = out / "dashboard-data.json"
    if (feeds / target.name).exists():
        shutil.copyfile(feeds / target.name, target)
        return
    page = feeds / "health.html"
    match = page.exists() and re.search(r'<script type="application/json" id="dashboard-data">(.*?)</script>', page.read_text(), re.S)
    if match:
        target.write_text(match.group(1).replace("<\\/", "</"))
    else:
        print("warning: no health data found", file=sys.stderr)


def render(name: str, title: str, nav: str) -> str:
    text = (TEMPLATES / TEMPLATE_FOR.get(name, name)).read_text()
    text = text.replace("__VERSION__", "static").replace("__NAV__", nav)
    text = text.replace("__HEALTH_NAV__", HEALTH_NAV if name == "health.html" else "")
    # Empty embedded data: the page falls back to its feed fetches.
    text = text.replace("__DATA__", "" if name in DATA_PAGES or name in ("reports.html", "health.html") else '{"graphs":{"daily":[]}}', 1)
    text = text.replace("</head>", HEAD, 1)
    return re.sub(r"<title>.*?</title>", f"<title>Harpenden Weather Station - {title}</title>", text, count=1, flags=re.S)


def build(out: Path, feeds: Path | None) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for asset in ASSETS:
        shutil.copyfile(TEMPLATES / asset, out / asset)
    nav = '<nav class="hws-nav">' + "".join(
        f'<a class="s-btn" href="{n}">{t}</a>' for n, t in PAGES.items()
    ) + "</nav>"
    for name, title in PAGES.items():
        (out / name).write_text(render(name, title, nav))
    if feeds:
        for feed in FEEDS:
            if (feeds / feed).exists():
                shutil.copyfile(feeds / feed, out / feed)
            else:
                print(f"warning: feed {feed} not found in {feeds}", file=sys.stderr)
        derive_feeds(feeds, out)
        derive_page_data(feeds, out)
        derive_health_data(feeds, out)
        derive_graphs_feed(feeds, out)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=Path("/tmp/hws-static"))
    ap.add_argument("--feeds", type=Path, help="directory containing the published JSON feeds")
    ap.add_argument("--serve", type=int, nargs="?", const=8099, help="serve on this port (default 8099)")
    args = ap.parse_args()
    build(args.out, args.feeds)
    print(f"Built {len(PAGES)} page(s) in {args.out}")
    if args.serve:
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(args.out))
        print(f"http://127.0.0.1:{args.serve}/rainfall.html  (Ctrl-C to stop)")
        http.server.ThreadingHTTPServer(("127.0.0.1", args.serve), handler).serve_forever()


if __name__ == "__main__":
    main()

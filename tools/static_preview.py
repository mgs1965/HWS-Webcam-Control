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
import functools
import http.server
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
PAGES = {"rainfall.html": "Rainfall", "mobile.html": "Mobile"}
FEEDS = (
    "weather-live.json",
    "weather_rainfall_daily.json",
    "weather_rainfall_minute.json",
    "weather_rainfall_today.json",
    "weather_stations_compare.json",
    "dashboard_forecast.json",
)


def render(name: str, title: str, nav: str) -> str:
    text = (TEMPLATES / name).read_text()
    text = text.replace("__VERSION__", "static").replace("__NAV__", nav)
    # Empty embedded data: the page falls back to its feed fetches.
    text = text.replace("__DATA__", '{"graphs":{"daily":[]}}', 1)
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

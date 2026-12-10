from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import static_preview  # noqa: E402


def test_page_data_comes_from_published_feed_or_embedded_page(tmp_path):
    feeds, out = tmp_path / "feeds", tmp_path / "out"
    feeds.mkdir()
    out.mkdir()
    (feeds / "news.data.json").write_text('{"news":[1]}')
    (feeds / "forecast.html").write_text(
        '<script type="application/json" id="data">{"forecast":{"a":"<\\/b>"}}</script>'
    )
    static_preview.derive_page_data(feeds, out)
    assert json.loads((out / "news.data.json").read_text()) == {"news": [1]}
    assert json.loads((out / "forecast.data.json").read_text()) == {"forecast": {"a": "</b>"}}
    assert not (out / "almanac.data.json").exists()


def test_health_data_lifted_from_published_health_page(tmp_path):
    feeds, out = tmp_path / "feeds", tmp_path / "out"
    feeds.mkdir()
    out.mkdir()
    (feeds / "health.html").write_text(
        '<script type="application/json" id="dashboard-data">{"metrics":{"a":"<\\/b>"}}</script>'
    )
    static_preview.derive_health_data(feeds, out)
    assert json.loads((out / "dashboard-data.json").read_text()) == {"metrics": {"a": "</b>"}}


def test_graphs_feed_lifted_from_published_graphs_page(tmp_path):
    feeds, out = tmp_path / "feeds", tmp_path / "out"
    feeds.mkdir()
    out.mkdir()
    (feeds / "graphs.html").write_text(
        '<script type="application/json" id="graph-data">{"graphs":{"a":"<\\/b>"}}</script>'
    )
    static_preview.derive_graphs_feed(feeds, out)
    assert json.loads((out / "weather_graphs.json").read_text()) == {"graphs": {"a": "</b>"}}

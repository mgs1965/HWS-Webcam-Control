from pathlib import Path
import ast
import importlib.util
import hashlib
import json
import logging
import os
import pytest
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from hws_testlib import ROOT, VERSION, NUM, load_source_module, load_v52_namespace, load_timelapse_functions, _load_dashboard, _camera_namespace, _dash


def test_dashboard_payload():
    dashboard = (ROOT / 'weathercam_dashboard/dashboard.py').read_text(encoding='utf-8')
    template = (ROOT / 'weathercam_dashboard/templates/dashboard.html').read_text(encoding='utf-8')
    assert f"V='{NUM}'" in dashboard
    assert f"'release':'{VERSION}'" in dashboard
    assert "('month',None)" in dashboard
    assert 'incidents' in dashboard
    assert "'process_memory':('health','memory.process_rss_bytes',1/1048576)" in dashboard
    assert 'V49.11.2' not in template
    assert 'data-view="gallery"' not in template
    for view in ('live', 'events', 'reports'):
        assert f'id="{view}"' in template
    for view in ('trends', 'advanced', 'archive'):
        assert f'id="{view}"' not in template and f'id="view-{view}"' not in template
    assert 'Diagnostics</button>' not in template
    assert 'data-view="controller"' not in template
    for period in ('24h', '7d', 'month'):
        assert f'data-period="{period}"' in template
    assert 'id="processMemoryChart"' not in template and 'id="healthActivity"' in template
    assert 'id="trendCharts"' in template
    assert "D.series?.[period]?.[key]" in template
    assert template.count('__DATA__') == 1
    assert "dataText.startsWith('{')?JSON.parse(dataText):(()=>{" in template
    assert "template.replace('__DATA__'" in dashboard
    assert "template.count('__DATA__') != 1:raise RuntimeError" in dashboard
    for view in ('live', 'events', 'reports'):
        assert f'id="view-{view}"' in template
    assert '__HEALTH_NAV__' in template
    assert '#view-live:checked~.page #live' in template
    assert '#view-reports:checked~.page #reports' in template
    assert template.index('id="view-live"') < template.index('<div class="page">')
    assert "document.querySelectorAll('.view-select')" in template
    assert 'Last 24 hours' in template
    assert 'Last 7 Days' in template
    assert 'This Calendar Month' in template
    assert 'Recent events' in template
    assert 'Raspberry Pi status' in template
    assert 'id="piStats"' in template
    assert "'cpu_load_percent'" in dashboard
    assert "mode_effectiveness(telemetry_rows,now)" in dashboard
    assert 'id="modePerformanceRows"' in template
    assert 'id="modeTransitions"' in template
    assert 'renderModePerformance();' in template
    assert 'id="captureCompletenessChart"' in template
    graphs = (ROOT / 'weathercam_dashboard/templates/graphs.html').read_text(encoding='utf-8')
    for key in ('cpu_temperature', 'cpu_load', 'system_memory', 'disk_used', 'throttling'):
        assert f"'{key}'" in graphs
    assert 'id="timelapseStats"' in template
    assert 'id="recommendations"' in template
    assert 'Export this period as CSV' in template
    assert 'Export daily reports as CSV' in template
    assert "'coverage':chart_coverage" in dashboard
    assert "'timeline_events':timeline_events" in dashboard
    assert 'older_index%5==0' in dashboard

def test_dashboard_daily_reports_ignore_malformed_files(tmp_path):
    dashboard = load_source_module('dashboard_reports_source', ROOT / 'weathercam_dashboard/dashboard.py')
    dashboard.LD = tmp_path
    (tmp_path / 'daily_health_20261118.json').write_text('{"date":"2026-11-18","captures":900}')
    (tmp_path / 'daily_health_20261119.json').write_text('{malformed')

    reports = dashboard.daily_health_reports()

    assert len(reports) == 1
    assert reports[0]['date'] == '2026-11-18'
    assert reports[0]['captures'] == 900

def test_dashboard_sample_coverage_uses_valid_readings():
    dashboard = load_source_module('dashboard_coverage_source', ROOT / 'weathercam_dashboard/dashboard.py')
    start = datetime.now(timezone.utc)
    rows = [
        {'_ts': start, 'cpu': 42},
        {'_ts': start + timedelta(minutes=5), 'cpu': None},
        {'_ts': start + timedelta(minutes=10), 'cpu': 56},
    ]

    coverage = dashboard.sample_coverage(rows, 'cpu')

    assert coverage['samples'] == 2
    assert coverage['first'] == start.isoformat()
    assert coverage['last'] == (start + timedelta(minutes=10)).isoformat()

def test_dashboard_telemetry_sampling_preserves_30_day_span(tmp_path):
    dashboard = load_source_module('dashboard_telemetry_source', ROOT / 'weathercam_dashboard/dashboard.py')
    dashboard.TD = tmp_path
    filename = tmp_path / 'camera_telemetry_v4_202611.csv'
    start = datetime.now(timezone.utc) - timedelta(days=30)
    with filename.open('w', encoding='utf-8', newline='') as output:
        output.write('capture_time,brightness_raw\n')
        for index in range(121):
            output.write(f'{(start + timedelta(hours=6 * index)).isoformat()},{index}\n')

    rows = dashboard.telemetry()

    assert rows
    assert rows[-1]['_ts'] - rows[0]['_ts'] > timedelta(days=28)
    assert len(rows) < 121

def test_weather_fog_risk(tmp_path):
    scene = load_v52_namespace(tmp_path, 'scene_analysis.py')
    risk = scene['weather_fog_risk']
    assert risk({'temperature_c': 5.6, 'dew_point_c': 5.0, 'humidity_percent': 97}) == 'HIGH'
    assert risk({'temperature_c': 5.6, 'dew_point_c': 3.6, 'humidity_percent': 91}) == 'MODERATE'
    assert risk({'temperature_c': 15.0, 'dew_point_c': 5.0, 'humidity_percent': 50}) == 'LOW'
    assert risk({'temperature_c': 5.0, 'humidity_percent': 100}) == 'HIGH'
    assert risk({'temperature_c': 5.0}) is None and risk(None) is None

def test_dashboard_weather_history_and_insight(tmp_path):
    dashboard = load_source_module('dashboard_weather_source', ROOT / 'weathercam_dashboard/dashboard.py')
    dashboard.LD = tmp_path
    now = datetime(2026, 11, 20, 18, 0, tzinfo=timezone.utc)
    assert dashboard.weather_history() is None
    (tmp_path / 'weather_station_history.json').write_text('{"daily":[{"date":"2026-11-19","temp_max_c":9.1}]}')
    assert dashboard.weather_history()['daily'][0]['temp_max_c'] == 9.1
    (tmp_path / 'scene').mkdir()
    rows = [{'timestamp': (now - timedelta(hours=h)).isoformat(), 'humidity_percent': 80 + h, 'fog_index': None} for h in (30, 3, 1)]
    (tmp_path / 'scene' / 'scene_20261120.jsonl').write_text('\n'.join(json.dumps(r) for r in rows) + '\nnot json\n')
    history = dashboard.scene_history(now)
    assert [p['humidity_percent'] for p in history] == [83.0, 81.0]
    weather = {'humidity_percent': 96, 'temperature_c': 5.6, 'dew_point_c': 5.0, 'temp_change_1h_c': -3.4, 'rain_rate_mm_h': 1.2}
    reasons = dashboard.weather_insight(weather, {'fog_risk': 'HIGH'})
    assert len(reasons) == 3 and 'Fog risk high' in reasons[0]
    assert dashboard.weather_insight(None, None) == []
    lightning = dashboard.weather_insight({'lightning_strikes_last_min': 2, 'wind_gust_max_today_mph': 30}, None)
    assert any('Lightning' in r for r in lightning) and any('Gusts' in r for r in lightning)
    assert dashboard.weather_series(now) == []
    samples = [{'t': (now - timedelta(hours=h)).isoformat(), 'temperature_c': 5 + h} for h in (30, 2, 1)]
    (tmp_path / 'weather_station_series.json').write_text(json.dumps({'samples': samples}))
    assert [p['temperature_c'] for p in dashboard.weather_series(now)] == [7.0, 6.0]

def test_station_analytics(tmp_path):
    dashboard = load_source_module('dashboard_analytics_source', ROOT / 'weathercam_dashboard/dashboard.py')
    dashboard.LD = tmp_path
    noon = datetime(2026, 6, 21, 11, 0, tzinfo=timezone.utc)
    cloudy = dashboard.solar_check({'solar_radiation_wm2': 100}, {'cloud_cover_pct': 5}, noon)
    assert cloudy['verdict'] == 'CAMERA_CLEARER' and cloudy['solar_cloud_pct'] > 80
    assert dashboard.solar_check({'solar_radiation_wm2': 100}, {}, datetime(2026, 12, 21, 0, 0, tzinfo=timezone.utc)) is None
    history = {'year_records': {'temp_max_c': {'value': 30.0}, 'pressure_min_hpa': {'value': 980.0}}}
    assert dashboard.record_notes({'temperature_c': 31, 'pressure_hpa': 1000}, history)[0].startswith('Year-to-date temperature high')
    assert dashboard.record_notes({'temperature_c': 20}, history) == []
    assert 'Freezing' in dashboard.frost_notes({'temperature_c': -1})[0] and 'Frost risk' in dashboard.frost_notes({'temperature_c': 2, 'dew_point_c': 0})[0]
    assert dashboard.frost_notes({'temperature_c': 10}) == []
    series = [{'t': (noon + timedelta(minutes=5 * i)).isoformat(), 'wind_direction_deg': 90, 'wind_speed_mph': 4, 'lightning_strikes_today': 0 if i < 2 else 3,
               'temperature_c': 5, 'dew_point_c': 4.5, 'humidity_percent': 97} for i in range(8)]
    rose = dashboard.wind_rose(series, {})
    assert rose['percent'][4] == 100.0
    messages = [e['message'] for e in dashboard.weather_events(series)]
    assert any(m.startswith('Lightning') for m in messages) and any(m.startswith('Fog') for m in messages)
    assert dashboard.weather_summary(series)['lightning_today'] == 3.0

def test_dashboard_moon_and_disk_forecast(tmp_path, monkeypatch):
    dash = _load_dashboard(tmp_path, monkeypatch)
    moon = dash.moon_phase(datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc))
    assert moon['phase'] == 'Full moon' and moon['illumination_percent'] > 95
    now = datetime(2026, 11, 20, tzinfo=timezone.utc)
    rows = [{'_ts': now - timedelta(hours=h), 'storage': {'used_percent': 50 - h / 24}} for h in range(117, -1, -3)]
    forecast = dash.disk_forecast(rows, now)
    assert forecast['percent_per_day'] > 0 and forecast['days_to_full'] > 0
    assert dash.disk_forecast(rows[:5], now) is None

def test_dashboard_template_and_event_tag():
    dashboard = (ROOT / 'weathercam_dashboard/dashboard.py').read_text(encoding='utf-8')
    template = (ROOT / 'weathercam_dashboard/templates/dashboard.html').read_text(encoding='utf-8')
    assert '[MODE TRANSITION]' in dashboard and '[MODE CHANGE]' not in dashboard
    for ident in ('sunStats', 'modeStrip', 'eventStrip', 'calendarGrid', 'libraryRows', 'storageRows', 'gainChart', 'nightToggle'):
        assert f'id="{ident}"' in template

def test_insights_events_forecast_and_statistics(tmp_path):
    dash = _dash(tmp_path)
    now = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
    scene = [{'t': now - timedelta(minutes=60 - i), 'fog_index': 5 + i * 1.0, 'humidity_percent': 92 + i * 0.1, 'temperature_c': 8 - i * 0.05,
              'alerts': [], 'mode': 'DAY', 'cloud_cover_pct': 50.0, 'rain_rate_mm_h': 0.0} for i in range(61)]
    scene.append({'t': now, 'fog_index': 60.0, 'humidity_percent': 95, 'temperature_c': 5, 'alerts': [], 'mode': 'DAY', 'cloud_cover_pct': 50.0, 'rain_rate_mm_h': 6.0})
    events = dash.smart_events(scene, [], now)
    kinds = {e['message'].split(':')[0] for e in events}
    assert 'Rapid fog formation' in kinds and 'Heavy rain onset' in kinds

    tele = [{'_ts': now - timedelta(minutes=i), 'image_quality_score': str(90 - i * 0.5), 'sharpness_score': '50', 'camera_mode': 'DAY'} for i in range(0, 60)]
    forecast = dash.quality_forecast(tele, now)
    assert forecast['next_hour']['label'] and 0 <= forecast['next_hour']['score'] <= 100
    assert dash.quality_forecast([], now) is None

    low = [{'_ts': now - timedelta(minutes=i), 'image_quality_score': '30'} for i in range(10)]
    why = dash.quality_explanation(scene, low, now)
    assert why['status'] == 'POOR' and 'humidity' in why['text']

    corr = dash.correlations(scene, tele, now)
    assert corr['items'][0]['n'] >= 30 and corr['items'][0]['r'] is not None

    stats_path = tmp_path / 'stats.json'
    days = dash.update_daily_stats(stats_path, tele, scene, [], now + timedelta(days=1))
    assert '2026-11-20' in days and stats_path.exists()
    report = dash.long_term_report(days)
    assert report['months'][0]['month'] == '2026-11' and report['year'] is None

def test_station_status_flags_stale_data(tmp_path):
    dash = _dash(tmp_path)
    now = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
    assert dash.station_status(now)['known'] is False
    (tmp_path / 'weather_station.json').write_text(json.dumps({'updated': (now - timedelta(minutes=30)).isoformat()}))
    assert dash.station_status(now)['stale'] is True
    (tmp_path / 'weather_station.json').write_text(json.dumps({'updated': now.isoformat(), 'bridge_data_age_s': 700}))
    assert dash.station_status(now)['stale'] is True
    (tmp_path / 'weather_station.json').write_text(json.dumps({'updated': now.isoformat(), 'bridge_data_age_s': 5}))
    assert dash.station_status(now)['stale'] is False

def test_console_page_is_generated(tmp_path, monkeypatch):
    dash = _dash(tmp_path)
    monkeypatch.setattr(dash, 'OUT', tmp_path / 'out')
    dash.generate(False)
    page = (tmp_path / 'out' / 'console.html').read_text()
    assert 'Wind compass' in page and '__DATA__' not in page and 'HWS.refreshWeather' in page

def test_graph_data_buckets_and_pages(tmp_path, monkeypatch):
    dash = _dash(tmp_path)
    now = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
    series = [{'t': (now - timedelta(minutes=i)).isoformat(), 'temperature_c': 10.0 + (i % 2), 'wind_gust_mph': i, 'rain_today_mm': 1.0} for i in range(120)]
    scene = [{'t': now - timedelta(hours=i), 'temperature_c': 5.0, 'rain_rate_mm_h': None} for i in range(48)]
    graphs = dash.graph_data(now, series, scene, {'2026-11-19': {'temp_max_c': 9.0}}, {'daily': [{'date': '2026-11-18', 'temp_max_c': 8.0, 'temp_min_c': 1.0}]})
    day = graphs['24h']
    assert len(day['t']) == len(day['temperature_c']) <= 25 and 10.0 <= day['temperature_c'][0] <= 11.0
    assert max(day['wind_gust_mph']) == 119 or max(day['wind_gust_mph']) >= 115
    assert len(graphs['7d']['t']) >= 47 and graphs['7d']['temperature_c'][0] == 5.0
    assert [d['date'] for d in graphs['daily']] == ['2026-11-18', '2026-11-19']
    monkeypatch.setattr(dash, 'OUT', tmp_path / 'out')
    dash.generate(False)
    page = (tmp_path / 'out' / 'graphs.html').read_text()
    assert '__DATA__' not in page and 'graph-data' in page

def test_forecast_parse_cache_and_site_pages(tmp_path, monkeypatch):
    import io, json as _json, urllib.request
    dash = _dash(tmp_path)
    series = [{'time': f'2026-11-22T{h:02d}:00:00Z', 'data': {'instant': {'details': {'air_temperature': 5.0 + h / 4, 'wind_speed': 4.0, 'wind_from_direction': 225, 'relative_humidity': 80, 'cloud_area_fraction': 50, 'air_pressure_at_sea_level': 1010}},
              'next_1_hours': {'summary': {'symbol_code': 'rain'}, 'details': {'precipitation_amount': 0.5}}}} for h in range(24)]
    doc = {'properties': {'timeseries': series}}
    calls = []

    class Reply(io.BytesIO):
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
    monkeypatch.setattr(urllib.request, 'urlopen', lambda req, timeout=0: calls.append(req) or Reply(_json.dumps(doc).encode()))
    dash.FORECAST_ENABLED = True
    now = datetime(2026, 11, 22, 8, 0, tzinfo=timezone.utc)
    result = dash.forecast_data(now)
    assert len(result['hourly']) == 24 and result['hourly'][0]['wind_mph'] == 8.9 and result['daily'][0]['rain_mm'] == 12.0
    assert 'HWS-Webcam-Control' in calls[0].get_header('User-agent')
    dash.forecast_data(now + timedelta(minutes=10))
    assert len(calls) == 1
    monkeypatch.setattr(urllib.request, 'urlopen', lambda req, timeout=0: (_ for _ in ()).throw(OSError('offline')))
    assert dash.forecast_data(now + timedelta(hours=3))['stale'] is True
    assert dash.forecast_data(now + timedelta(hours=20)) is None
    dash.FORECAST_ENABLED = False
    monkeypatch.setattr(dash, 'OUT', tmp_path / 'out')
    dash.generate(False)
    for name in ('forecast.html', 'about.html', 'station.html', 'mobile.html', 'graphs.html', 'console.html', 'dashboard.html'):
        page = (tmp_path / 'out' / name).read_text()
        assert '__DATA__' not in page and '__NAV__' not in page and 'forecast.html' in page

def test_daily_rainfall_total_reaches_graph_data(tmp_path):
    dash = _dash(tmp_path)
    day = datetime(2026, 11, 19, 12, 0, tzinfo=timezone.utc).date()
    scene = [{'t': datetime(2026, 11, 19, h, 0, tzinfo=timezone.utc), 'rain_today_mm': h / 4} for h in range(24)]
    assert dash._day_stats(day, [], scene, None)['rain_mm'] == 5.75
    now = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
    graphs = dash.graph_data(now, [], [], {'2026-11-19': {'rain_mm': 5.75}}, {'daily': [{'date': '2026-11-18', 'rain_mm': 2.0}]})
    assert [d['rain_mm'] for d in graphs['daily']] == [2.0, 5.75]

def test_meteobridge_daily_history_reaches_year_graph(tmp_path):
    dash = _dash(tmp_path)
    now = datetime(2026, 11, 23, 12, tzinfo=timezone.utc)
    graphs = dash.graph_data(now, [], [], {}, local_daily={
        '2025-12-01': {'rain_mm': 4.0, 'cpu_load_avg': 21.3, 'current_avg': 0.42},
        '2026-11-23': {'rain_mm': 0.0, 'cpu_load_avg': 15.0},
    })
    assert graphs['daily'][0]['cpu_load_avg'] == 21.3
    assert graphs['daily'][0]['current_avg'] == 0.42
    assert graphs['daily'][1]['rain_mm'] == 0.0

def test_graph_category_switch_and_meteobridge_monthly_data():
    import shutil
    if not shutil.which('node'):
        pytest.skip('Node is required for the graph submenu regression')
    template = (ROOT / 'weathercam_dashboard/templates/graphs.html').read_text(encoding='utf-8')
    specs = template[template.index('const PERIODS='):template.index('const MINSPAN=')]
    script = template[template.index("const year=document.getElementById('year')"):template.index('</script></body>')]
    harness = r"""
const assert=require('node:assert/strict');
const G={daily:[
 {date:'2024-01-02',cpu_load_avg:0,uptime_last:10,signal_min:5,signal_max:20},
 {date:'2024-01-31',cpu_load_avg:20,uptime_last:30,signal_min:3,signal_max:25},
 {date:'2025-08-01',rain_mm:4}
], '24h':{t:['2024-01-01T00:00:00Z'],cpu_load_percent:[10]}};
const has=v=>v!==null&&v!==undefined&&isFinite(Number(v));
class Element {
 constructor(){this.children=[];this.dataset={};this.classList={toggle(){}};this.value='';this.hidden=false;this.listeners={};this.text=''}
 set textContent(v){this.text=v;if(v===''){this.children=[];this.value=''}}
 get textContent(){return this.text}
 get options(){return this.children}
 append(child){this.children.push(child);if(this===yearNode&&!this.value)this.value=child.value}
 setAttribute(){}
 addEventListener(event,fn){this.listeners[event]=fn}
 click(){this.listeners.click()}
}
const yearNode=new Element(),gridNode=new Element(),noteNode=new Element(),tabsNode=new Element(),categoriesNode=new Element(),stnModeNode=new Element();
const elements={stnmode:stnModeNode,year:yearNode,grid:gridNode,note:noteNode,tabs:tabsNode,categories:categoriesNode};
const document={getElementById:id=>elements[id],createElement:()=>new Element(),
 querySelectorAll:s=>s==='#tabs button'?tabsNode.children:s==='#categories button'?categoriesNode.children:[]};
const location={hash:'#meteobridge-year',protocol:'https:'},history={replaceState(a,b,h){location.hash=h}};
let drawn=[],csv;
const chart=(title,unit,series,digits,times,data)=>{drawn.push({title,series,times,data});return new Element()};
const HWS={csvButton(parent,label,name,fn){csv=fn}};
""" + specs + script + r"""
assert.equal(categories.children.length,4);
assert.equal(year.value,'2024');
let cpu=drawn.find(c=>c.title==='Monthly CPU load');
assert.equal(cpu.data.cpu_load_avg[0],10);
assert.equal(cpu.data.uptime_last[0],30);
assert.equal(cpu.data.signal_min[0],3);
assert.equal(cpu.data.signal_max[0],25);
assert.equal(cpu.data.cpu_load_avg[1],null);
assert(csv().header.includes('cpu_load_avg'));
drawn=[];tabs.children[3].click();
cpu=drawn.find(c=>c.title==='Daily CPU load');
assert.equal(cpu.times.length,30);
assert.equal(cpu.data.cpu_load_avg[0],0);
assert.equal(cpu.data.cpu_load_avg[1],undefined);
assert.equal(cpu.data.cpu_load_avg[29],20);
tabs.children[4].click();
categories.children[0].click();
assert.equal(location.hash,'#year');
assert(drawn.some(c=>c.title==='Monthly rainfall'));
categories.children[2].click();tabs.children[0].click();
assert.equal(location.hash,'#meteobridge-24h');
assert.deepEqual(csv().rows[0].slice(0,2),['2024-01-01T00:00:00Z',10]);
"""
    subprocess.run(['node', '-e', harness], check=True)

def test_graph_chart_breaks_missing_values_and_shows_isolated_points():
    import shutil
    if not shutil.which('node'):
        pytest.skip('Node is required for the graph regression')
    template = (ROOT / 'weathercam_dashboard/templates/graphs.html').read_text(encoding='utf-8')
    script = template[template.index('function chart('):template.index("const year=document.getElementById")]
    harness = r"""
const assert=require('node:assert/strict');
function element(tag){return {tag,attrs:{},children:[],style:{},setAttribute(k,v){this.attrs[k]=v},append(...nodes){this.children.push(...nodes)},addEventListener(){}}}
const document={createElement:element,createElementNS:(ns,tag)=>element(tag)};
const HWS={digits:(u,d)=>d,label:u=>u,conv:v=>v},has=v=>v!==null&&v!==undefined&&isFinite(Number(v));
const NS='svg',MINSPAN={},NONNEG=new Set(),fmtT=()=>'',times=['2024-01-01','2024-01-02','2024-01-03','2024-01-04'];
""" + script + r"""
const result=chart('CPU','%',[['cpu','#f00']],1,times,{cpu:[10,null,20,30]},'year');
const svg=result.children.find(e=>e.tag==='svg');
assert.equal(svg.children.filter(e=>e.tag==='circle').length,1);
const path=svg.children.find(e=>e.tag==='path');
assert.equal((path.attrs.d.match(/M/g)||[]).length,2);
assert.equal((path.attrs.d.match(/L/g)||[]).length,1);
const single=chart('CPU','%',[['cpu','#f00']],1,[times[0]],{cpu:[10]},'year');
assert.equal(single.children.find(e=>e.tag==='svg').children.filter(e=>e.tag==='circle').length,1);
"""
    subprocess.run(['node', '-e', harness], check=True)

def test_unified_health_navigation_and_unknown_status():
    import shutil
    if not shutil.which('node'):
        pytest.skip('Node is required for the health dashboard regression')
    template = (ROOT / 'weathercam_dashboard/templates/dashboard.html').read_text(encoding='utf-8')
    summary = template[template.index('function renderHealthSummary()'):template.index('const localDate=')]
    navigation = template[template.index("const primaryViews="):template.index('const stripTime=')]
    harness = r"""
const assert=require('node:assert/strict');
const elements={};
function element(id){return elements[id]||(elements[id]={children:[],textContent:'',hidden:false,checked:false,listeners:{},
 append(...items){this.children.push(...items)},addEventListener(event,fn){this.listeners[event]=fn}})}
const $=element,document={createElement:()=>({}),hidden:false};
const D={metrics:{},station_status:{},system:{},events:[]},M=D.metrics,allEvents=[];
const fmt=v=>v==null?'Not available':String(v),age=fmt,duration=fmt,when=fmt;
function appendDetail(target,label,value){target.children.push([label,value])}
function details(id,rows){for(const [label,value] of rows)appendDetail($(id),label,value)}
function renderStorage(){}
""" + summary + r"""
assert.equal($('overviewStatus').textContent,'Attention required');
assert($('overviewIssues').children.some(e=>e.textContent==='Weather station status unavailable'));
assert($('overviewIssues').children.some(e=>e.textContent==='Pi power status unavailable'));
assert($('overviewIssues').children.some(e=>e.textContent==='FTP status unavailable'));
assert($('piHealthDetails').children.some(row=>row[0]==='Power'&&row[1]==='Unknown'));
assert($('piMaintenance').children.some(row=>row[0]==='Filesystem'&&row[1]==='Unknown'));
D.station_status={known:true,stale:false};D.system={under_voltage:false,throttled:false,read_only:false};
D.capture_time='2026-11-29T09:00:00Z';D.state='WARNING';M.ftp_health='HEALTHY';
renderHealthSummary();
assert.equal($('overviewStatus').textContent,'Attention required');
assert($('overviewIssues').children.some(e=>e.textContent==='Camera state: WARNING'));

function label(view){return {htmlFor:'view-'+view,attrs:{},setAttribute(k,v){this.attrs[k]=v},removeAttribute(k){delete this.attrs[k]}}}
const top=['overview','webcam','meteobridge','pi','live','events','reports','weather','insights'].map(label);
const radios=top.map(x=>{const e=$(x.htmlFor);e.value=x.htmlFor.slice(5);return e});
document.querySelectorAll=selector=>selector==='#viewNav label'?top:radios;
const listeners={},window={addEventListener(event,fn){listeners[event]=fn},setInterval(){}};
const location={hash:'#meteobridge',protocol:'https:'},history={replaceState(a,b,hash){location.hash=hash}};
const drawCharts=()=>{},drawReportChart=()=>{},C={};
""" + navigation + r"""
assert($('view-meteobridge').checked);
assert.equal(top[2].attrs['aria-current'],'page');
selectView('pi');assert.equal(location.hash,'#pi');assert($('view-pi').checked);
selectView('events');assert.equal(top[5].attrs['aria-current'],'page');assert.equal(top[3].attrs['aria-current'],undefined);
location.hash='#webcam';listeners.hashchange();assert($('view-webcam').checked);
"""
    subprocess.run(['node', '-e', harness], check=True)

def test_station_details_defaults_and_overrides(tmp_path, monkeypatch):
    dash = _dash(tmp_path)
    monkeypatch.delenv('DASHBOARD_SITE_CONTENT', raising=False)
    assert any('sensors' in section['text'] for section in dash.site_content()['station_details'])
    config = tmp_path / 'site.json'
    config.write_text(json.dumps({'station_details': [{'title': 'Custom station', 'text': 'Custom details'}]}))
    monkeypatch.setenv('DASHBOARD_SITE_CONTENT', str(config))
    assert dash.site_content()['station_details'] == [{'title': 'Custom station', 'text': 'Custom details'}]

def test_board_temperatures_reach_all_graph_periods(tmp_path):
    dash = _dash(tmp_path)
    now = datetime(2026, 11, 23, 12, 4, tzinfo=timezone.utc)
    (tmp_path / 'weather_station_series.json').write_text(json.dumps({'samples': [
        {'t': now.isoformat(), 'base_board_temperature_c': 35.5, 'rf_board_temperature_c': 40.2},
    ]}))
    scene_path = tmp_path / 'scene'
    scene_path.mkdir()
    (scene_path / 'scene_20261123.jsonl').write_text(json.dumps({
        'timestamp': now.isoformat(), 'base_board_temperature_c': 34, 'rf_board_temperature_c': 39,
    }) + '\n')
    graphs = dash.graph_data(now, dash.weather_series(now), dash.scene_records(now), {}, archive={
        '2025-11-23': {'base_board_temp_avg_c': 30, 'rf_board_temp_avg_c': 32, 'soil_wetness_avg_cbar': 80},
    })
    assert graphs['24h']['base_board_temperature_c'] == [35.5]
    for period in ('7d', 'month'):
        assert graphs[period]['base_board_temperature_c'] == [34]
        assert graphs[period]['rf_board_temperature_c'] == [39]
    assert graphs['daily'][0]['base_board_temp_avg_c'] == 30
    assert graphs['daily'][0]['rf_board_temp_avg_c'] == 32
    assert graphs['daily'][0]['soil_wetness_avg_cbar'] == 80

def test_indoor_temperature_reaches_graphs_and_daily_fallback(tmp_path):
    dash = _dash(tmp_path)
    now = datetime(2026, 11, 23, 12, 4, tzinfo=timezone.utc)
    (tmp_path / 'weather_station_series.json').write_text(json.dumps({'samples': [
        {'t': now.isoformat(), 'indoor_temperature_c': 20.5},
    ]}))
    scene_path = tmp_path / 'scene'
    scene_path.mkdir()
    (scene_path / 'scene_20261123.jsonl').write_text(json.dumps({
        'timestamp': now.isoformat(), 'indoor_temperature_c': 21,
    }) + '\n')
    graphs = dash.graph_data(now, dash.weather_series(now), dash.scene_records(now), {}, local_daily={
        '2026-11-22': {'indoor_temp_avg_c': 19},
    })
    assert graphs['24h']['indoor_temperature_c'] == [20.5]
    assert graphs['7d']['indoor_temperature_c'] == [21]
    assert graphs['month']['indoor_temperature_c'] == [21]
    assert graphs['daily'][0]['indoor_temp_avg_c'] == 19
    fallback = dash.graph_data(now, [], [], {}, local_daily={'2026-11-22': {'indoor_temp_avg_c': 19}})
    assert fallback['7d']['indoor_temperature_c'] == [19]
    assert 'indoor_temperature_c' in fallback['7d']['daily_fallback_fields']

def test_signal_graph_extrema_and_legacy_units(tmp_path):
    dash = _dash(tmp_path)
    now = datetime(2026, 11, 23, 12, 4, tzinfo=timezone.utc)
    rows = [
        {'t': now - timedelta(minutes=3), 'signal_min': 22, 'signal_max': 55},
        {'t': now - timedelta(minutes=2), 'signal_min': 11, 'signal_max': 80},
    ]
    graphs = dash.graph_data(now, rows, rows, {}, local_daily={
        '2026-11-22': {'signal_min': 3, 'signal_max': 94, 'uptime_last': 72},
    })
    for period in ('24h', '7d', 'month'):
        assert [v for v in graphs[period]['signal_min'] if v is not None] == [11]
        assert [v for v in graphs[period]['signal_max'] if v is not None] == [80]
    assert graphs['daily'][0]['signal_min'] == 3
    assert graphs['daily'][0]['signal_max'] == 94
    assert graphs['daily'][0]['uptime_last'] == 72
    (tmp_path / 'weather_station_series.json').write_text(json.dumps({'samples': [
        {'t': now.isoformat(), 'soil_moisture_percent': 85, 'uptime_seconds': 48},
    ]}))
    old = dash.weather_series(now)[0]
    assert old['soil_wetness_cbar'] == 85 and old['bridge_uptime_hours'] == 48
    assert dash.normalise_station_units({'soil_moisture_percent': 0, 'uptime_seconds': 48})['soil_wetness_cbar'] == 0

def test_publication_removes_only_retired_data_page(tmp_path):
    dash = _dash(tmp_path)
    dash.OUT = tmp_path
    class FTP:
        directory = '/'
        deleted = []
        def connect(self, *args, **kwargs): pass
        def login(self, *args): pass
        def cwd(self, directory): self.directory = directory
        def mkd(self, directory): pass
        def nlst(self): return ['data.html', 'unrelated.html'] if self.directory == '/' else []
        def delete(self, name): self.deleted.append(name)
        def quit(self): pass
    ftp = FTP()
    assert dash.publish_with(ftp, 'host', 'user', 'password', '/', set())['remote_verified']
    assert ftp.deleted == ['data.html']

def test_publication_removes_obsolete_remote_keograms_only(tmp_path):
    dash = _dash(tmp_path)
    dash.OUT = tmp_path
    archive = tmp_path / 'keograms'
    archive.mkdir()
    (archive / 'keogram_20261122.png').write_bytes(b'current')
    class FTP:
        directory = '/'
        files = {'gallery': set(), 'keograms': {'keogram_20261121.png', 'other.png'}, '/': set()}
        def connect(self, *args, **kwargs): pass
        def login(self, *args): pass
        def cwd(self, directory): self.directory = directory
        def mkd(self, directory): pass
        def nlst(self): return list(self.files[self.directory])
        def voidcmd(self, command): pass
        def size(self, name): return None
        def storbinary(self, command, handle): self.files[self.directory].add(command[5:])
        def delete(self, name):
            if name not in self.files[self.directory]: raise ftplib.error_perm('550 missing')
            self.files[self.directory].remove(name)
        def rename(self, old, new):
            self.files[self.directory].remove(old)
            self.files[self.directory].add(new)
        def quit(self): pass
    import ftplib
    ftp = FTP()
    dash.publish_with(ftp, 'host', 'user', 'password', '/', set())
    assert ftp.files['keograms'] == {'keogram_20261122.png', 'other.png'}

def test_calendar_month_filters_include_31st_and_exclude_previous_month(tmp_path):
    dash = _dash(tmp_path)
    now = datetime(2026, 7, 31, 12, tzinfo=timezone.utc)
    start = dash.month_start(now)
    assert start == datetime(2026, 6, 30, 23, tzinfo=timezone.utc)
    scene = [{'t': start + timedelta(minutes=i), 'temperature_c': 7.0,
              'wind_direction_deg': 90, 'wind_speed_mph': 8.0} for i in range(6)]
    scene.insert(0, {'t': start - timedelta(seconds=1), 'temperature_c': 99.0,
                     'wind_direction_deg': 180, 'wind_speed_mph': 25.0})
    graph = dash.graph_data(now, [], scene, {})['month']
    assert graph['temperature_c'] == [7.0]
    rose = dash.wind_rose_periods(now, [], scene)['month']
    assert rose['samples'] == 6
    assert rose['percent'][4][1] == 100
    feb = datetime(2026, 2, 1, tzinfo=timezone.utc)
    assert dash.graph_data(feb, [], scene, {})['month']['t'] == []
    october = datetime(2026, 10, 31, 23, 30, tzinfo=timezone.utc)
    start = dash.month_start(october)
    assert october - start > timedelta(days=31)
    first = [{'t': start, 'temperature_c': 6.0}]
    assert dash.graph_data(october, [], first, {})['month']['temperature_c'] == [6.0]

def test_site_pages_assets_records_and_almanac(tmp_path, monkeypatch):
    dash = _dash(tmp_path)
    monkeypatch.setattr(dash, 'OUT', tmp_path / 'out')
    dash.generate(False)
    out = tmp_path / 'out'
    for name in ('index.html', 'indexnew.html', 'webcam.html', 'radar.html', 'satellite.html', 'records.html', 'reports.html', 'almanac.html', 'health.html', 'webcamhealth.html', 'rainfall.html', 'donate.html', 'compare.html', 'wind.html', 'news.html', 'mbhealth.html', 'pihealth.html'):
        page = (out / name).read_text()
        assert '__DATA__' not in page and '__NAV__' not in page and 'site.js' in page and ('reports.html' in page or name == 'index.html')
    chooser = (out / 'index.html').read_text()
    assert 'indexold.php' in chooser and 'indexnew.html' in chooser and 'mailto:info@harpendenweatherstation.co.uk' in chooser
    assert '&copy; 2026 Mark Sanders' in chooser
    assert 'site.js' in (out / 'dashboard.html').read_text()
    assert (out / 'site.css').is_file() and (out / 'favicon.png').is_file() and (out / 'logo.png').is_file()
    assert not (out / 'redirects.htaccess').exists()
    monkeypatch.setenv('DASHBOARD_WRITE_REDIRECTS', '1')
    dash.generate(False)
    assert 'RewriteRule ^about\\.php$ about.html [R=301,L]' in (out / 'redirects.htaccess').read_text()
    now = datetime(2026, 11, 22, 12, 0, tzinfo=timezone.utc)
    daily = [{'date': '2026-11-20', 'temp_max_c': 9.0, 'temp_min_c': 2.0, 'rain_mm': 0.0}, {'date': '2026-11-21', 'temp_max_c': 11.5, 'temp_min_c': -1.0, 'rain_mm': 7.4, 'wind_gust_mph': 31},
             {'date': '2025-07-01', 'temp_max_c': 33.0, 'temp_min_c': 15.0, 'rain_mm': 0.1}]
    rec = dash.records_data(daily, now)
    assert rec['month']['hottest_c'] == {'value': 11.5, 'date': '2026-11-21'} and rec['month']['rain_total_mm'] == 7.4 and rec['month']['rain_days'] == 1
    assert rec['all']['hottest_c']['value'] == 33.0 and rec['year']['days'] == 2 and rec['all']['coldest_c']['value'] == -1.0
    faulty = daily + [{'date': '2022-07-02', 'temp_max_c': 54.5, 'temp_min_c': 0.0}]
    assert dash.records_data(faulty, now)['all']['hottest_c']['value'] == 33.0
    alm = dash.almanac_data(now, 3)
    assert len(alm) == 3 and alm[0]['sunrise'] < alm[0]['sunset'] and alm[0]['dark_start'] and alm[0]['moon']

def test_backfill_from_meteobridge_and_archive_merge(tmp_path):
    import weather_station as ws
    assert ws.parse_backfill_day('temp_max_c=11.2;temp_min_c=--;rain_mm=3.5;wind_gust_mph=999;humidity_avg=80') == {'temp_max_c': 11.2, 'rain_mm': 3.5, 'humidity_avg': 80.0}
    assert 'th0temp-max@D7' in dict(ws.backfill_expressions(7))['temp_max_c'] and dict(ws.backfill_expressions(7))['wind_gust_mph'] == 'wind0wind-max@D7=mph'
    today = datetime(2026, 11, 22).date()
    replies = {}

    def fetch(url):
        from urllib.parse import unquote
        offset = int(unquote(url).split('th0temp-max@D')[1].split(']')[0])
        return f'temp_max_c={10 + offset};temp_min_c=1;rain_mm=0.5;rain_max_mm_h=2.4' if offset <= 3 else 'temp_max_c=--;temp_min_c=--'
    path = tmp_path / 'archive.json'
    result = ws.backfill_archive('192.168.0.65', str(path), days=100, today=today, fetch=fetch, sleep=lambda s: None, max_empty=5)
    assert result == {'added': 3, 'total': 3, 'first': '2026-11-19'}
    assert ws.backfill_archive('192.168.0.65', str(path), days=100, today=today, fetch=fetch, sleep=lambda s: None, max_empty=5)['added'] == 0
    dash = _dash(tmp_path)
    (tmp_path / 'weather_station_archive.json').write_text(path.read_text())
    archive = dash.weather_archive()
    now = datetime(2026, 11, 22, 12, 0, tzinfo=timezone.utc)
    graphs = dash.graph_data(now, [], [], {'2026-11-21': {'temp_max_c': 5.0}}, None, archive)
    by_day = {d['date']: d for d in graphs['daily']}
    assert by_day['2026-11-21']['temp_max_c'] == 5.0 and by_day['2026-11-20']['temp_max_c'] == 12.0 and by_day['2026-11-20']['rain_mm'] is None  # archive rain is never used

def test_meteobridge_sunshine_minutes_become_hours():
    import datetime as dt
    import weather_station as ws
    v = ws.parse_meteobridge('temperature_c=5;sunshine_hours_today=354', dt.datetime.now(dt.timezone.utc))
    assert abs(v['sunshine_hours_today'] - 5.9) < 0.01

def test_meteobridge_health_flags_blank_live_fields():
    import datetime as dt
    from weathercam_dashboard import dashboard as d
    now = dt.datetime.now(dt.timezone.utc)
    w = {'source': 'meteobridge', 'updated': now.isoformat(), 'temperature_c': 5}
    h = d.meteobridge_health(now, w, {}, [], {})
    live = [c for c in h['checks'] if c['name'] == 'Live fields'][0]
    assert live['status'] == 'warn' and 'rain today' in live['detail']

def test_clientraw_support_is_gone():
    assert 'clientraw' not in (ROOT / 'weather_station.py').read_text(encoding='utf-8').lower()
    assert 'clientraw' not in (ROOT / 'weathercam_dashboard/templates/dashboard.html').read_text(encoding='utf-8').lower()

def test_dashboard_uses_full_weather_reading(tmp_path, monkeypatch):
    dashboard = load_source_module('dashboard_full_weather_source', ROOT / 'weathercam_dashboard/dashboard.py')
    dashboard.LD = tmp_path
    now = datetime(2026, 11, 23, 7, 0, tzinfo=timezone.utc)
    trimmed = {'temperature_c': 1.0, 'age_seconds': 5}
    assert dashboard.weather_full(now, trimmed) == trimmed
    fresh = {'updated': (now - timedelta(seconds=30)).isoformat(), 'source': 'meteobridge', 'rain_today_mm': 2.0, 'bridge_data_age_s': 3}
    (tmp_path / 'weather_station.json').write_text(json.dumps(fresh))
    full = dashboard.weather_full(now, trimmed)
    assert full['rain_today_mm'] == 2.0 and full['source'] == 'meteobridge' and full['age_seconds'] == 30
    fresh['updated'] = (now - timedelta(hours=2)).isoformat()
    (tmp_path / 'weather_station.json').write_text(json.dumps(fresh))
    stale = dashboard.weather_full(now, trimmed)
    assert stale['updated'] == fresh['updated'] and stale['age_seconds'] == 7200
    newer = {'updated': (now - timedelta(hours=1)).isoformat(), 'temperature_c': 3}
    assert dashboard.weather_full(now, newer) == newer
    custom = tmp_path / 'custom.json'
    custom.write_text(json.dumps({'updated': now.isoformat(), 'temperature_c': 12}))
    monkeypatch.setenv('HWS_WEATHER_DATA_PATH', str(custom))
    assert dashboard.weather_full(now)['temperature_c'] == 12
    assert dashboard.station_status(now)['known'] is True

def test_record_daily_tracks_rain_rate_pressure_and_gust(tmp_path):
    import weather_station as ws
    path = str(tmp_path / 'd.json')
    for rate, pressure, gust in ((0.0, 1000.0, 5.0), (4.2, 1004.0, 12.0), (1.0, 998.0, 12.0)):
        ws.record_daily({'updated': '2026-11-23T07:00:00+00:00', 'temperature_c': 1.0, 'pressure_hpa': pressure,
                         'rain_rate_mm_h': rate, 'wind_gust_max_today_mph': gust}, path)
    day = json.loads(open(path).read())['days']['2026-11-23']
    assert day['rain_max_mm_h'] == 4.2 and day['pressure_max_hpa'] == 1004.0 and day['pressure_min_hpa'] == 998.0 and day['wind_gust_mph'] == 12.0

def test_wind_sensor_health_check(tmp_path):
    dash = _dash(tmp_path)
    now = datetime(2026, 11, 23, 7, 0, tzinfo=timezone.utc)
    live = {'updated': now.isoformat(), 'source': 'meteobridge', 'bridge_data_age_s': 3, 'temperature_c': 1.0}
    assert {c['name']: c['status'] for c in dash.meteobridge_health(now, live, {}, [], {})['checks']}['Wind sensor'] == 'warn'
    live.update(wind_speed_mph=2.0)
    assert {c['name']: c['status'] for c in dash.meteobridge_health(now, live, {}, [], {})['checks']}['Wind sensor'] == 'ok'

def test_backfill_parses_extra_daily_fields():
    import weather_station as ws
    out = ws.parse_backfill_day('wind_avg_mph=4.2;dew_min_c=-2.5;solar_max_wm2=310;uv_max=1.2;sunshine_min=354;humidity_max=99;heat_index_max_c=[bad]')
    assert out == {'wind_avg_mph': 4.2, 'dew_min_c': -2.5, 'solar_max_wm2': 310.0, 'uv_max': 1.2, 'sunshine_hours': 5.9, 'humidity_max': 99.0}
    assert ws.parse_backfill_day('sunshine_min=50000') == {}


def test_pi_snapshots_fill_half_hour_history_blocks(tmp_path, monkeypatch):
    dash = _load_dashboard(tmp_path, monkeypatch)
    core = ast.parse((ROOT / 'core.py').read_text(encoding='utf-8'))
    interval = next(node for node in core.body if isinstance(node, ast.Assign) and
                    any(isinstance(target, ast.Name) and target.id == 'HEALTH_SNAPSHOT_INTERVAL_MINUTES' for target in node.targets))
    monitoring = ast.parse((ROOT / 'monitoring.py').read_text(encoding='utf-8'))
    snapshot = next(node for node in monitoring.body if isinstance(node, ast.FunctionDef) and node.name == 'log_system_health_snapshot')
    start = datetime(2026, 11, 25, tzinfo=timezone.utc)
    clock = [start]
    records = []
    def collect(now):
        return {'timestamp': now, 'overall_health': 'HEALTHY',
                'system': {'cpu_temperature_c': 20, 'load_1m': 0, 'load_5m': 0, 'load_15m': 0},
                'memory': {'used_percent': 20, 'process_rss_bytes': 0, 'process_rss_delta_bytes': 0},
                'storage': {'used_percent': 20, 'free_space_gb': 50},
                'service': {'camera_mode': 'DAY', 'capture_processing_average_ms': 0, 'capture_processing_max_ms': 0}}
    def persist(row):
        records.append({'_ts': row['timestamp']})
        return 'health.jsonl'
    ns = {'timedelta': timedelta, 'local_now': lambda: clock[0], 'logger': logging.getLogger(__name__),
          'collect_system_health_snapshot': collect, 'persist_system_health_snapshot': persist,
          'last_health_snapshot_time': None, 'health_snapshot_count': 0, 'health_snapshot_failure_count': 0}
    exec(compile(ast.Module(body=[interval, snapshot], type_ignores=[]), '<health-test>', 'exec'), ns)
    ns['log_system_health_snapshot']()
    clock[0] = start + timedelta(minutes=14, seconds=59)
    assert ns['log_system_health_snapshot']() is None
    for i in range(1, 96):
        clock[0] = start + timedelta(minutes=15 * i)
        assert ns['log_system_health_snapshot']() is not None
    assert len(records) == 96
    assert all(dash.activity_history([], records, [], start + timedelta(days=1))['Pi'])
    clock[0] += timedelta(seconds=1)
    assert ns['log_system_health_snapshot'](force=True) is not None


def test_health_activity_history_and_sensor_checks(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    dash = _load_dashboard(tmp_path, monkeypatch)
    now = datetime(2026, 11, 25, 12, 0, tzinfo=timezone.utc)
    history = dash.activity_history([{'_ts': now - timedelta(minutes=5)}], [], [{'t': (now - timedelta(hours=2)).isoformat()}], now)
    assert history['Camera'][-1] == 1 and sum(history['Camera']) == 1
    assert sum(history['Pi']) == 0 and sum(history['Weather']) == 1
    stuck = [{'t': (now - timedelta(minutes=15 * i)).isoformat(), 'temperature_c': 9.0, 'pressure_hpa': 1000 + i, 'humidity_percent': 120} for i in reversed(range(16))]
    messages = ' '.join(dash.sensor_checks(stuck))
    assert 'Temperature has not changed' in messages and 'Humidity reading' in messages and 'Pressure' not in messages

def test_telemetry_reads_compressed_previous_month(tmp_path):
    import gzip
    dashboard = load_source_module('dashboard_gz_source', ROOT / 'weathercam_dashboard/dashboard.py')
    dashboard.TD = tmp_path
    stamp = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    with gzip.open(tmp_path / 'camera_telemetry_v4_202611.csv.gz', 'wt', encoding='utf-8') as handle:
        handle.write('capture_time,brightness_raw\n%s,10\n' % stamp)
    (tmp_path / 'camera_telemetry_v4_202612.csv').write_text('capture_time,brightness_raw\n%s,11\n' % datetime.now(timezone.utc).isoformat())
    assert [row['brightness_raw'] for row in dashboard.telemetry()] == ['10', '11']


def test_station_compare_feed_buckets_rain_and_missing_stations():
    import sqlite3
    pub = load_source_module('pub_compare', ROOT / 'meteobridge/tools/sqlite_weather_json_publisher_v1_2.py')
    c = sqlite3.connect(':memory:')
    c.execute('create table sensor(id integer, station_id int, code text)')
    c.execute('create table sensor_observation(sensor_id int, timestamp_utc int, value real)')
    c.executemany('insert into sensor values(?,?,?)', [(1, 0, 'th0temp'), (2, 1, 'th1!0temp'), (3, 0, 'rain0rate'), (4, 1, 'rain1!1rate')])
    now = 1_800_000_000
    for i in range(0, 600, 60):
        c.executemany('insert into sensor_observation values(?,?,?)', [(1, now - i, 10.0), (2, now - i, 12.0), (3, now - i, 12.0), (4, now - i, 6.0)])
    catalogue = {(st, code): sid for sid, st, code in c.execute('select id,station_id,code from sensor')}
    feed = pub.compare_data(c, catalogue, now)
    day = feed['periods']['24h']
    assert feed['source'] == 'sqlite-v3' and len(feed['periods']['7d']['t']) < len(day['t'])
    assert {v for v in day['temperature_c_1'] if v is not None} == {12.0}
    assert set(day['temperature_c_2']) == {None}
    # 12 mm/h for ten minutes is 2 mm, but buckets assume full coverage: 12 mm/h x 5 min = 1 mm per bucket
    assert {v for v in day['rain_mm_0'] if v is not None} == {1.0}
    assert {v for v in day['rain_mm_1'] if v is not None} == {0.5}
    page = (ROOT / 'weathercam_dashboard/templates/graphs.html').read_text(encoding='utf-8')
    assert 'Difference vs Davis' in page and 'Rain accumulated' in page and "stnMode==='diff'" in page


def test_long_daily_history_feeds_today_in_harpenden(tmp_path):
    import sqlite3
    pub = load_source_module('pub_history', ROOT / 'meteobridge/tools/sqlite_weather_json_publisher_v1_2.py')
    c = sqlite3.connect(':memory:')
    c.execute('create table daily_summary(day text, temperature_min real, temperature_max real, temperature_mean real, humidity_mean real, dew_point_mean real, pressure_min real, pressure_max real, pressure_mean real, rain_mm real, wind_gust_max_mph real, solar_max_wm2 real, uv_max real, ground_temperature_mean real)')
    c.executemany('insert into daily_summary values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)', [
        ('2023-12-04', 1.0, 9.0, 5.0, 80, 2, 990, 1010, 1000, 6.5, 30, 100, 1, 9.5),
        ('2024-12-04', -2.0, 12.5, 5.0, 80, 2, 990, 1010, 1000, 0.0, 30, 100, 1, 9.5),
        ('2026-12-04', 0.0, 5.0, 2.0, 80, 2, 990, 1010, 1000, 1.0, 30, 100, 1, 9.5)])
    now = int(datetime(2026, 12, 4, 12, tzinfo=timezone.utc).timestamp())
    feed = pub.daily_history_data(c, now)
    assert sorted(feed['days']) == ['2023-12-04', '2024-12-04'] and feed['days']['2023-12-04']['rain_mm'] == 6.5
    dash = _dash(tmp_path)
    (tmp_path / 'weather_daily_history.json').write_text(json.dumps(feed))
    history = dash.weather_daily_history()
    graphs = dash.graph_data(datetime(2026, 12, 4, 12, tzinfo=timezone.utc), [], [], {}, None, {}, {}, history)
    today = dash.today_in_harpenden(datetime(2026, 12, 4, 12, tzinfo=timezone.utc), graphs['daily'])
    assert today['years'] == 2 and today['hottest'] == {'value': 12.5, 'year': '2024'}
    assert today['coldest']['year'] == '2024' and today['wettest'] == {'value': 6.5, 'year': '2023'}


def test_data_quality_feed_summarises_every_month(tmp_path):
    import sqlite3
    pub = load_source_module('pub_quality', ROOT / 'meteobridge/tools/sqlite_weather_json_publisher_v1_2.py')
    c = sqlite3.connect(':memory:')
    c.execute('create table daily_summary(day text, completeness_pct real, observation_count int, expected_observation_count int, rain_mm real)')
    c.executemany('insert into daily_summary values(?,?,?,?,?)', [
        ('2023-01-01', 100.0, 1440, 1440, 1.0), ('2023-01-02', 40.0, 576, 1440, None),
        ('2026-12-03', 90.0, 1296, 1440, 0.0), ('2026-12-04', 100.0, 1440, 1440, 0.0)])
    now = int(datetime(2026, 12, 4, 12, tzinfo=timezone.utc).timestamp())
    feed = pub.data_quality_data(c, now)
    jan, dec = feed['months']
    assert jan['month'] == '2023-01' and jan['completeness_pct'] == 70.0
    assert jan['below_50'] == 1 and jan['rain_missing_days'] == 1
    assert dec['days'] == 1  # today is not complete
    (tmp_path / 'weather_data_quality.json').write_text(json.dumps(feed))
    assert [m['month'] for m in _dash(tmp_path).weather_data_quality()['months']] == ['2023-01', '2026-12']


def test_seeded_db_flows_from_finaliser_through_publisher_to_dashboard(tmp_path):
    """End to end: minute rows -> daily summary -> quality feed -> what the dashboard serves."""
    import datetime as dtm
    import sqlite3
    from meteobridge.tools import finalise_daily_summary as fin
    pub = load_source_module('pub_e2e', ROOT / 'meteobridge/tools/sqlite_weather_json_publisher_v1_2.py')
    day = dtm.date(2026, 11, 20)
    start = fin.utc_epoch(day)
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.executescript(
        'CREATE TABLE sensor(id INTEGER PRIMARY KEY, station_id INT, code TEXT);'
        'CREATE TABLE sensor_observation(timestamp_utc INT, sensor_id INT, value REAL, quality_flags INT DEFAULT 0, PRIMARY KEY(timestamp_utc, sensor_id));'
        'CREATE TABLE weather_daily(day_utc TEXT, rain_today_mm REAL, updated_at_utc TEXT);'
        'CREATE TABLE daily_summary(day TEXT PRIMARY KEY, temperature_min REAL, temperature_max REAL, temperature_mean REAL, humidity_mean REAL,'
        ' dew_point_mean REAL, pressure_min REAL, pressure_max REAL, pressure_mean REAL, rain_mm REAL, wind_gust_max_mph REAL, solar_max_wm2 REAL,'
        ' uv_max REAL, ground_temperature_min REAL, ground_temperature_max REAL, ground_temperature_mean REAL, observation_count INT,'
        ' expected_observation_count INT, completeness_pct REAL, quality_flags INT);')
    catalogue = {}
    for i, (name, (station, code)) in enumerate(fin.SENSORS.items(), start=1):
        db.execute('INSERT INTO sensor VALUES(?,?,?)', (i, station, code))
        catalogue[name] = i
    db.executemany('INSERT INTO sensor_observation(timestamp_utc, sensor_id, value) VALUES(?,?,12.0)',
                   [(start + m * 60, catalogue['temperature']) for m in range(1296)])  # 90% of the day
    fin.upsert_daily_summary(db, fin.build_daily_summary(db, catalogue, day, 95.0))
    feed = pub.data_quality_data(db, int(dtm.datetime(2026, 11, 22, tzinfo=dtm.timezone.utc).timestamp()))
    (tmp_path / 'weather_data_quality.json').write_text(json.dumps(feed))
    month = _dash(tmp_path).weather_data_quality()['months'][0]
    assert month['month'] == '2026-11' and month['completeness_pct'] == 90.0 and month['below_90'] == 0


def test_indoor_humidity_feed_uses_master_alias_and_rejects_unusable_readings():
    import sqlite3
    pub = load_source_module('pub_humidity', ROOT / 'meteobridge/tools/sqlite_weather_json_publisher_v1_2.py')
    now = 2_000_001_600
    catalogue = {(0, 'th0hum'): 1, (0, 'thb0hum'): 2, (2, 'thb2!0hum'): 3}
    with sqlite3.connect(':memory:') as db:
        db.execute('CREATE TABLE sensor_observation(timestamp_utc INT, sensor_id INT, value REAL, quality_flags INT DEFAULT 0)')
        db.executemany('INSERT INTO sensor_observation(timestamp_utc,sensor_id,value) VALUES(?,?,?)',
                       [(now, 1, 84), (now, 3, 79), (now - 301, 2, 55)])
        feed = lambda: pub.indoor_humidity_feed(db, catalogue, now, 300)
        assert feed()['indoor_humidity_percent'] is None
        db.execute('INSERT INTO sensor_observation(timestamp_utc,sensor_id,value) VALUES(?,?,?)', (now - 60, 2, 56))
        assert feed() == {'indoor_humidity_percent': 56, 'updated': pub.iso(now - 60),
                          'valid_until': pub.iso(now + 240), 'source': 'sqlite-v3'}
        db.execute('INSERT INTO sensor_observation(timestamp_utc,sensor_id,value) VALUES(?,?,?)', (now, 2, 101))
        assert feed()['indoor_humidity_percent'] is None and feed()['valid_until'] is None
        catalogue.pop((0, 'thb0hum'))
        assert feed()['indoor_humidity_percent'] is None


def test_link_quality_pairs_signal_with_sensor_coverage():
    import sqlite3
    pub = load_source_module('pub_link', ROOT / 'meteobridge/tools/sqlite_weather_json_publisher_v1_2.py')
    c = sqlite3.connect(':memory:')
    c.executescript('create table meteobridge_health(timestamp_utc int, signal_min_db real, signal_max_db real);'
                    'create table sensor(id integer, station_id integer, code text);'
                    'create table sensor_observation(timestamp_utc int, sensor_id int);'
                    "insert into sensor values(1,0,'th10temp');")
    day = int(datetime(2026, 12, 3, tzinfo=timezone.utc).timestamp())
    c.executemany('insert into meteobridge_health values(?,?,?)', [(day + 60, -90.0, -70.0), (day + 120, -80.0, -70.0)])
    c.executemany('insert into sensor_observation values(?,1)', [(day + 60 * i,) for i in range(720)])
    link = pub.link_quality_data(c, day + 86400 + 3600)
    assert link['days'] == [{'day': '2026-12-03', 'signal_avg_db': -77.5, 'signal_worst_db': -90.0, 'sensor_coverage_pct': 50.0}]
    assert pub.link_quality_data(sqlite3.connect(':memory:'), day) is None


def test_station_quality_scores_each_sensor_from_its_own_start(tmp_path):
    import sqlite3
    pub = load_source_module('pub_station_quality', ROOT / 'meteobridge/tools/sqlite_weather_json_publisher_v1_2.py')
    c = sqlite3.connect(':memory:')
    c.execute('create table sensor(id integer, station_id integer, code text, measurement text, is_active integer)')
    c.execute('create table sensor_observation(timestamp_utc integer, sensor_id integer)')
    c.executemany('insert into sensor values(?,?,?,?,?)', [
        (1, 0, 'th0temp', 'temperature', 1), (2, 0, 'th11temp', 'temperature', 0),
        (3, 0, 'rain0total', 'rain', 1), (4, 2, 'th2!0temp', 'temperature', 1), (5, 2, 'lgt2!0total', 'lightning', 1)])
    day = 86400
    jan = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp())
    feb = int(datetime(2026, 2, 1, tzinfo=timezone.utc).timestamp())
    c.executemany('insert into sensor_observation values(?,?)',
                  [(jan + i * 60, 1) for i in range(31 * 24 * 60)] +  # complete January
                  [(feb + i * 120, 1) for i in range(27 * 24 * 30)] +  # half of February
                  [(feb + 5, 1)] + [(jan - day, 1)] +  # a stray row before the record starts
                  [(feb + i * 60, 4) for i in range(600)] +  # new station begins in February
                  [(feb + 60, 5)])
    now = feb + 27 * day
    stations = pub.station_quality_data(c, now, None, full=True)
    davis, tempest = stations
    assert davis['name'] == 'Davis VP2 Plus' and tempest['name'] == 'Tempest'
    assert [r['kind'] for r in davis['sensors']] == ['continuous', 'inactive', 'counter']
    assert [m['month'] for m in davis['months']] == ['2026-01', '2026-02']
    assert davis['months'][0]['completeness_pct'] == 100.0
    assert 49 < davis['months'][1]['completeness_pct'] < 51
    assert [m['month'] for m in tempest['months']] == ['2026-02']
    assert tempest['months'][0]['events'] == {'lgt2!0total': 1} and 'lgt2!0total' not in tempest['months'][0]['sensors']


def _archive_fixture(tmp_path):
    import sqlite3
    live = tmp_path / 'live.db'
    c = sqlite3.connect(live)
    c.executescript(
        'create table weather_station(id integer primary key, code text, name text);'
        'create table sensor(id integer primary key, station_id integer, code text, measurement text, unit text,'
        ' role text default "primary", is_derived integer default 0, is_active integer default 1,'
        ' confidence text default "confirmed", notes text);'
        'create table sensor_observation(timestamp_utc integer, sensor_id integer, value real, min_value real, max_value real,'
        ' min_timestamp_utc integer, max_timestamp_utc integer, source_resolution_minutes integer default 1,'
        ' import_batch_id integer, quality_flags integer default 0, primary key(timestamp_utc, sensor_id));'
        'pragma user_version=3;')
    c.execute("insert into weather_station values(0,'davis','Davis')")
    codes = ['th0temp', 'th0hum', 'thb0seapress', 'wind0avgwind', 'wind0wind', 'wind0dir', 'sol0rad', 'uv0index',
             'thb0temp', 'rain0total', 'rain0rate']
    c.executemany('insert into sensor(id,station_id,code,measurement) values(?,0,?,?)',
                  [(i + 1, code, code) for i, code in enumerate(codes)])
    c.commit()
    c.close()
    header = ('observed_at_local,observed_at_utc,source_system,source_resolution_minutes,temperature_c,humidity_pct,'
              'dew_point_c,pressure_hpa,wind_speed_mph,wind_gust_mph,wind_direction_deg,rain_last_minute_mm,'
              'daily_rain_counter_mm,monthly_rain_counter_mm,yearly_rain_counter_mm,heat_index_c,solar_radiation_wm2,'
              'uv_index,daily_et_mm,vantage_extra_1_raw,vantage_extra_2_raw,indoor_temperature_c,indoor_humidity_pct,'
              'extra_measurements_json,source_files,quality_flags')
    rows = [header]
    start = int(datetime(2022, 12, 1, tzinfo=timezone.utc).timestamp())
    for i in range(0, 2 * 24 * 60):
        stamp = datetime.fromtimestamp(start + i * 60, timezone.utc).strftime('%Y-%m-%dT%H:%M')
        humidity = '' if i == 0 else '90'
        rows.append(f'{stamp},{stamp}+00:00,WD,1,5.5,{humidity},3.0,1001.5,4.0,9.0,200,0.2,1.5,1.5,1.5,5,0,0,0,0,0,18,50,,x,')
    # A bad temperature and a row on the cutoff date must not be imported.
    rows.append('2022-12-03T00:00,2022-12-03T00:00+00:00,WD,1,999,90,3.0,1001.5,4.0,9.0,200,0,0,0,0,5,0,0,0,0,0,18,50,,x,')
    rows.append('2023-01-01T00:00,2023-01-01T00:00+00:00,WD,1,5.5,90,3.0,1001.5,4.0,9.0,200,0,0,0,0,5,0,0,0,0,0,18,50,,x,')
    source = tmp_path / 'wd.csv'
    source.write_text('\n'.join(rows) + '\n')
    return live, source, tmp_path / 'archive.db', start


def test_archive_builder_maps_columns_and_resumes(tmp_path):
    import sqlite3
    tool = load_source_module('build_archive', ROOT / 'tools/build_archive_db.py')
    live, source, archive, start = _archive_fixture(tmp_path)
    first = tool.build(source, live, archive, limit=1000)
    result = tool.build(source, live, archive)
    assert first['rows_read'] == 1000 and first['rows_read'] + result['rows_read'] == 2 * 24 * 60 + 1  # includes the out-of-range row
    c = sqlite3.connect(archive)
    ids = dict(c.execute('select code,id from sensor'))
    assert c.execute('select count(*) from sensor_observation where sensor_id=?', (ids['th0temp'],)).fetchone()[0] == 2 * 24 * 60
    # The empty humidity cell is skipped; wind speed/gust/pressure land on the live sensor ids.
    assert c.execute('select count(*) from sensor_observation where sensor_id=?', (ids['th0hum'],)).fetchone()[0] == 2 * 24 * 60  # one empty cell, plus the bad-temperature row's valid humidity
    assert c.execute('select value from sensor_observation where timestamp_utc=? and sensor_id=?', (start + 60, ids['wind0wind'])).fetchone()[0] == 9.0
    assert c.execute('select value from sensor_observation where timestamp_utc=? and sensor_id=?', (start + 60, ids['wind0avgwind'])).fetchone()[0] == 4.0
    assert c.execute('select value from sensor_observation where timestamp_utc=? and sensor_id=?', (start + 60, ids['thb0seapress'])).fetchone()[0] == 1001.5
    assert c.execute('select value from sensor_observation where timestamp_utc=? and sensor_id=?', (start + 60, ids['rain0rate'])).fetchone()[0] == 12.0
    assert c.execute("select status from import_batch").fetchall() == [('COMPLETE',)]
    assert c.execute('select max(timestamp_utc) from sensor_observation').fetchone()[0] < int(datetime(2023, 1, 1, tzinfo=timezone.utc).timestamp())


def test_quality_feed_includes_attached_archive_months(tmp_path):
    tool = load_source_module('build_archive2', ROOT / 'tools/build_archive_db.py')
    pub = load_source_module('pub_archive', ROOT / 'meteobridge/tools/sqlite_weather_json_publisher_v1_2.py')
    live, source, archive, start = _archive_fixture(tmp_path)
    tool.build(source, live, archive)
    now = int(datetime(2023, 1, 5, tzinfo=timezone.utc).timestamp())
    c = pub.connect_ro(live, archive)
    try:
        assert c.has_archive
        davis = pub.station_quality_data(c, now, None, full=True)[0]
    finally:
        c.close()
    assert davis['months'][0]['month'] == '2022-12'
    plain = pub.connect_ro(live)
    try:
        assert not plain.has_archive
        assert pub.station_quality_data(plain, now, None, full=True) == []
    finally:
        plain.close()


def test_minute_records_combine_live_and_archive(tmp_path):
    import sqlite3
    tool = load_source_module('build_archive3', ROOT / 'tools/build_archive_db.py')
    pub = load_source_module('pub_records', ROOT / 'meteobridge/tools/sqlite_weather_json_publisher_v1_2.py')
    live, source, archive, start = _archive_fixture(tmp_path)
    tool.build(source, live, archive)
    w = sqlite3.connect(live)
    temp = w.execute("select id from sensor where code='th0temp'").fetchone()[0]
    stamp = int(datetime(2023, 6, 1, 12, tzinfo=timezone.utc).timestamp())
    w.executemany('insert into sensor_observation(timestamp_utc,sensor_id,value) values(?,?,?)',
                  [(stamp - 60, temp, 30.5), (stamp, temp, 31.0), (stamp + 60, temp, 30.8),
                   (stamp + 7200, temp, 44.0), (stamp + 7260, temp, 20.0)])  # a lone spike is not a record
    w.commit()
    w.close()
    now = int(datetime(2023, 6, 2, tzinfo=timezone.utc).timestamp())
    c = pub.connect_ro(live, archive)
    try:
        data = pub.minute_records_data(c, now)
        again = pub.minute_records_data(c, now, data)
    finally:
        c.close()
    assert data['archive'] and data['records']['hottest']['value'] == 31.0 and data['records']['hottest']['when'].startswith('2023-06-01T12')
    assert data['records']['coldest']['value'] == 5.5  # the archive's value; the live DB has only the new reading
    assert data['records']['gust']['value'] == 9.0
    assert data['since'].startswith('2022-12-01') and again['archive_part'] == data['archive_part']
    plain = pub.connect_ro(live)
    try:
        assert not pub.minute_records_data(plain, now)['archive']
    finally:
        plain.close()


def test_rain_window_records():
    pub = load_source_module('pub_rain', ROOT / 'meteobridge/tools/sqlite_weather_json_publisher_v1_2.py')
    base = 1_700_000_000
    # Cumulative counter: 3 mm in the best ten minutes, an upward glitch that falls back is ignored.
    rows = [(base + 60 * i, v) for i, v in enumerate([0, 0, 0.2, 0.2, 1.0, 2.0, 3.0, 3.2, 3.2, 3.2, 3.2, 3.2, 3.4, 3.4])]
    rows = [(base - 3600, 0.0)] + rows
    rows += [(base + 60 * 20, 40.0), (base + 60 * 21, 3.4)]
    best = pub._counter_windows(rows)
    assert best['rain_10min'][0] == 3.2 and best['rain_1h'][0] == 3.4
    # Per-minute amounts: a single 25 mm minute is a sensor fault.
    best = pub._increment_windows([(base, 0.2), (base + 60, 0.4), (base + 120, 25.6), (base + 3000, 0.2)])
    assert best['rain_10min'][0] == 0.6 and best['rain_1h'][0] == 0.8


def test_graph_history_rain_and_gaps():
    import sqlite3
    pub = load_source_module('pub_graph', ROOT / 'meteobridge/tools/sqlite_weather_json_publisher_v1_2.py')
    c = sqlite3.connect(':memory:')
    c.executescript('CREATE TABLE sensor_observation(sensor_id,timestamp_utc,value);CREATE TABLE weather_daily(day_utc,rain_today_mm);')
    midnight = 1_700_000_000 // 86400 * 86400
    now = midnight + 86400 + 7200
    # Yesterday: 0.6 mm of minute tips but an authoritative total of 0.8 mm; today: 0.2 mm.
    c.executemany('INSERT INTO sensor_observation VALUES(12,?,?)', [(midnight + 3600, 0.2), (midnight + 7200, 0.2), (midnight + 10800, 0.2), (midnight + 86400 + 3600, 0.2)])
    c.executemany('INSERT INTO sensor_observation VALUES(1,?,?)', [(midnight + 60 * i, 5.0 + i) for i in range(0, 2000, 30)])
    c.execute('INSERT INTO weather_daily VALUES(?,?)', (pub.iso(midnight)[:10], 0.8))
    out = pub.graph_history_window(c, {(0, 'rain0total'): 12, (0, 'th0temp'): 1}, now, midnight, 3600)
    assert out['rain_today_mm'][-1] == 0.2 and 0.8 in out['rain_today_mm']
    assert len(out['t']) == len(out['temperature_c']) == 27
    assert out['temperature_c'][0] is not None and out['humidity_percent'][0] is None


def test_sensor_battery_collection():
    import sqlite3
    col = load_source_module('col_batt', ROOT / 'meteobridge/tools/weather_collector_v3_3.py')
    pub = load_source_module('pub_batt', ROOT / 'meteobridge/tools/sqlite_weather_json_publisher_v1_2.py')
    values = {f'b{i}': '0.0' for i in range(len(col.BATTERY_FIELDS))}
    values['b3'] = '1.0'
    rows = col.battery_rows(values)
    assert rows[0][0] == 'iss' and rows[0][1] == 1 and rows[1][1] == 0
    c = sqlite3.connect(':memory:')
    c.execute('CREATE TABLE sensor_battery_health(timestamp_utc INTEGER NOT NULL,unit TEXT NOT NULL,low_battery INTEGER,signal_dbm REAL,PRIMARY KEY(timestamp_utc,unit))')
    c.executemany('INSERT INTO sensor_battery_health VALUES(?,?,?,?)', [(1000 + 60 * i, 'wind', int(i < 2), -70.0) for i in range(5)])
    data = pub.battery_data(c, 1300)
    assert data['units'][0]['unit'] == 'wind' and data['units'][0]['low_minutes_30d'] == 2 and data['units'][0]['low_battery'] is False


def test_sensor_voltage_collector(monkeypatch):
    import sqlite3
    mod = load_source_module('volt_col', ROOT / 'meteobridge/tools/sensor_voltage_collector.py')
    live = {'piezoRain': [{'id': '0x13', 'battery': '5', 'voltage': '3.12', 'ws90cap_volt': '2.5'}]}
    sensors = [{'img': 'wh90', 'rssi': '-82'}]
    monkeypatch.setattr(mod, 'get_json', lambda url, timeout=8: live if 'livedata' in url else sensors)
    rows = mod.ecowitt_status('x')
    assert rows == [{'unit': 'ecowitt', 'voltage_v': 3.12, 'aux_voltage_v': 2.5, 'rssi_dbm': -82.0, 'battery_level': 5}]
    c = sqlite3.connect(':memory:')
    db = ROOT / 'tmp_volt_test.db'
    try:
        assert mod.write(db, rows, 1000) == 1
        pub = load_source_module('pub_volt', ROOT / 'meteobridge/tools/sqlite_weather_json_publisher_v1_2.py')
        conn = sqlite3.connect(db)
        conn.execute('CREATE TABLE sensor_battery_health(timestamp_utc INTEGER NOT NULL,unit TEXT NOT NULL,low_battery INTEGER,signal_dbm REAL,PRIMARY KEY(timestamp_utc,unit))')
        conn.execute("INSERT INTO sensor_battery_health VALUES(960,'ecowitt',0,NULL)")
        conn.execute("INSERT INTO sensor_voltage_health VALUES(960,'ecowitt_lightning',NULL,NULL,-90,5)")
        units = {u['unit']: u for u in pub.battery_data(conn, 1000)['units']}
        assert units['ecowitt_lightning']['battery_level'] == 5
        item = units['ecowitt']
        assert item['voltage_v'] == 3.12 and item['signal_dbm'] == -82.0
        conn.close()
    finally:
        db.unlink(missing_ok=True)

def test_static_pages_switch_never_includes_third_party_pages(tmp_path, monkeypatch):
    dash = _dash(tmp_path)
    monkeypatch.delenv('DASHBOARD_STATIC_PAGES', raising=False)
    assert not dash.static_pages()
    monkeypatch.setenv('DASHBOARD_STATIC_PAGES', 'all')
    pages = dash.static_pages()
    assert 'rainfall.html' in pages and 'indexnew.html' in pages
    assert 'console.html' not in pages and 'weather34.html' not in pages
    monkeypatch.setenv('DASHBOARD_STATIC_PAGES', 'console.html,graphs.html')
    assert set(dash.static_pages()) == {'graphs.html'}

def test_feeds_only_upload_skips_unchanged_files(tmp_path, monkeypatch):
    dash = _dash(tmp_path)
    dash.OUT = tmp_path / 'out'; dash.OUT.mkdir()
    dash.LD = tmp_path / 'logs'; dash.LD.mkdir()
    (dash.LD / 'weather_rainfall_minute.json').write_text('{"a":1}')
    dash.IMG = tmp_path / 'latest.jpg'; dash.IMG.write_bytes(b'jpg1')
    sent_names = lambda: [n for n in dash.publish_feeds()['sent'] if n != 'status-live.json']
    sent = []
    class FTP:
        def storbinary(self, command, handle): sent.append(command)
        def delete(self, name): pass
        def rename(self, old, new): pass
        def quit(self): pass
        def close(self): pass
    monkeypatch.setattr(dash, 'ftp_client', lambda: FTP())
    assert sent_names() == ['latest.jpg', 'weather_rainfall_minute.json']
    assert sent_names() == []
    (dash.LD / 'weather_rainfall_minute.json').write_text('{"a":2}'); dash.IMG.write_bytes(b'jpg2')
    assert sent_names() == ['latest.jpg', 'weather_rainfall_minute.json']

def test_memo_reuses_result_until_ttl(tmp_path):
    dash = _dash(tmp_path)
    dash.LD = tmp_path / 'logs'; dash.LD.mkdir()
    calls = []
    fn = lambda: calls.append(1) or {'n': len(calls)}
    assert dash.memo('k', 60, fn) == {'n': 1} and dash.memo('k', 60, fn) == {'n': 2}
    dash.MEMO['on'] = True
    try:
        assert dash.memo('k', 60, fn) == {'n': 3} and dash.memo('k', 60, fn) == {'n': 3}
        assert dash.memo('k', 0, fn) == {'n': 4}
    finally:
        dash.MEMO['on'] = False

def test_publish_cycle_sends_feeds_every_run_and_media_every_five_minutes(tmp_path, monkeypatch):
    dash = _dash(tmp_path)
    dash.OUT = tmp_path / 'out'; dash.OUT.mkdir()
    dash.LD = tmp_path / 'logs'; dash.LD.mkdir()
    dash.IMG = tmp_path / 'latest.jpg'; dash.IMG.write_bytes(b'jpg')
    (dash.OUT / 'weather_graphs.json').write_text('{"a":1}')
    (dash.LD / 'weather_indoor_humidity.json').write_text('{"indoor_humidity_percent":56}')
    sent = []
    class FTP:
        def storbinary(self, command, handle): sent.append(command)
        def delete(self, name): pass
        def rename(self, old, new): pass
        def quit(self): pass
        def close(self): pass
    media = []
    monkeypatch.setattr(dash, 'ftp_client', lambda: FTP())
    monkeypatch.setattr(dash, 'publish', lambda: media.append(1) or {'state': 'published'})
    assert dash.publish_cycle() == {'state': 'published'} and len(media) == 1
    assert 'STOR weather_graphs.json.uploading' in sent
    assert 'STOR weather_indoor_humidity.json.uploading' in sent
    (dash.OUT / 'weather_graphs.json').write_text('{"a":2}')
    (dash.LD / 'weather_indoor_humidity.json').write_text('{"indoor_humidity_percent":57}')
    dash.FEED_MIN_SECONDS['weather_graphs.json'] = 0
    assert dash.publish_cycle()['state'] == 'feeds' and len(media) == 1
    assert sent.count('STOR weather_graphs.json.uploading') == 2
    assert sent.count('STOR weather_indoor_humidity.json.uploading') == 2

def test_daily_history_split_per_year_with_index(tmp_path):
    dash = _dash(tmp_path)
    rows = [{'date': '2025-12-31', 'rain_mm': 1.0, 'uv_max': None}, {'date': '2026-01-01', 'rain_mm': 0.0}, {'date': 'bad'}]
    folder = tmp_path / 'daily'
    dash.write_daily_split(rows, folder)
    index = json.loads((folder / 'index.json').read_text())['years']
    assert set(index) == {'2025', '2026'}
    assert index['2025']['keys'] == ['rain_mm'] and index['2025']['n'] == 1
    assert json.loads((folder / '2026.json').read_text())[0]['date'] == '2026-01-01'
    before = index['2025']['v']
    dash.write_daily_split(rows + [{'date': '2026-01-02', 'rain_mm': 2}], folder)
    after = json.loads((folder / 'index.json').read_text())['years']
    assert after['2025']['v'] == before and after['2026']['n'] == 2

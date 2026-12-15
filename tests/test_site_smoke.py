#!/usr/bin/env python3
"""Generate the site with no data and load every page in headless Chrome, failing on any JavaScript error.
Skips when Chrome is not installed. Run with: python3 -m unittest test_site_smoke -v"""
import json, os, re, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
CHROME = next((c for c in (os.environ.get('CHROME_BIN'), '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
               shutil.which('google-chrome'), shutil.which('chromium'), shutil.which('chromium-browser')) if c and Path(c).exists()), None)
HOOK = '<script>window.__errs=[];addEventListener("error",e=>__errs.push(e.message));addEventListener("unhandledrejection",e=>__errs.push(String(e.reason)));' \
       'addEventListener("load",()=>setTimeout(()=>{const d=document.createElement("pre");d.id="hws-errs";d.textContent=JSON.stringify(__errs);document.body.append(d)},300))</script>'


class SiteSmoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix='hws-smoke-'))
        env = dict(os.environ, WEATHERCAM_ROOT=str(cls.tmp / 'root'), DASHBOARD_OUT=str(cls.tmp / 'out'))
        (cls.tmp / 'root').mkdir()
        subprocess.run([sys.executable, str(HERE / 'weathercam_dashboard' / 'dashboard.py')], env=env, check=True, capture_output=True)
        cls.out = cls.tmp / 'out'

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_all_pages_share_navigation_and_width(self):
        css = (self.out / 'site.css').read_text()
        self.assertIn('--page-w:1550px', css)
        for page in self.out.glob('*.html'):
            if page.name in ('mobile.html', 'index.html') or 'weather34' in page.name:
                continue
            self.assertIn('site.js', page.read_text(), page.name)

    def test_about_pages_omit_coordinates(self):
        for name in ('about', 'station'):
            with self.subTest(page=name):
                html = (self.out / (name + '.html')).read_text()
                self.assertNotIn('Coordinates', html)
                self.assertNotIn('openstreetmap.org', html)
                embedded = re.search(r'<script type="application/json" id="data">(.*?)</script>', html, re.S)
                feed = json.loads((self.out / (name + '.data.json')).read_text())
                for data in (json.loads(embedded.group(1)), feed):
                    self.assertTrue(data['site']['station'])
                    self.assertNotIn('latitude', data['site'])
                    self.assertNotIn('longitude', data['site'])

    @unittest.skipUnless(CHROME, 'Chrome not installed')
    def test_stations_direction_wrap_and_difference_mode(self):
        fixture = '''<script>
        const samples={t:['2026-12-10T00:00:00Z','2026-12-10T00:05:00Z'],
          wind_direction_deg_0:[359,1],wind_direction_deg_1:[1,359],wind_direction_deg_2:[90,92],
          wind_speed_mph_0:[3,4],wind_speed_mph_1:[4,3],wind_gust_mph_0:[5,6],wind_gust_mph_1:[6,5],
          dew_point_c_0:[1,1],dew_point_c_1:[2,2],rain_rate_mm_h_0:[0,1],rain_rate_mm_h_1:[0.5,0]};
        window.fetch=async url=>({ok:true,json:async()=>url.startsWith('weather_stations_compare.json')
          ?{source:'sqlite-v3',periods:{'24h':samples,'7d':samples}}:{source:'sqlite-v3',samples:[]}});
        </script>'''
        probe_js = '''<script>
        addEventListener('load',()=>setTimeout(()=>{
          const wrap=[...document.querySelectorAll('svg[aria-label="Wind direction"] path')]
            .map(p=>p.getAttribute('d').replace(/[^ML]/g,'')).join(',');
          document.querySelector('#stnmode').value='diff';
          document.querySelector('#stnmode').dispatchEvent(new Event('change'));
          document.querySelector('[data-p="7d"]').click();
          const data=stnData('7d');
          const titles=['Wind direction','Wind speed','Wind gust','Rain rate','Dew point'];
          const present=titles.every(t=>document.querySelector(`svg[aria-label="${t} difference"] path`));
          const output=document.createElement('pre');
          output.id='station-check';
          output.textContent=[wrap,data.wind_direction_deg_d1.join(','),present].join(';');
          document.body.append(output);
        },100));
        </script>'''
        html = (self.out / 'graphs.html').read_text()
        probe = self.out / 'stations-probe.html'
        probe.write_text(html.replace('<head>', '<head>' + fixture, 1).replace('</body>', probe_js + '</body>', 1))
        res = subprocess.run([CHROME, '--headless=new', '--disable-gpu', '--no-sandbox',
                              '--virtual-time-budget=3000', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost',
                              '--dump-dom', probe.as_uri() + '#stations'], capture_output=True, text=True, timeout=60, check=True)
        self.assertIn('<pre id="station-check">MM,MM,ML;2,-2;true</pre>', res.stdout)

    @unittest.skipUnless(CHROME, 'Chrome not installed')
    def test_home_displays_distinct_indoor_and_outdoor_humidity(self):
        fixture = '''<script>
        const published=Date.now();
        window.fetch=async url=>({ok:true,json:async()=>url.startsWith('weather_indoor_humidity.json?')
          ?{indoor_humidity_percent:56,valid_until:new Date(published+60000).toISOString()}
          :{updated:new Date(published).toISOString(),humidity_percent:84}});
        </script>'''
        probe_js = '''<script>
        (async()=>{
          W=await HWS.refreshWeather(W);
          await pollHumidity();
          render();
          const readings=()=>[...document.querySelectorAll('#tiles .s-tile')]
            .filter(t=>t.querySelector('.k').textContent.endsWith('humidity'))
            .map(t=>t.textContent).join(';');
          const fresh=readings();
          Date.now=()=>published+61000;
          render();
          el('pre','',fresh+'|'+readings(),document.body).id='humidity-check';
        })();
        </script>'''
        html = (self.out / 'indexnew.html').read_text()
        probe = self.out / 'humidity-probe.html'
        probe.write_text(html.replace('<head>', '<head>' + fixture, 1).replace('</body>', probe_js + '</body>', 1))
        try:
            res = subprocess.run([CHROME, '--headless=new', '--disable-gpu', '--no-sandbox',
                                  '--virtual-time-budget=3000', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost',
                                  '--dump-dom', probe.as_uri()], capture_output=True, text=True, timeout=60, check=True)
            self.assertIn('<pre id="humidity-check">Outdoor humidity84%;Indoor humidity56%|Outdoor humidity84%;Indoor humidity–</pre>', res.stdout)
        finally:
            probe.unlink()

    @unittest.skipUnless(CHROME, 'Chrome not installed')
    def test_no_javascript_errors(self):
        for page in sorted(self.out.glob('*.html')):
            html = page.read_text()
            if 'site.js' not in html:
                continue
            redirect = re.search(r'<meta http-equiv="refresh" content="0;url=([^"#]+)#([^"]+)">', html)
            if redirect:
                self.assertTrue((self.out / redirect.group(1)).is_file(), page.name + ' redirects to a missing page')
                self.assertIn('href="' + redirect.group(1) + '#' + redirect.group(2) + '"', html)
                continue
            probe = self.out / ('probe-' + page.name)
            probe.write_text(re.sub(r'<head>', '<head>' + HOOK, html, count=1))
            res = subprocess.run([CHROME, '--headless=new', '--disable-gpu', '--no-sandbox', '--virtual-time-budget=4000',
                                  '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost',
                                  '--dump-dom', probe.as_uri()], capture_output=True, text=True, timeout=60)
            m = re.search(r'<pre id="hws-errs">(.*?)</pre>', res.stdout, re.S)
            self.assertIsNotNone(m, page.name + ' did not finish loading')
            self.assertEqual(m.group(1).strip(), '[]', page.name + ' raised JavaScript errors')


if __name__ == '__main__':
    unittest.main()

"""Необязательная проверка в настоящем браузере (pytest + playwright + Chromium).
Не требует внешней сети; использует только файлы examples.
"""
import base64
import io
import mimetypes
import re
import urllib.request
import urllib.error
import shutil
import threading
from pathlib import Path
from http.server import ThreadingHTTPServer

import openpyxl
import pytest
from molradar.app.server import Store, make_handler

pw = pytest.importorskip('playwright.sync_api')
CHROME = shutil.which('chromium') or shutil.which('chromium-browser') or shutil.which('google-chrome')
pytestmark = pytest.mark.skipif(not CHROME, reason='Системный Chromium не установлен')
EXAMPLES = Path(__file__).parent.parent / 'examples'


def test_real_browser_summary_and_downloads(tmp_path):
    store=Store(tmp_path/'reports')
    httpd=ThreadingHTTPServer(('127.0.0.1',0),make_handler(store))
    threading.Thread(target=httpd.serve_forever,daemon=True).start()
    errors=[]
    try:
        with pw.sync_playwright() as p:
            browser=p.chromium.launch(executable_path=CHROME,headless=True,args=['--no-sandbox','--disable-dev-shm-usage'])
            page=browser.new_page(viewport={'width':1360,'height':880},accept_downloads=True)
            page.on('pageerror',lambda e: errors.append(str(e)))
            base=f'http://127.0.0.1:{httpd.server_address[1]}'
            bridged=False
            try:
                page.goto(base+'/')
                print('Browser transport: direct localhost HTTP')
            except pw.Error as exc:
                if 'ERR_BLOCKED_BY_ADMINISTRATOR' not in str(exc):
                    raise
                # В ограниченном CI проверяем DOM/JS на HTML fixture, а HTTP — отдельно
                # настоящим локальным клиентом. Не меняем политику браузера.
                bridged=True
                print('Browser transport: local HTML fixture + actual HTTP backend via test bridge; file Blob captured before native download')
                def request_http(path, opts):
                    assert path.startswith('/api/'), path
                    body=opts.get('body')
                    request=urllib.request.Request(base+path, data=body.encode() if body is not None else None,
                                                   method=opts.get('method') or 'GET',headers=opts.get('headers') or {})
                    try:
                        response=urllib.request.urlopen(request,timeout=30)
                    except urllib.error.HTTPError as ex:
                        response=ex
                    with response:
                        return {'status':response.code,'headers':dict(response.headers),'body':base64.b64encode(response.read()).decode()}
                page.expose_function('__test_http',request_http)
                static=Path(__file__).parent.parent/'molradar'/'app'/'static'
                html=(static/'index.html').read_text(encoding='utf-8')
                def asset(m):
                    f=static/m.group(1)
                    return 'data:'+ (mimetypes.guess_type(f.name)[0] or 'application/octet-stream') +';base64,'+base64.b64encode(f.read_bytes()).decode()
                html=re.sub(r'/static/([\w-]+\.(?:png|ico|svg|jpg))',asset,html)
                bridge="""<script>
                window.fetch=async (path,opts={})=>{
                    const r=await window.__test_http(String(path), {method:opts.method||'GET',body:opts.body??null,headers:opts.headers||{}});
                    return new Response(Uint8Array.from(atob(r.body), c=>c.charCodeAt(0)),{status:r.status,headers:r.headers});
                };
                window.__downloads=[];
                const blobs=new Map();const makeURL=URL.createObjectURL.bind(URL);
                URL.createObjectURL=(blob)=>{const u=makeURL(blob);blobs.set(u,blob);return u;};
                const anchorClick=HTMLAnchorElement.prototype.click;
                HTMLAnchorElement.prototype.click=function(){
                    if(this.download && blobs.has(this.href)){
                        const name=this.download;const blob=blobs.get(this.href);
                        blob.arrayBuffer().then(buf=>{let b='';const a=new Uint8Array(buf);for(let i=0;i<a.length;i+=32768)b+=String.fromCharCode(...a.subarray(i,i+32768));window.__downloads.push({name,body:btoa(b)});});
                    } else anchorClick.call(this);
                };
                </script>"""
                page.set_content(html.replace('<script>',bridge+'<script>',1))
            pw.expect(page.locator('[data-tab="result"]')).to_have_attribute('aria-selected','true')
            def analyze(paths):
                before={r['id'] for r in store.list()}
                page.locator('#analyzeBtn').click()
                page.locator('#fileInput').set_input_files([str(x) for x in paths])
                page.locator('#runBtn').click()
                pw.expect(page.locator('#scrim')).not_to_have_class('scrim open',timeout=30000)
                page.wait_for_function('document.querySelector(".summary-hero") && document.querySelector("#summaryCandidate")',timeout=30000)
                meta=next(r for r in store.list() if r['id'] not in before)
                # Wait until asynchronous report selection has updated the active view.
                page.wait_for_function('(id) => document.querySelector(".item[aria-current=true]")?.dataset.id === id', arg=meta['id'],timeout=30000)
                pw.expect(page.locator('[data-tab="result"]')).to_have_attribute('aria-selected','true')
                return meta
            paths=sorted(EXAMPLES.glob('*.xlsx'))+[EXAMPLES/'2'/'клиника_НМРЛ_10_молекул.xlsx']
            meta=analyze(paths)
            data=store.get(meta['id'])
            leader=next(m for m in data['molecules'] if m['key']==data['primary_candidate_key'])
            pw.expect(page.locator('.summary-hero h2')).to_have_text(leader['name'])
            pw.expect(page.locator('.summary-kpi')).to_have_count(3)
            pw.expect(page.locator('.summary-hero')).to_contain_text('не прошёл все критерии' if not leader['finalist'] else 'прошёл оба этапа')
            page.screenshot(path=str(tmp_path/'главная.png'))
            def download(selector):
                if bridged:
                    count=page.evaluate('window.__downloads.length')
                    page.locator(selector).click()
                    page.wait_for_function('(n)=>window.__downloads.length>n',arg=count,timeout=30000)
                    got=page.evaluate('window.__downloads[window.__downloads.length-1]')
                    content=base64.b64decode(got['body'])
                    file=tmp_path/(str(count)+'_'+got['name'])
                    file.write_bytes(content)
                else:
                    with page.expect_download(timeout=30000) as event:
                        page.locator(selector).click()
                    assert event.value.failure() is None
                    # Playwright хранит загрузку во временном файле без расширения, а openpyxl
                    # проверяет расширение: читаем байты, а не путь.
                    file=io.BytesIO(Path(event.value.path()).read_bytes())
                return openpyxl.load_workbook(file,data_only=True)
            wb=download('.rep-head a[data-export="radar"]')
            assert wb.sheetnames[0]=='Карточка препарата'
            assert wb.worksheets[0]['A2'].value==leader['name']
            other=next(m for m in data['molecules'] if m['key']!=leader['key'] and m['econ'])
            page.locator('#summaryCandidate').select_option(other['key'])
            pw.expect(page.locator('.summary-hero h2')).to_have_text(other['name'])
            wb=download('#dlBtn')
            assert wb.sheetnames[:2]==['Карточка препарата','Выбранный кандидат']
            assert wb.worksheets[0]['A2'].value==leader['name']
            assert wb.worksheets[1]['A2'].value==other['name']
            page.locator('[data-tab="econ"]').click()
            pw.expect(page.locator('section.block').first).to_be_visible()
            page.locator('[data-tab="overview"]').click()
            pw.expect(page.locator('.verdict')).to_be_visible()
            page.locator('[data-tab="clinic"]').click()
            page.locator('[data-tab="rating"]').click()
            page.locator('[data-tab="data"]').click()
            page.locator('[data-tab="result"]').click()
            meta2=analyze([EXAMPLES/'2'/'клиника_НМРЛ_10_молекул.xlsx'])
            assert meta2['id']!=meta['id'] and meta2['molecules']==10
            data2=store.get(meta2['id'])
            newleader=next(m for m in data2['molecules'] if m['key']==data2['primary_candidate_key'])
            pw.expect(page.locator('.summary-hero h2')).to_have_text(newleader['name'])
            wb=download('.rep-head a[data-export="radar"]')
            assert wb.worksheets[0]['A2'].value==newleader['name']
            assert 'Выбранный кандидат' not in wb.sheetnames
            assert wb['Рейтинг'].max_row==11
            assert 'Молекулы' in download('.rep-head a[data-export="assumptions"]').sheetnames
            # Ошибка скачивания не выдаёт ошибочный JSON за Excel.
            radar=store.root/meta2['id']/'радар.xlsx'
            saved=radar.with_suffix('.backup')
            radar.rename(saved)
            try:
                page.locator('.rep-head a[data-export="radar"]').click()
                pw.expect(page.locator('#downloadStatus')).to_contain_text('Файл отчёта не найден',timeout=10000)
            finally:
                saved.rename(radar)
            assert errors==[]
            browser.close()
    finally:
        httpd.shutdown()
        httpd.server_close()

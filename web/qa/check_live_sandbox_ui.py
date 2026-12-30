"""Launch the real app's sandbox, restrict UI requests to scan/preview, check & capture.
No registry/tasks, handoff, authorization, execution, restore, or native Windows validation.
Usage from the project environment: python web/qa/check_live_sandbox_ui.py --screenshot FILE
"""
import argparse
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright


def main():
    ap=argparse.ArgumentParser();ap.add_argument('--screenshot',type=Path);cfg=ap.parse_args()
    repo=Path(__file__).resolve().parents[2]
    with tempfile.TemporaryDirectory(prefix='dt-live-demo-') as folder, socket.socket() as reserve:
        reserve.bind(('127.0.0.1',0)); port=reserve.getsockname()[1]; reserve.close()
        origin=f'http://127.0.0.1:{port}'
        cmd=[sys.executable,'-m','disktrace.launcher','--mode','sandbox','--headless','--port',str(port),'--state-dir',folder]
        with subprocess.Popen(cmd,cwd=repo) as engine:
            try:
                for _ in range(200):
                    if engine.poll() is not None: raise RuntimeError('Sandbox launcher exited')
                    try:
                        with socket.create_connection(('127.0.0.1',port),timeout=.15): break
                    except OSError: time.sleep(.05)
                else: raise RuntimeError('Sandbox startup timed out')
                with sync_playwright() as pw:
                    b=pw.chromium.launch(executable_path=os.environ.get('DT_CHROMIUM')); page=b.new_page(viewport={'width':1440,'height':940},reduced_motion='reduce')
                    page.set_default_timeout(12000)
                    errors=[]; unexpected=[]
                    page.on('pageerror',lambda e: errors.append(str(e)))
                    def block_external_or_write(route):
                        u=urlsplit(route.request.url)
                        if u.netloc!=f'127.0.0.1:{port}' or (route.request.method not in ('GET','HEAD') and u.path not in ('/api/scan/start','/api/cleanup/preview','/api/backups/preview')):
                            unexpected.append((route.request.method,u.path));route.abort()
                        else:route.continue_()
                    page.route('**/*',block_external_or_write)
                    page.goto(origin,wait_until='networkidle')
                    api=page.request.get(origin+'/api/overview').json()
                    assert api.get('mode')=='sandbox' and api['volumes'] and all(v['is_virtual_test'] for v in api['volumes']), 'Refuse any non-fixture volume'
                    page.get_by_role('button',name='扫描隔离测试卷',exact=True).click()
                    page.get_by_text('块隔离测试卷的只读快照',exact=False).wait_for()
                    page.get_by_role('button',name='关闭',exact=True).click()
                    if cfg.screenshot:
                        cfg.screenshot.parent.mkdir(parents=True,exist_ok=True)
                        page.screenshot(path=str(cfg.screenshot))
                    page.locator('nav').get_by_role('button',name='磁盘详情与增量').click()
                    page.get_by_role('tab',name='大小文件筛选与单独确认').click()
                    page.get_by_role('table').wait_for()
                    page.locator('nav').get_by_role('button',name='清理建议与授权').click()
                    button=page.locator('button:not(:disabled)').filter(has_text='预览可清理文件').first
                    with page.expect_response(lambda r:r.url.endswith('/api/cleanup/preview')) as res:
                        button.click()
                    r=res.value
                    assert r.ok,(r.status,r.text()[:270])
                    d=r.json(); assert d.get('confirmation_token') and d.get('files')
                    assert all(Path(f['abs_path']).is_relative_to(folder) for f in d['files'])
                    page.get_by_role('dialog').get_by_label('实际操作文件').wait_for()
                    page.keyboard.press('Escape')
                    for nav in ['跨盘精确查重','日周月计划日志','备份中心与恢复','操作历史','设置']:
                        page.locator('nav').get_by_role('button',name=nav).click()
                        page.get_by_role('heading',name=nav,level=1,exact=True).wait_for()
                    page.locator('nav').get_by_role('button',name='备份中心与恢复').click()
                    page.get_by_label('源文件或目录（每行一个完整路径）').fill(d['files'][0]['abs_path'])
                    with page.expect_response(lambda r:r.url.endswith('/api/backups/preview')) as br:
                        page.get_by_role('button',name='手动创建压缩备份').click()
                    assert br.value.ok,(br.value.status,br.value.text()[:270])
                    preview=br.value.json(); assert len(preview.get('files',[]))==1
                    page.get_by_role('dialog').get_by_label('实际操作文件').wait_for()
                    page.keyboard.press('Escape')
                    assert not (errors or unexpected),(errors,unexpected)
                    print(f'Actual local sandbox: {len(api["volumes"])} synthetic volumes; real read-only scan and preview of {len(d["files"])} fixture files; separate single-file backup preview; 8 pages; zero authorization/execute/restore.');b.close()
            finally:
                engine.terminate()
                try:engine.wait(5)
                except subprocess.TimeoutExpired:engine.kill();engine.wait()

if __name__=='__main__':main()

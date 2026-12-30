"""Smoke-test the built frontend in Chromium. All backend responses and file names are fictitious.
From web/: npm run build; python qa/check_native_ui.py [--screenshots /tmp/output].
Requires Playwright's Chromium (or a system chromium). No Windows or real disk acceptance claim.
"""
from __future__ import annotations

import argparse
import functools
import os
import shutil
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--screenshots",type=Path)
    args=ap.parse_args()
    root=Path(__file__).resolve().parents[1]/"dist"
    assert (root/"index.html").is_file(),"Build web first"
    srv=ThreadingHTTPServer(("127.0.0.1",0),functools.partial(Quiet,directory=str(root)))
    threading.Thread(target=srv.serve_forever,daemon=True).start()
    origin=f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        with sync_playwright() as p:
            browser=p.chromium.launch(executable_path=os.environ.get("DT_CHROMIUM") or None)
            for mode in ("formal","sandbox"):
                ctx=browser.new_context(viewport={"width":1280,"height":820},reduced_motion="reduce")
                page=ctx.new_page(); errors=[]; calls=[]
                page.on("pageerror",lambda e: errors.append(str(e)))
                vol=dict(volume_id="FAKE-DATA",label="样本盘",drive_letter="T:",used_bytes=1024,total_bytes=2048,free_bytes=1024,is_supported=True,write_authorized=False,is_virtual_test=mode=="sandbox")
                fake={**vol,"volume_id":"OTHER-TEST","label":"不应在正式模式展示","is_virtual_test":True}
                rule=dict(volume_id=vol["volume_id"],rule_id="cache",title="样本缓存",eligible_count=1,reclaim_bytes=11,whitelist_regenerable=True,policy={"authorized":False,"previewed":False,"min_age_days":3})
                filename=r"T:\fixture\one.tmp"; target=r"T:\fixture_backups"
                def routes(rt):
                    path=urlsplit(rt.request.url).path; method=rt.request.method
                    payload=rt.request.post_data_json if method=="POST" else {}
                    calls.append((path,payload))
                    data={}
                    if path=="/api/overview": data=dict(mode=mode,volumes=[vol,fake],backup_target_dir=target,recent_logs=[])
                    elif path=="/api/protection": data={"built_in":[],"user_entries":[]}
                    elif path=="/api/backups": data={"backup_target_dir":target}
                    elif path=="/api/schedules": data={"schedules":[]}
                    elif path=="/api/settings/appearance":data={"theme":"system","scale":100,"reduce_motion":False}
                    elif path.endswith("/detail"): data=dict(volume=vol,latest_snapshot=None,recommendations=[rule])
                    elif path=="/api/cleanup/preview":data=dict(confirmation_token="fixture-only",volume_id="FAKE-DATA",files=[dict(abs_path=filename,size_bytes=11)],target_dir=target)
                    elif path=="/api/volumes/authorize": vol["write_authorized"]=True
                    elif path=="/api/rules/policy":rule["policy"]["authorized"]=True
                    elif path=="/api/cleanup/execute":data={"deleted_count":1,"gross_freed_bytes":11,"backup_occupied_bytes":0,"net_freed_bytes":11,"backup_id":"demo"}
                    else: raise AssertionError(f"unexpected fixture request: {path}")
                    rt.fulfill(json=data)
                page.route(origin+"/api/**",routes)
                page.goto(origin);page.get_by_role("heading",name="T: 样本盘").wait_for()
                if mode=="formal":
                    assert page.get_by_text("不应在正式模式展示",exact=False).count()==0
                    assert page.get_by_role("button",name="隔离验收演练工具").count()==0
                    page.get_by_role("button",name="磁盘详情与增量").click()
                    assert page.get_by_text("注入突增日志样本",exact=True).count()==0
                    page.get_by_role("button",name="清理建议与授权").click()
                    page.get_by_role("button",name="预览可清理文件").click()
                    dlg=page.get_by_role("dialog");dlg.get_by_text(filename,exact=True).wait_for()
                    assert not dlg.get_by_role("button",name="备份并清理",exact=True).is_enabled()
                    assert not any(path.endswith("/execute") for path,_ in calls)
                    page.keyboard.press("Escape")
                    assert dlg.count()==0
                    assert not any(path.endswith("/authorize") for path,_ in calls)
                    page.get_by_role("button",name="预览可清理文件").click()
                    dlg.get_by_role("button",name="允许此卷受控写入").click()
                    dlg.get_by_role("button",name="仅授权此卷的本条规则").click()
                    dlg.get_by_label("我已核对文件清单、目标及影响").check()
                    dlg.get_by_role("button",name="备份并清理",exact=True).click()
                    page.get_by_text("安全清理成功",exact=False).wait_for()
                    assert [path for path,_ in calls].count("/api/cleanup/execute")==1
                    assert next(payload for path,payload in calls if path.endswith("/execute"))["confirmation_token"]=="fixture-only"
                    for label in ["跨盘精确查重","日周月计划日志","备份中心与恢复","操作历史","设置","储存空间总览"]:
                        page.locator("nav").get_by_role("button",name=label).click()
                        page.get_by_role("heading",name=label,exact=True,level=1).wait_for()
                    if args.screenshots: args.screenshots.mkdir(parents=True,exist_ok=True);page.screenshot(path=str(args.screenshots/"formal-light.png"))
                    page.get_by_label("外观模式").select_option("dark")
                    assert page.locator("html").get_attribute("data-theme")=="dark"
                    page.set_viewport_size({"width":640,"height":820})
                    assert page.evaluate("document.documentElement.scrollWidth<=window.innerWidth+1")
                    if args.screenshots:page.screenshot(path=str(args.screenshots/"formal-dark-640.png"))
                    page.emulate_media(color_scheme="dark")
                    page.get_by_label("外观模式").select_option("system")
                    assert page.locator("html").get_attribute("data-theme")=="dark"
                    assert page.get_by_role("button",name="已减少动画").is_disabled()
                else:
                    page.get_by_role("button",name="隔离验收演练工具").click()
                    page.get_by_text("重置全部沙箱样本").wait_for()
                    page.get_by_role("button",name="磁盘详情与增量").click()
                    page.get_by_role("button",name="注入突增日志样本").wait_for()
                assert not errors,errors
                print(mode,": native-served bundle and fixture checks passed")
                ctx.close()
            browser.close()
    finally:
        srv.shutdown();srv.server_close()

if __name__=="__main__":
    main()

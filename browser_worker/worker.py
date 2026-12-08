"""Chromium renderer in a networkless container. All resources mediated via stdio."""
import base64
import json
import os
import signal
import sys
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright
# -I removes the script directory from sys.path; this is a fixed trusted image path.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from audit import scan_page, read_elements


def send(value):
    print(json.dumps(value, ensure_ascii=True), flush=True)


def run(host, checks=()):
    counters = dict(requests=0, blocked=0, failed=0, http_errors=0, js_errors=0)
    status, body_present, screenshot = None, False, None
    navigation = False
    functional_checks=[]
    accessibility = None
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, chromium_sandbox=True, args=['--disable-background-networking', '--disable-quic'])
        try:
            ctx = browser.new_context(viewport={'width': 1024, 'height': 768}, service_workers='block', accept_downloads=False, ignore_https_errors=False)
            def route_request(route):
                req = route.request
                counters['requests'] += 1
                try:
                    u = urlsplit(req.url)
                    if req.method != 'GET' or u.scheme != 'https' or u.netloc.lower() != host or counters['requests'] > 60:
                        counters['blocked'] += 1
                        route.abort(); return
                    send({'type':'fetch','url':req.url})
                    response = json.loads(sys.stdin.readline(3_000_000))
                    if 'error' in response:
                        if response['error'] in ('REDIRECT_BLOCKED','RESOURCE_LIMIT','BUDGET','ORIGIN_BLOCKED','UNSUPPORTED_RESPONSE'):
                            counters['blocked'] += 1
                        else:
                            counters['failed'] += 1
                        route.abort(); return
                    if response['status'] >= 400:
                        counters['http_errors'] += 1
                    route.fulfill(status=response['status'], headers=response['headers'], body=base64.b64decode(response['body']))
                except Exception:
                    counters['failed'] += 1
                    try: route.abort()
                    except Exception: pass
            ctx.route('**/*', route_request)
            page = ctx.new_page()
            page.on('pageerror', lambda _: counters.__setitem__('js_errors', counters['js_errors']+1))
            try:
                response = page.goto('https://'+host+'/', wait_until='domcontentloaded', timeout=35000)
                status = response.status if response else None
                navigation = status is not None and 200 <= status < 300
                if navigation:
                    page.wait_for_timeout(1000)
                    if urlsplit(page.url).scheme != 'https' or urlsplit(page.url).netloc.lower() != host:
                        navigation = False
                        raise ValueError('Unexpected navigation')
                    body_present = page.locator('body').count() > 0
                    png = page.screenshot(timeout=5000, animations='disabled')
                    if len(png) <= 1_500_000:
                        screenshot = base64.b64encode(png).decode('ascii')
                    if body_present:
                        functional_checks = read_elements(page, checks)
                        accessibility = scan_page(page)
            except Exception:
                pass
            finally:
                ctx.close()
        finally:
            browser.close()
    send({'type':'result','http':status,'navigation':navigation,'body_present':body_present,'screenshot':screenshot,'accessibility':accessibility,'functional_checks':functional_checks,**counters})


if __name__ == '__main__':
    # A lost host connection cannot leave an indefinitely running renderer.
    signal.signal(signal.SIGALRM, lambda *_: os._exit(124))
    signal.alarm(55)
    try:
        run(sys.argv[1], json.loads(sys.argv[2]) if len(sys.argv)>2 else [])
    except Exception:
        send({'type':'unavailable'})

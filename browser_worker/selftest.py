"""Offline smoke test for the actual bundled axe and sandboxed Chromium."""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from audit import scan_page
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser=p.chromium.launch(headless=True, chromium_sandbox=True, args=['--disable-background-networking','--disable-quic'])
    try:
        page=browser.new_page(viewport={'width':1024,'height':768},service_workers='block')
        page.set_content('<html lang="en"><head><title>Offline fixture</title></head><body><main><button></button><img src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"></main></body></html>')
        result=scan_page(page)
        assert result.get('state')=='SCANNED', 'axe-core unavailable'
        assert {'button-name','image-alt'} <= {r['id'] for r in result['violations']}, 'Expected fixture violations absent'
        print('OK: sandboxed Chromium + axe-core; button-name and image-alt detected.')
    finally: browser.close()

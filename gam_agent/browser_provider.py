"""Select local Chrome or an explicitly configured Browserless session."""
import json,os
from urllib.parse import urlencode, urlsplit


class BrowserConnectionError(RuntimeError):
    pass


def provider_name():
    provider = os.getenv('BROWSER_PROVIDER', 'local').strip().lower()
    if provider not in {'local', 'browserless'}:
        raise ValueError('BROWSER_PROVIDER must be local or browserless')
    return provider


def browserless_endpoint():
    token = os.getenv('BROWSERLESS_API_TOKEN', '').strip()
    if not token:
        raise ValueError('Set BROWSERLESS_API_TOKEN in the runtime environment')
    endpoint = os.getenv('BROWSERLESS_ENDPOINT', 'wss://production-sfo.browserless.io').rstrip('/')
    url = urlsplit(endpoint)
    allowed = {'production-sfo.browserless.io', 'production-lon.browserless.io', 'production-ams.browserless.io'}
    if (url.scheme != 'wss' or url.hostname not in allowed or url.port is not None
            or url.username or url.password or url.query or url.fragment or url.path):
        raise ValueError('Use a standard Browserless regional wss endpoint without query parameters')
    mode = os.getenv('BROWSERLESS_BROWSER_MODE', 'standard')
    paths = {'standard': '', 'chrome': '/chrome', 'stealth': '/stealth'}
    if mode not in paths:
        raise ValueError('BROWSERLESS_BROWSER_MODE must be standard, chrome or stealth')
    # Configure the managed browser itself before a page is created. Its
    # default 800px viewport can otherwise select mobile-only ad inventory.
    launch = {'headless': False, 'args': ['--window-size=1440,1100'],
              'defaultViewport': {'width': 1440, 'height': 1100}}
    return endpoint + paths[mode] + '?' + urlencode({'token': token,
        'launch': json.dumps(launch), 'timeout': '110000', 'blockAds': 'false'})


def launch_browser(engine, *, headed=False, channel='chrome'):
    if provider_name() == 'local':
        options = {'headless': not headed}
        if channel == 'chrome':
            options['channel'] = 'chrome'
        return engine.chromium.launch(**options)
    endpoint = browserless_endpoint()
    try:
        return engine.chromium.connect_over_cdp(endpoint, timeout=30000)
    except Exception as error:
        # Playwright connection errors can echo the WebSocket token. Do not
        # propagate provider error text into logs, the chat, or manifests.
        category = type(error).__name__
    raise BrowserConnectionError('Browserless connection failed (' + category + ')') from None


def close_browser(browser):
    try:
        browser.close()
    except Exception:
        # Cleanup after a timed-out remote session must not leak its endpoint
        # or mask an existing capture/verification result.
        pass


def open_preview_page(browser, *, viewport, timezone_id):
    # Browserless recommends its default context so the managed session's
    # launch settings survive. A fresh session is used for each preview URL.
    if provider_name() == 'browserless' and browser.contexts:
        context = browser.contexts[0]
        page = context.new_page()
        page.set_viewport_size(viewport)
        return context, page, False
    context = browser.new_context(viewport=viewport, timezone_id=timezone_id)
    return context, context.new_page(), True


def wait_for_browser_check(page, response):
    if not response or response.status < 400:
        return True
    if response.status != 403 or 'checking your browser' not in page.title().lower():
        return False
    try:
        # Let the site's normal JavaScript browser check finish. The creative
        # still has to pass the unchanged image and visibility checks later.
        page.wait_for_function("document.title && !document.title.toLowerCase().includes('checking your browser')", timeout=15000)
        return True
    except Exception:
        return False

"""Select local Chrome or an explicitly configured Browserless session."""
import os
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
    return endpoint + '?' + urlencode({'token': token})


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

import contextlib,io,json,os,tempfile,types,unittest
from unittest.mock import MagicMock,patch
from urllib.parse import parse_qs,urlsplit
from gam_agent.browser_provider import launch_browser,browserless_endpoint,close_browser,open_preview_page,wait_for_browser_check,BrowserConnectionError


class BrowserProviderTests(unittest.TestCase):
    def test_local_chrome_remains_default(self):
        engine=types.SimpleNamespace(chromium=MagicMock())
        with patch.dict(os.environ,{},clear=True):
            self.assertIs(launch_browser(engine,headed=True),engine.chromium.launch.return_value)
        engine.chromium.launch.assert_called_once_with(headless=False,channel='chrome')
        engine.chromium.connect_over_cdp.assert_not_called()

    def test_browserless_uses_encoded_token_without_launching_local_chrome(self):
        engine=types.SimpleNamespace(chromium=MagicMock())
        with patch.dict(os.environ,{'BROWSER_PROVIDER':'browserless','BROWSERLESS_API_TOKEN':'token&must=remain+private'},clear=True):
            launch_browser(engine)
        endpoint=engine.chromium.connect_over_cdp.call_args.args[0]
        self.assertEqual(urlsplit(endpoint).hostname,'production-sfo.browserless.io')
        query=parse_qs(urlsplit(endpoint).query)
        self.assertEqual(query['token'],['token&must=remain+private'])
        self.assertEqual(query['blockAds'],['false'])
        self.assertEqual(query['timeout'],['110000'])
        self.assertEqual(json.loads(query['launch'][0])['defaultViewport'],{'width':1440,'height':1100})
        self.assertFalse(json.loads(query['launch'][0])['headless'])
        engine.chromium.launch.assert_not_called()

    def test_missing_token_fails_without_falling_back(self):
        engine=types.SimpleNamespace(chromium=MagicMock())
        with patch.dict(os.environ,{'BROWSER_PROVIDER':'browserless'},clear=True):
            with self.assertRaisesRegex(ValueError,'BROWSERLESS_API_TOKEN'):launch_browser(engine)
        engine.chromium.connect_over_cdp.assert_not_called()
        engine.chromium.launch.assert_not_called()

    def test_only_standard_secure_browserless_endpoints_are_accepted(self):
        rejected=['ws://production-sfo.browserless.io','wss://example.com','wss://production-sfo.browserless.io?proxy=residential','wss://production-sfo.browserless.io/stealth','wss://production-sfo.browserless.io:443','wss://user:password@production-sfo.browserless.io']
        for endpoint in rejected:
            with self.subTest(endpoint=endpoint),patch.dict(os.environ,{'BROWSERLESS_API_TOKEN':'secret','BROWSERLESS_ENDPOINT':endpoint},clear=True):
                with self.assertRaises(ValueError):browserless_endpoint()

    def test_connection_error_never_exposes_token(self):
        engine=types.SimpleNamespace(chromium=MagicMock())
        engine.chromium.connect_over_cdp.side_effect=RuntimeError('Could not connect wss://production-sfo.browserless.io?token=secret-must-not-print')
        with patch.dict(os.environ,{'BROWSER_PROVIDER':'browserless','BROWSERLESS_API_TOKEN':'secret-must-not-print'},clear=True):
            with self.assertRaises(BrowserConnectionError) as error:launch_browser(engine)
        self.assertNotIn('secret-must-not-print',str(error.exception))
        self.assertIsNone(error.exception.__context__)
        engine.chromium.launch.assert_not_called()

    def test_expired_session_cleanup_does_not_mask_capture_result(self):
        browser=MagicMock();browser.close.side_effect=RuntimeError('session token must not appear')
        close_browser(browser)
        browser.close.assert_called_once()

    def test_remote_preview_uses_managed_default_context(self):
        browser=MagicMock();context=MagicMock();browser.contexts=[context]
        with patch.dict(os.environ,{'BROWSER_PROVIDER':'browserless'}):
            actual,page,owned=open_preview_page(browser,viewport={'width':1440,'height':1100},timezone_id='America/Los_Angeles')
        self.assertIs(actual,context);self.assertFalse(owned)
        page.set_viewport_size.assert_called_once_with({'width':1440,'height':1100})
        browser.new_context.assert_not_called()

    def test_browser_check_can_settle_but_other_errors_are_held(self):
        page=MagicMock();page.title.return_value='Checking your browser...'
        self.assertTrue(wait_for_browser_check(page,types.SimpleNamespace(status=403)))
        page.wait_for_function.assert_called_once()
        page.wait_for_function.side_effect=TimeoutError('still blocked')
        self.assertFalse(wait_for_browser_check(page,types.SimpleNamespace(status=403)))
        page.reset_mock();page.title.return_value='Access denied'
        self.assertFalse(wait_for_browser_check(page,types.SimpleNamespace(status=403)))
        page.wait_for_function.assert_not_called()

    def test_each_remote_candidate_has_a_fresh_closed_session(self):
        from gam_agent.preview_capture import capture_pools
        engine=MagicMock()
        api=types.SimpleNamespace(sync_playwright=lambda:types.SimpleNamespace(start=lambda:engine))
        sessions=[];used=[]
        def launch(*args,**kwargs):
            browser=MagicMock();sessions.append(browser);return browser
        def capture(browser,*args,**kwargs):
            self.assertFalse(browser.close.called);used.append(browser)
            return {'status':'not_observed','reason':'Wrong creative rejected'}
        config={'timezone':'UTC','preview_url_pools':{'First':['https://first.example/a','https://first.example/b'],'Second':['https://second.example/a']}}
        gam=types.SimpleNamespace(preview_url=lambda url:url,asset_url='https://asset.example/image')
        with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,{'BROWSER_PROVIDER':'browserless'}),patch.dict('sys.modules',{'playwright.sync_api':api}),patch('gam_agent.browser_provider.launch_browser',launch),contextlib.redirect_stdout(io.StringIO()):
            results=capture_pools(config,1,2,tmp,gam=gam,page_capture=capture)
        self.assertEqual(len(sessions),4)  # Initial asset session, then each candidate.
        self.assertEqual(len(used),3)
        self.assertEqual(len({id(browser) for browser in used}),3)
        for browser in sessions:browser.close.assert_called_once()
        self.assertEqual([r['status'] for r in results],['not_observed','not_observed'])
        engine.stop.assert_called_once()

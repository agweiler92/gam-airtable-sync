# Cityside Campaign Chat worker

The private intake URL is configured only in the Render runtime environment, as `CAMPAIGN_SITE_URL`.

This separate background worker adds general image/GIF campaign planning, new orders and line items, creative uploads, activation and verified on-site placement previews. It does not change the existing GAM-to-Airtable reporting code or workflow. Standard, Price Priority, Sponsorship and House display bookings are supported. New advertisers require an explicit request. Video, HTML5, native and advanced targeting require additional support. General campaigns do not inherit Red Oak's rate, impression goal, order, or two-week flight.

## Deployment and secrets

Use `render.chat.yaml` and `Dockerfile.chat`. One worker, 1 CPU / 2 GB RAM, 5 GB persistent disk, Oregon, automatic deploys off. The initial deployment waits in setup mode and cannot book campaigns. Pricing must be reviewed before applying the Render plan.

After the service exists, open its Render **Environment** page:

1. Add `OPENAI_API_KEY` directly in Render. Never paste it in chat or commit it.
2. Either upload the existing GAM service-account JSON as secret file `service-account.json`, or add the entire JSON as `GAM_SERVICE_ACCOUNT_JSON` in Render. The latter is written to a temporary file with owner-only permissions, used at runtime and removed on graceful shutdown. The GAM account needs trafficking permission, not only reporting access. Secrets used by the reporting workflow cannot be retrieved from GitHub; reuse your local credential file or create a new appropriate credential.
3. The private Site service credential is `CAMPAIGN_SITE_SERVICE_TOKEN`. Configure it through the connected hosting tool after the service exists. Do not publish it or put it in browser code. Keep the Site owner-private.
4. Set `CAMPAIGN_CONFIG_JSON` in Render to a JSON configuration with `network_code`, `api_version`, `timezone`, `default_trafficker_id`, `site_inventory` and `preview_url_pools`. The checked-in `campaign-chat-config.json` is an empty example. In your private runtime configuration, `default_trafficker_id` must be the GAM trafficker user ID; each publication's `ad_unit_ids` must contain actual GAM inventory IDs. Empty arrays intentionally block publication-specific booking. The read-only command `python -m gam_agent.chat_worker --check` writes an inventory catalog under `AGENT_WORKDIR` to help identify IDs. Configure preview URL pools privately for each publication.
5. Leave `AGENT_MODE=dry-run`. Once the credentials and inventory mapping are correct, set `CAMPAIGN_WORKER_ENABLED=true` and deploy once. Confirm the chat's worker connection and a draft campaign. Dry run does not write to GAM.
6. After the controlled draft check, use `AGENT_MODE=live` to enable bookings. For the first live request, verify actual GAM settings and preview output. Screenshot previews establish appearance, not normal delivery or inventory guarantees. Future flights start on their scheduled dates.

The configured model is gpt-4.1-mini, matching the existing integration; it can be changed through `OPENAI_MODEL`. Runtime keys and billing remain separate from the ChatGPT subscription.

## State and recovery

SQLite journals, creative assets and capture manifests live under `/var/data/campaign-chat` on the persistent disk. Keep that disk and journal through redeploys. Do not delete state to retry a failed booking. A write with an uncertain provider response is held for reconciliation; known GAM IDs remain in the journal. Only pre-booking planning claims can be reclaimed automatically. Capture resumes use known GAM IDs, not a new booking.

## Checks

`python -m unittest discover -s agent_tests -q`

Tests use fake GAM responses and temporary images. No live booking, OpenAI request or email is performed. Live credential and hosted Chrome checks remain to be completed after setup. Chrome runs under Xvfb in the Docker image; no Mac needs to remain open once hosted.

## Optional Browserless screenshots

To move preview rendering off the worker, save `BROWSERLESS_API_TOKEN` directly in Render and select `BROWSER_PROVIDER=browserless`. The default remains local Chrome. `BROWSERLESS_ENDPOINT` may select a standard secure regional Browserless endpoint; it must contain no token or extra parameters. The token is encoded at runtime and connection exceptions are redacted. GAM and OpenAI credentials are never sent to Browserless. Only the preview URL and its page/creative resources are opened there.

The existing image verification, newsletter dismissal, page framing, PNG outputs, and private chat delivery are preserved. Remote captures open a fresh browser for each candidate URL and close it afterwards, rather than sharing a long session across multiple publications. Browserless service limits still apply; a slow page can exceed a trial session limit. This adapter does not automatically select proxies or additional services.

For an explicit read-only test, keep `CAMPAIGN_WORKER_ENABLED=false`, configure existing creative IDs in the private `validation` configuration, and set `CAMPAIGN_BROWSERLESS_TEST=true`. This tests the first configured preview URL for each publication and returns verified images to the existing private validation report. It performs no AI extraction and no GAM campaign writes. Completed test runs do not repeat on restart; use `BROWSERLESS_TEST_RETRY=true` only for an intentional retry. Disable test mode after completion.

Browserless captures use the managed session's default browser context, retaining its launch settings. A standard JavaScript browser check is allowed 15 seconds to settle; screenshots are still held unless the expected creative passes the image and visibility checks. For an intentional new test variant, set a new `BROWSERLESS_TEST_ID`; repeating the same completed ID does not consume another browser session. Private `validation.preview_test_urls` can select a known page from each configured URL pool.

The managed browser launches with a 1440 by 1100 desktop viewport, ad blocking disabled, and a session limit below two minutes. Set `BROWSERLESS_BROWSER_MODE=standard`, `chrome`, or `stealth` explicitly to choose the browser route; the default is standard. No proxy is enabled by this adapter. Mode changes must be tested against actual rendered creatives before production use.

To retry one publication without replacing other successful images, set `BROWSERLESS_TEST_PUBLICATION` to one configured publication name. `BROWSERLESS_TEST_ALL_PAGES=true` enables the normal randomized fallback pool instead of testing a single URL. Use a new test ID for each deliberate retry, then disable test mode when finished.

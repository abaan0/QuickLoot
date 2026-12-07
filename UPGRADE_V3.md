# QuickLoot 3.0 — staged upgrade

Target repository: `abaan0/QuickLoot`, reviewed base commit `d8aa8726a4bcddf9709a0814d8bfedcc907c01f5` (v2.3). This is an overlay, not a new repository. It contains no credentials or operational state.

## What is included

- `quickloot/runner.py`: the new production scanner, source-health metrics, scoring, watchlist checks, bounded runtime and safe delivery intent logging.
- `quickloot/sources_v3.py`: parallel source reads, bounded image downloads with allowlisted Telegram CDN hosts, Pillow validation, multi-photo support and optional OCR.
- `quickloot/intelligence_v3.py`: stricter location evidence, product/price/condition extraction, pack-aware identity and duplicate keys. Keeps the original `filtering.py` and `location.py` as a compatibility layer.
- `quickloot/storage_v3.py`: atomic, leased Redis writes, four independently updated data sections and a manifest; compresses large payloads. The v2 snapshot is left untouched.
- `quickloot/market.py`: exact normalized pack matching, price observations, target thresholds, 30-day history, comparable prices, basket optimization with explicit fees.
- `quickloot/retailers.py`: read-only Instamart MCP product search for an authorized session and an authorized normalized JSON feed adapter. No checkout/cart operations, no private endpoints.
- `quickloot/telegram_v3.py`, `quickloot/commands_v3.py`: multipart image uploads, album fallback, inline actions for individual photo/text alerts, owner-authorized Telegram commands.
- `tests/test_v3.py`: regression tests. The existing CI workflow runs these plus the original suite.
- `quickloot_v3.json`: new non-secret settings. The existing `config.json` (channels, city, PINs, freshness limit) is retained.

## 1. Install without breaking your active bot

**Keep the existing repo, configuration, scheduler, bot token, chat ID and Upstash credentials.** Do not delete `state/seen.json` or the Redis `quickloot:v2:state` key.

1. Open your existing local QuickLoot Git repository, and pull the latest `main`.
2. Extract the ZIP into the repository root, preserving hidden directories and paths. Replace only `.github/workflows/deal-alerts.yml`, `.gitignore` and `requirements.txt` when prompted. All remaining files are new. Do not create a nested `QuickLoot/QuickLoot` folder.
3. In PowerShell, from the repository root:

   ```powershell
   python -m pip install -r requirements.txt
   python -m unittest discover -s tests -v
   git status --short
   git add .github/workflows/deal-alerts.yml .gitignore requirements.txt quickloot_v3.json quickloot/runner.py quickloot/sources_v3.py quickloot/intelligence_v3.py quickloot/storage_v3.py quickloot/market.py quickloot/retailers.py quickloot/telegram_v3.py quickloot/commands_v3.py tests/test_v3.py UPGRADE_V3.md CHANGELOG_V3.md examples/authorized-price-feed.example.json
   git commit -m "feat: QuickLoot 3.0 shopping intelligence and reliability"
   git push origin main
   ```

   Review `git status` and ensure `.env`, tokens, local state, addresses, and private screenshots are not committed. If your HEAD is not the reviewed commit or your working tree already has changes, review the three replacements before overwriting them.

4. Check **Actions > QuickLoot tests**. Do not activate v3 unless the full suite passes. The normal scanner still runs v2 by default; cron-job.org does not need a new URL, access token or schedule.
5. In **Actions > QuickLoot food & grocery alerts > Run workflow**, select `dry_run` alone. This runs the v3 text-only preview against current state, without writing Redis or sending Telegram messages. Zero matches may be normal when the public sources have no fresh offers. Look for `SOURCE ...` and `SCAN_SUMMARY`. This dry run intentionally skips OCR, retailer requests and commands.
6. Check that the existing `test_alert` alone still sends the original connectivity message. This validates Telegram credentials but not multipart delivery.

## 2. Activate v3

1. Pause the cron-job.org job. Let any currently running QuickLoot workflow finish.
2. In the repo go to **Settings > Secrets and variables > Actions > Variables**. Create repository variable `QUICKLOOT_V3_ENABLED` with value `true` (lowercase). Keep `QUICKLOOT_RETAILER_ENABLED` and `QUICKLOOT_RETAILER_DATA_APPROVED` unset or false.
3. Run the workflow normally, with all three checkboxes unchecked. On the first normal v3 scan, it copies existing v2 history from Redis into a new v3 namespace. There is no separate migration required for a healthy v2.3 installation. The legacy migration input remains available solely for initial v2 Redis setup; never re-import old snapshots just because v3 errors.
4. Inspect `SOURCE`, `SCAN_SUMMARY`, and any `QUICKLOOT_ERROR`, `DELIVERY_UNCERTAIN` or `COMMAND_POLL_FAILED` log entries. If Redis has incomplete v3 state, the scanner refuses to reset it silently.
5. In your private bot chat, send `/help`, then manually run another normal workflow (or wait for the next scheduled scan after restoring cron). Expect a response from the v3 command layer. Send `/stats`, `/settings`, and `/watchlist` next. If the bot's configured delivery destination is a group/channel, set `QUICKLOOT_OWNER_CHAT_ID` as an Actions secret containing your private numeric user/chat ID. Start the bot from that account first. Commands only accept the authorized sender; notifications still go to `TELEGRAM_CHAT_ID`.
6. Resume your existing five-minute cron job. Check several consecutive workflow runs and a real qualifying photo offer. OCR may be unavailable if Tesseract cannot be installed on the runner; text scanning and photo upload still operate. Image-only offers cannot be classified without successful OCR.

The existing legacy Python entry point remains available: `python -m quickloot`. New production scanner: `python -m quickloot.runner`. Local text-only preview: `python -m quickloot.runner --dry-run`. To avoid duplicate alerts, never run the legacy scanner and v3 scanner concurrently against the same bot.

## 3. Use the new features

All amounts are in rupees. Use `|` between fields. Commands are processed on each normal scan, usually within the five-minute scheduler interval; no separate always-on worker is required. If Telegram already has a webhook configured for this bot, `getUpdates` polling may conflict; resolve that deliberately rather than deleting another integration.

### Track a product

```
/track Amul Butter 500g | 220
/track Tide Detergent 4kg | 350
/watchlist
```

Use the exact brand, variant and pack size. Equivalent units such as 0.5 kg and 500 g are normalized. A differently named variant or an ambiguous multi-pack is intentionally not matched automatically. Community-reported target hits appear in deal alerts; retailer/manual observations can generate a separate target alert. A target notification does not buy anything.

### Try a controlled comparison before connecting live providers

Choose a short label representing the same delivery area for both prices. The following example prices are artificial test values, not live quotes. Do not enter artificial values in your real history unless you intend to test with them; they will be recorded as manual observations. For real use, substitute prices you actually see in the apps.

```
/location 400614
/quote Amul Butter 500g | Zepto | 219 | in
/quote Amul Butter 500g | Instamart | 235 | in
/compare Amul Butter 500g
/history Amul Butter 500g
```

`in` / `out` mean the item is in stock / out of stock at observation time. Prices from different delivery locations, expired observations, conditional offers, unverified community reports, or out-of-stock items do not enter comparable totals. The output identifies manual versus retailer observations. No delivery fee is included in `/compare`.

`/history` uses observed prices over the last 30 days; it does not claim a market-wide all-time low. If only community reports exist, it explicitly labels them unverified. History begins with this upgrade, not invented past prices. The default comparison freshness is two hours; `/settings` shows the configured cutoff.

### Optimize a basket

```
/basket add Amul Butter 500g | 1
/basket add Rice 1kg | 2
/basket list
/fees Zepto | 25
/fees Instamart | 20
/basket plan
```

Enter actual quotes for every desired product, or connect authorized sources. Explicit fees are required for each considered store, including delivery and handling. The optimizer compares feasible one-store and split-store combinations and includes estimated fees. It never assumes missing prices or fees, and never automatically orders. Minimum order, membership, payment coupons, serviceability and final fees remain checkout checks. `/basket remove Product 500g` and `/basket clear` edit the list.

### Other commands

| Command | What it does |
|---|---|
| `/today`, `/food`, `/grocery` | Today's recorded qualifying offers |
| `/coupons`, `/search words` | Reported coupon-related offers or text matches; not verified active codes |
| `/saved`, `/save ID` | Retain a recorded offer; individual messages have Save button |
| `/feedback ID`, `/unmute` | Mute the exact offer fingerprint or clear mutes |
| `/stats`, `/settings` | Source freshness, counts, duplicates, photo/album successes and scan preferences |
| `/pause`, `/resume` | Pause alert delivery; continue scanning and processing commands |
| `/bought Product | 50`, `/savings` | Manually record and summarize actual savings you report |
| `/untrack Product 500g` | Remove a watchlist entry |
| `/location` | Display/change comparison delivery scope, not the community location policy |
| `/purge_retailer confirm` | Delete connected retailer price observations (disable polling first) |
| `/help` | Command guide |

Multi-photo albums cannot carry a normal inline keyboard using Telegram's media-group API. Their caption retains the original source and deal ID, so use `/save ID` or `/feedback ID` instead. Other alerts have View offer, Original source, Save, and Not relevant actions where applicable.

## 4. Direct retailer integrations (keep disabled until authorized)

The community monitor works without new API credentials. **Live automatic cross-retailer comparisons require real, authorized price inputs.** Do not scrape protected app APIs, bypass authentication, or copy account tokens from other clients.

### Instamart

Official documentation:
- https://mcp.swiggy.com/builders/docs/reference/instamart/search_products/
- https://mcp.swiggy.com/builders/docs/start/authenticate/
- https://mcp.swiggy.com/builders/docs/operate/data-and-compliance/
- https://mcp.swiggy.com/builders/access/

The code implements the documented `search_products` read-only tool using streamable HTTP and maps `structuredContent` product variations to price observations. It only retains exact normalized watchlist/basket matches, not the full returned catalog. Authentication, production permission, provider approval for unattended polling and retention/analytics, data protection agreements and storage region requirements must be completed **before** enabling this feature. Swiggy documents rotating, expiring OAuth tokens; this version accepts an authorized access token but does not implement an OAuth login/refresh vault. Do not treat a consumer session as permission for a background price-tracking service. Do not use a token with broader access than necessary unless approved; the MCP platform's scope is not fine-grained read-only, but QuickLoot only calls read-only search. Never share credentials in chat or commit them.

Once all requirements have been met, the approved operator supplies `SWIGGY_MCP_ACCESS_TOKEN` and a real `SWIGGY_ADDRESS_ID` as repository Actions secrets; `QUICKLOOT_RETAILER_LOCATION` must be the exact short scope used by `/location`. Use Secrets for all three, not public config. An approved token needs renewal according to the provider's lifecycle; the code fails closed on authorization errors. Search is capped to three products per 30 minutes by default and rotates through tracked/basket products. Product names and pack sizes must match; unmatched search results are not treated as observations. This means a large watchlist takes multiple polling intervals to cover. Actual limits from the provider override these settings.

### Zepto, Blinkit and other retailers

Zepto's official MCP is documented at https://github.com/zeptonow/mcp. It requires OAuth and a real account. An end-to-end Zepto adapter is not shipped because production access, response schema and automated-monitoring permission have not been verified. No official Blinkit API suitable for this workflow has been established. Do not substitute private endpoints or unofficial scraping.

The included authorized-feed adapter is a working input contract for provider-authorized data, including an approved Zepto/Blinkit integration once one exists. The feed returns the structure in `examples/authorized-price-feed.example.json`. It must return recent, explicitly in-stock/out-of-stock, location-specific prices with stable SKU identifiers. It may aggregate more than one retailer only if each permits that usage. The example is a schema illustration, not a real feed URL or real prices.

For an approved HTTPS feed, configure Actions secrets `QUICKLOOT_PRICE_FEED_URL`, optional `QUICKLOOT_PRICE_FEED_TOKEN`, and `QUICKLOOT_RETAILER_LOCATION`. The URL is operator-controlled and is not taken from Telegram messages. Use a provider/endpoint you trust. Do not use an arbitrary public URL, and do not send a token to an untrusted host.

**Only after approval for the specific integration and its data handling:** set Actions repository variables `QUICKLOOT_RETAILER_ENABLED=true` and `QUICKLOOT_RETAILER_DATA_APPROVED=true`. These are operator acknowledgements, not proof of permission. If the provider does not permit persistent price-history processing, leave direct polling disabled. Keep manual `/quote` and community monitoring working in the meantime.

## 5. Operational behavior and limits

- Redis v3 keys: `quickloot:v3:core`, `market`, `prefs`, `health`, `manifest`, and ephemeral `lock`. The previous `quickloot:v2:state` stays intact. The four data sections are written only when changed; health changes on normal scans. Large sections are compressed. A lease and compare-owner Lua write protect against concurrent v3 runners. This is not a guarantee of zero Redis traffic; bandwidth and command consumption must be observed in the actual Upstash dashboard. Lua/EVAL and MGET need live verification on your database.
- Seen IDs and duplicate hashes are bounded; history is sampled on daily/meaningful changes and limited to 3,000 historical and 500 latest records, with 90-day/30-day retention caps respectively. This is a local intelligence cache, not unlimited archival history. For lengthy high-volume tracking, use an appropriate database and provider-approved retention.
- Source health shows stale previews, not proof that the original channel is inactive. A daily all-source stale/unavailable warning is enabled. Set `health_alerts_enabled: false` in `quickloot_v3.json` if unwanted. Adaptive polling is off by default; opt in via `source_adaptive: true` after collecting useful measurements. Low-activity sources then use up to a ten-minute interval. Keep the five-minute external scheduler. The fifteen-minute freshness cutoff remains from your existing config.
- OCR is capped per scan, English only, and may misread screenshots. Text from images is labeled. Image downloads use a Telegram CDN allowlist, HTTPS, no redirects, byte and dimension limits, image verification, and optional WebP conversion. A rejected multipart photo falls back to text; a timeout/ambiguous response does not trigger a second send. Albums only include images actually exposed in the public preview. More than the configured image limit are not sent.
- The ledger persists a `pending` intent before a send. `uncertain` deliveries are not automatically retried, intentionally preferring a missed alert over a duplicate. Definite rejects may be retried once while fresh; Telegram's rate-limit retry delay is respected. This does not guarantee exactly-once delivery.
- Location inference is still based on evidence in community text/OCR. It rejects explicit conflicting outside-only restrictions and downgrades bare local-name mentions. A local report does not verify inventory at your exact PIN. Product rules remain conservative and may miss ambiguous/multi-product captions. The score is a heuristic, not verified probability or a promise of savings.
- No new public web app, always-on server, paid AI API or checkout automation is required. Retailer integrations may require additional approved infrastructure and provider access.

## 6. Rollback and troubleshooting

If v3 fails before activation, leave `QUICKLOOT_V3_ENABLED` unset/false; v2 continues. After v3 has delivered offers, the old v2 state has not received those newer delivery records. Do not blindly toggle between the two scanners. Pause cron, wait for all running jobs to finish, and allow the configured freshness window to pass after the last v3 delivery before turning v3 off, to reduce duplicate-alert risk. Then resume v2. This can miss some intervening flash deals. Before reactivating v3 after an extended rollback, reconcile the two histories or similarly allow the freshness window to pass. Never delete keys to force migration. New v3 preferences and history remain under v3 keys; v2 does not read them.

If a normal workflow errors, inspect the sanitized failure logs. Do not post secrets or raw retailer responses. `QUICKLOOT_ERROR StateStorageError` indicates a failure to read or write legacy/Redis state; ensure existing secrets and legacy initialization are healthy. `StoreError` may indicate a concurrent scan or incomplete v3 storage. `RETAILER_DISABLED` is expected only if someone enabled the retailer variable without its companion approval/location configuration; leave it off until ready. If you see `COMMAND_POLL_FAILED`, verify private bot access and absence of an existing webhook. Check `/stats` and the Actions logs for source freshness and actual `SENT` mode rather than treating workflow success as evidence of a delivered deal.

## Validation performed

The upgrade's 63-test suite was run locally with exact original v2.3 `filtering.py`, `location.py` and `state.py` restored from the reviewed source and verified against their Git blob SHA values. It includes mocked Redis/Telegram, state migration, real legacy filter/location pipeline tests, duplicate and retry handling, market calculations and provider response fixtures. A separate real Tesseract smoke test read a synthetic screenshot and extracted ₹219. The full original repository test suite, live Upstash, real Telegram multimedia delivery, external scheduler and authorized retailer endpoints have not been tested from this offline environment. Run the existing GitHub CI before enabling the production switch.

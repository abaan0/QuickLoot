# QuickLoot 2.3 | Navi Mumbai food, grocery and household alerts

QuickLoot reads recent public Telegram channel previews, filters out unrelated products, and sends relevant deals to your personal Telegram chat. This includes the 2.0 reliability upgrade and a Navi Mumbai-first location policy, not a retailer stock checker.

## Upgrade to 2.3 (source photos)

For an existing working v2.2 installation, replace the files from the 2.3 update, commit and push to `main`. No new secrets, dependencies, Redis migration or scheduler changes are required. Leave `state/seen.json` unchanged.

A matching deal now includes the first attached photo exposed by the Telegram public preview, with the normal alert as its caption (shortened safely if needed). The scanner ignores avatars, reply thumbnails and link preview images. No image-only classification or OCR is added. If no usable photo exists, or Telegram definitively rejects the photo with HTTP 400, the bot sends a normal text alert. Ambiguous network failures do not trigger immediate duplicate sends. `PHOTO_SENT` and `PHOTO_FALLBACK` are logged without credentials. `test_alert` still sends only text; use a normal scan to observe a real photo alert. Photos and reported prices are not local stock verification. Multiple-image albums are limited to the first exposed photo.

## Upgrade an existing installation to 2.2 (Redis)

Production deal history is now stored in Upstash Redis under `quickloot:v2:state`. GitHub Actions has read-only contents permission and no longer creates commits. The existing `state/seen.json` is retained as a frozen migration snapshot, not updated by production.

1. Pause the cron-job.org job; let all old scanner jobs finish. Pull current main to capture the latest state snapshot.
2. Create an Upstash Redis database at https://console.upstash.com/ on the free plan if available. Prefer a dedicated database; if reusing an existing Upstash database, the QuickLoot key is separate but credentials and quota are shared. Do not use the read-only token. Do not enable eviction for this history key. Add repository Actions secrets `UPSTASH_REDIS_REST_URL` (HTTPS REST endpoint) and `UPSTASH_REDIS_REST_TOKEN` (write-capable REST token). Never put these values in the repo or cron job.
3. Copy the update files into the existing repository, keeping `state/seen.json`, commit and push. Verify tests pass. Do not resume cron yet.
4. In Actions > QuickLoot food & grocery alerts > Run workflow, select **only** `migrate_state`. This copies the latest committed JSON history to Redis, verifies the result, and sends no alerts. `STATE_MIGRATION verified` or `already initialized` confirms success. Repeating migration never overwrites existing Redis history.
5. Run with **only** `dry_run` checked. Look for `STATE_LOADED backend=redis` and source counts. Run once normally (all boxes unchecked); look for `STATE_SAVED backend=redis`. Verify the main commit does not change as the scan completes. Then re-enable cron with its existing URL, token and five-minute schedule.

A missing key, invalid credentials, invalid data or failed write stops the scan instead of silently reverting to local history. A Telegram send followed by a failed Redis write can still lead to a repeat when the service recovers; exact-once delivery is not guaranteed. Do not run a separate local production scanner against the same Redis key concurrently: GitHub workflow concurrency serializes only GitHub jobs. If history is lost, recover a current backup before intentionally migrating the older Git snapshot.

## External scheduler (cron-job.org)

The GitHub native schedule was observed to run many hours apart. The external scheduler requests a normal workflow dispatch every five minutes. This still uses GitHub-hosted runners; it cannot guarantee a five-minute delivery time. Start with five minutes and monitor actual intervals and alert age. Do not run both schedulers.

1. Create a fine-grained GitHub personal access token at https://github.com/settings/personal-access-tokens/new. Select only `abaan0/QuickLoot` (or your own repository), expiry 30 days, repository permission **Actions: Read and write**; no extra repository permissions are needed. GitHub adds Metadata read automatically. Save it privately. This token can trigger/manage Actions for that repository, so only use a scheduler you trust and revoke it if no longer needed.
2. At https://console.cron-job.org/ create a job named `QuickLoot - 5 minute scanner`, URL `https://api.github.com/repos/abaan0/QuickLoot/actions/workflows/deal-alerts.yml/dispatches`, schedule every 5 minutes. Under Advanced select POST and add the following request headers:

| Header | Value |
| --- | --- |
| Authorization | Bearer YOUR_FINE_GRAINED_TOKEN |
| Accept | application/vnd.github+json |
| Content-Type | application/json |
| X-GitHub-Api-Version | 2026-03-10 |

Request body: `{"ref":"main"}`. GitHub defaults all workflow inputs to false. Do not put the token in the URL, GitHub source, a screenshot or chat. The scheduler stores the token in its request configuration; turn off saved responses if not needed. Enable failure notifications if available.
3. Test the job. HTTP 200 with a workflow ID means the request was accepted (older API versions may return 204). Open GitHub Actions to verify an actual `workflow_dispatch` run succeeded. A successful scheduler request alone does not prove a successful scan.
4. Enable the job and check at least 3 consecutive executions, then check again after a day. Look for `SCAN_START`, each source count, `source_errors=0`, and `SENT ... age_seconds=...` for new offers. Aim for typical scan gaps around 5 minutes and alert age under 5–10 minutes; 15 minutes is the maximum age at send initiation. If dispatches queue for hours or public previews remain stale, move production scanning to an always-on worker rather than increasing expiry. Renew or revoke the access token before/after expiry as appropriate.

## Fresh installation

Create a public repo (standard hosted Actions are generally free for public repos), copy the project, and include `state/seen.json` from the original installation or create it with `{"version":1,"initialized":false,"seen":{},"sent_hashes":{}}`. Add `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` to Settings > Secrets and variables > Actions. Start the bot chat first. Configure Redis secrets and run the migration step described above, then run the scanner once. The first normal scan initializes an empty migrated state without sending historical posts. Use the external scheduler setup above.

## Settings

`config.json` controls channels, preferred city, maximum post age (0.25 hours = 15 minutes), maximum alerts per scan, and identical-text duplicate suppression window (24 hours). The scanner prioritizes newest posts, skips missing or implausible timestamps, retries transient source fetch failures once, scans channels concurrently, and records age in logs and notifications. Identical text can still collide across retailers if the retailer is not included in the message. A new post can qualify again after the duplicate window.

Categories: food/snacks, groceries, household consumables, and food-order coupons. Appliances, electronics, clothing, etc. remain excluded. Card payment offers for eligible products are no longer blocked just because a credit or debit card is mentioned. Location matching remains approximate; an offer link is unverified and local availability may differ.

## Navi Mumbai-first location policy (2.1)

- `preferred_city`: `Navi Mumbai` enables the new location filter. Other values retain the previous city filter.
- `preferred_pincodes`: starter list of 13 **regional** PIN codes, not your personal PIN. Add/remove public area PINs as needed. A PIN outside this list is skipped in strict mode; the list is not exhaustive. Do not put a personal address in the public repository.
- `strict_location`: `true` skips posts that report only other-city availability or nonmatching PINs, even if they say "check yours". This deliberately trades some potentially useful alerts for higher relevance. Explicit local exclusions are always blocked.
- `allow_unknown_location`: `true` sends matching product deals with no location evidence and broad Mumbai-region reports, clearly labeled unverified. Set `false` to require local or nationwide evidence; this may miss deals posted without location details.
- Local reports rank first, then nationwide, then broad Mumbai and unknown. Within each rank the newest posts come first. The 15-minute freshness limit, product filter, duplicate state and scheduler remain unchanged. `SKIP_LOCATION` and `location_blocked` appear in scan logs. A local mention is not actual stock verification. Location evidence is text-only and heuristic; screenshots without readable captions cannot be classified.

### Sources

The two existing channels remain configured. Three additional public preview feeds are enabled on trial because their visible posts include food/grocery promotions:

| Channel | Focus |
| --- | --- |
| [DealzTrendz](https://t.me/s/dealztrendz) | Existing mixed flash deals |
| [GrowDealz](https://t.me/s/growdealzlootoffers) | Existing mixed deals |
| [SwiggyLoots](https://t.me/s/swiggyLoots) | Quick commerce, snacks, food delivery |
| [FoodJunction](https://t.me/s/FoodJunction) | Food/grocery coupons across several retailers |
| [JioMart Loots](https://t.me/s/jiomart_loots) | Grocery and JioMart offers |

These previews were inspected for relevant content, not measured for real-time freshness or local stock. They can contain old or unrelated deals. The filter rejects explicitly expired markers (including common ❌Over❌ markers), irrelevant products and stale timestamps. Review the first production dry-run logs to ensure all five previews are reachable from the GitHub runner; remove a failing source from `config.json` if it is persistently inaccessible. New sources do not require separate credentials. No verified dedicated Navi Mumbai-only source was identified. Cross-channel deduplication still uses normalized exact text and will not catch every rewritten repost.

## Local tests / dry run (Windows)

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
python -m quickloot --dry-run
```

For actual sends, create a private `.env` from `.env.example` or use the GitHub secrets. Do not commit your actual `.env`. If your Telegram token has previously been exposed, revoke and replace it before running.

## Known limitations and next steps

- External dispatch does not eliminate GitHub runner queues. Verify intervals before declaring latency fixed. It is not a live Telegram listener.
- Public preview pages can be cached, incomplete or unavailable. Only the latest visible page is read; no catch-up pagination or image OCR is included. Posts without timestamps or readable captions will not be sent.
- No live retailer stock, price or PIN-code verification. No X integration, commands, dashboard, AI or discount scoring in this release.
- Production state is saved in Redis after each successful send and at the end of a normal scan. There are no runtime Git commits. A failed Redis write or a runner crash after a successful Telegram send can still cause a duplicate; ambiguous Telegram delivery failures can also lead to repeats. Local development defaults to JSON; keep local changes to the frozen migration snapshot out of commits.
- Do not share the repository PAT, bot token, chat ID or session credentials. The cron scheduler only needs its limited GitHub PAT, not Telegram credentials.

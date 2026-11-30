# QuickLoot 2.0 | Fast food, grocery and household alerts

QuickLoot reads recent public Telegram channel previews, filters out unrelated products, and sends relevant deals to your personal Telegram chat. This is a reliability upgrade of the original Python project, not a retailer stock checker.

## Upgrade an existing installation

1. Clone or pull the latest `main` branch. Copy the upgrade files into the repository root, replacing matching files. **Keep `state/seen.json` and your GitHub Actions secrets.** The upgrade archive intentionally excludes the state file.
2. Commit and push the update to `main`. The old native cron schedule is removed in `deal-alerts.yml`; the manual workflow remains available. A separate test workflow runs on source changes.
3. In Actions > QuickLoot food & grocery alerts > Run workflow, tick `test_alert` and verify Telegram delivery. Next run with only `dry_run` ticked to verify both sources; this does not write state or send notifications. Zero fresh deals is a valid result. Then activate the external scheduler below.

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

Request body: `{"ref":"main"}`. GitHub defaults both workflow inputs to false. Do not put the token in the URL, GitHub source, a screenshot or chat. The scheduler stores the token in its request configuration; turn off saved responses if not needed. Enable failure notifications if available.
3. Test the job. HTTP 200 with a workflow ID means the request was accepted (older API versions may return 204). Open GitHub Actions to verify an actual `workflow_dispatch` run succeeded. A successful scheduler request alone does not prove a successful scan.
4. Enable the job and check at least 3 consecutive executions, then check again after a day. Look for `SCAN_START`, both source counts, `source_errors=0`, and `SENT ... age_seconds=...` for new offers. Aim for typical scan gaps around 5 minutes and alert age under 5–10 minutes; 15 minutes is the maximum age at send initiation. If dispatches queue for hours or public previews remain stale, move production scanning to an always-on worker rather than increasing expiry. Renew or revoke the access token before/after expiry as appropriate.

## Fresh installation

Create a public repo (standard hosted Actions are generally free for public repos), copy the project, and include `state/seen.json` from the original installation or create it with `{"version":1,"initialized":false,"seen":{},"sent_hashes":{}}`. Add `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` to Settings > Secrets and variables > Actions. Start the bot chat first. The first normal scan initializes the state without sending historical posts. Use the external scheduler setup above.

## Settings

`config.json` controls channels, preferred city, maximum post age (0.25 hours = 15 minutes), maximum alerts per scan, and identical-text duplicate suppression window (24 hours). The scanner prioritizes newest posts, skips missing or implausible timestamps, retries transient source fetch failures once, scans channels concurrently, and records age in logs and notifications. Identical text can still collide across retailers if the retailer is not included in the message. A new post can qualify again after the duplicate window.

Categories: food/snacks, groceries, household consumables, and food-order coupons. Appliances, electronics, clothing, etc. remain excluded. Card payment offers for eligible products are no longer blocked just because a credit or debit card is mentioned. City matching remains approximate; an offer link is unverified and local availability may differ.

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
- State is saved atomically after each successful send and pushed at the end of the workflow. A runner crash or failed Git push after a send can still cause a duplicate; ambiguous Telegram delivery failures can also lead to repeats. Persistent database/outbox is a future improvement.
- Do not share the repository PAT, bot token, chat ID or session credentials. The cron scheduler only needs its limited GitHub PAT, not Telegram credentials.

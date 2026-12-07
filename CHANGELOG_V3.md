# QuickLoot v3.0 — shopping intelligence (staged release)

## New
- Watchlists, threshold notifications, historical price observations and normalized pack-aware product comparisons.
- Fee-aware basket optimization over available comparable observations.
- Private owner-authorized Telegram commands and save/mute feedback, without a separate always-on server.
- Read-only Instamart MCP adapter and normalized authorized feed contract (disabled pending access and approval).
- Source health metrics, heuristic scoring, optional adaptive polling and bounded stale-source warnings.
- Multipart photo upload, exposed albums and optional bounded Tesseract OCR.

## Changed
- Stronger local evidence checks, conflict rejection, conservative product/price extraction and structured duplicate fingerprints.
- Early seen-ID filtering; separate, compressed v3 Redis state sections; atomic lease-checked writes; history retention limits.
- Persistent pre-send delivery intent and conservative uncertain-delivery handling, with rate-limit delay support.
- Optional rollout switch; original v2 workflow path remains default. Existing configuration, scheduler, bot credentials, state snapshot and original tests are retained.

## Known limitations
- Public Telegram previews are still a source; stale or inaccessible previews cannot be repaired by polling faster.
- Retailer access, OAuth session lifecycle, approved data processing and actual multi-retailer integration are not live-verified. No automatic checkout or fake live prices.
- Historical comparisons require reliable price observations at matching locations and pack sizes; fees and coupons must be checked at checkout.
- OCR/image delivery may fail; image-only offers and edited posts can be missed. The original test suite and production checks must pass before v3 is activated.

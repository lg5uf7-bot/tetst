# Weekly Data-Quality & Operations Review — Week Ending 2026-12-14

## Quarantine & Rejection Patterns (2,000-Company Wave)
- `inactive_company_dead_domain`: 211
- `missing_or_invalid_domain`: 126
- `website_unreachable_or_blocked_or_empty_spa_shell`: 109
- `acquired_company_unreachable_domain`: 90
- `acquired_cross_domain_redirect`: 39
- `cross_domain_redirect`: 25

## Engineering Fixes Validated This Week
- Stopped wasteful Context.dev fallback calls on HTTP 404 and dead-DNS (code=0) URLs in sources/web_fetcher.py, lifting 500->2000 throughput from ~39/min to 170-269/min.
- Fixed R2Uploader.put_and_verify readback SHA-256 check to verify wire-byte integrity plus canonical payload checksum.
- Added TelegramReviewer.process_retry_queue for durable replay after rate-limit or credential outages.

## Open Operational Action Items
- [ ] Provision Cloudflare R2 bucket & credentials (R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, R2_BUCKET) in GitHub Actions secrets.
- [ ] Provision Telegram bot credentials (TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID) and drain _telegram_retry_queue.
- [ ] Provision keyed search API or strict <=0.5 req/s search queue before exceeding 500 companies/day with Exa enrichment.
- [ ] Apply sql/v5_quality_quarantine_schema.sql to isolated Supabase staging schema for 7-day shadow soak.

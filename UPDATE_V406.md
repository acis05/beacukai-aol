# v4.0.6 — Smart Sync & Auto Master Recovery
- Missing item: GET item/detail.do by no, validate returned code, read base unit/category; persist recovered masters in the same transaction as movements.
- Skip detail requests outside the selected period when list response provides a parseable transDate. Otherwise read detail as before.
- Failed detail/mapping is recorded; other transactions and batches continue. Warning status is not success. Retry warning jobs from the beginning (idempotent upsert); no automatic deletion of stale movements. Reconcile warnings before using reports.
- Ordinary notes without BC prefix or pipe are no longer classified as malformed BC.
- Existing seven report filters, schema and manual BC priority retained. No new Railway variables.
- Incremental lastUpdate, parallel fetching, automatic deletion and item-adjustment direction mapping are not implemented pending verified API behavior. API date filter fallback can still scan all pages. Warning summaries retain existing limit of 30 issues per batch.
- Back up database, replace source, deploy, then start a fresh sync or retry previous failed job. Test on actual Accurate database before relying on reports.

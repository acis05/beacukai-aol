# v4.0.9 Reporting Correction
- Reports 1–2 retain any nonblank BC field requirement. Report dates are transaction dates.
- Reports 3–7 include all locally synced movements and classified master items, including zero balances and no BC. Report 3 uses BB/BP; report 4 uses FG.
- BC parser accepts partial three-field pipe format (e.g. ` | 000123 | `); valid header is fallback for invalid detail notes. Manual BC remains protected.
- Delivery order uses same base-unit conversion as receipt when base unit matches master. Actual API payload and cost semantics need validation.
- No schema change. Back up database, deploy, sync master and re-sync full relevant transaction history including delivery orders. Review sync issues. Missing historical transactions and unsupported adjustment mapping remain limitations. Live Accurate/PostgreSQL not tested.

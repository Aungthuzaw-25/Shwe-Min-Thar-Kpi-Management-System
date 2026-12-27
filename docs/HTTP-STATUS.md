# HTTP Status Codes — Shwe Min Thar KPI

| Code | Meaning here | User message |
|---|---|---|
| 200/201/202 | OK / created / upload queued | success toast |
| 400 | Validation (bad file, period, values) | plain reason EN/MY |
| 401 | Session expired | "Session expired. Sign in again." |
| 403 | No permission | "You do not have permission…" |
| 404 | Not found (incl. hidden SA records) | "Not found." |
| 409 | Conflict / stale preview / duplicate assignment | plain reason + next step |
| 413 | File too large | size limit named |
| 415 | Wrong file type | accepted types named |
| 422 | Malformed input shape | field named |
| 429 | Rate limit | "Too many requests. Wait and retry." |
| 500 | Server error | exception TYPE only, no internals |
| 503 | Storage/service unavailable | "Storage unavailable. Try later." |

Rules: never 500 for user input; never 403 for missing record (404);
never leak existence of hidden records; frontend shows real detail.

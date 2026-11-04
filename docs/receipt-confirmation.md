# Quota-independent application receipts

Implemented 2026-11-04 after inspecting a missed Cisco confirmation through read-only Gmail IMAP. The Cisco template uses entity-encoded plain text and thanks the applicant for taking the first step by applying, without a role or requisition ID.

Found jobs now use a deterministic confirmation path with no Groq calls. Inbox search uses company/job ID instead of broad role-only matches. MIME plain-text entities are decoded, Gmail-added DKIM results are parsed from the first mx.google.com Authentication-Results header, and the supported explicit receipt wording includes this template.

Generic receipts still require one worker-counted company job in the seven-day peer window. Existing explicit submission-date + first-party posting checks remain. For a LinkedIn posting without a submission date, a narrower fallback requires a .com company-brand sender domain, aligned Gmail DKIM-pass proof, and receipt time within 15 minutes before / 24 hours after job creation. Lookalike domains, unsigned/third-party-only DKIM, multiple tracked roles and older receipts remain unconfirmed. No role or job ID is invented. Companies not meeting these narrow rules remain Found rather than being guessed Applied.

The database admits receipt-only work during an AI cooldown, filters out Applied jobs in that mode, and leaves AI-dependent tracking paused. Gmail/credential failures still respect account backoff. A matched receipt ends Found pagination; Applied date uses explicit submission time, otherwise the source receipt date. Confirmation time remains the time Zoin verified it. Existing ignored-receipt corrections, owner checks, leases and deduplication remain enforced.

Migration quota_independent_receipts adds receipt_only_run, updates the capability-protected worker and requeues recent Found jobs without deleting any data. Deploy the backend and migration together; the previous backend must not be left processing receipt-only claims with its former AI fallback.

Verification: 99 backend tests, rollback-only database regression tests for prior atomic-save/RLS rules plus receipt-only cooldown admission, owner context, event recording and source dates. A read-only live inbox test matched the original Cisco receipt without a model call; message flags were preserved with BODY.PEEK. No email was sent. Frontend code is unchanged.

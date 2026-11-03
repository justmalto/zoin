# Coordinated updates and match saving

Implemented 2026-11-02 on the pre-Agent application. No Agent features or provider/model changes are introduced.

## Mail retries

The worker preserves AI Retry-After, waits at least 15 minutes for background retries, and sends the delay to its fenced finish RPC. A private shared mail-AI cooldown and account retry_not_before survive server restarts. The due query and every claim (manual, saved-job, scheduled) honor the pause. Older backend versions receive a safe default pause. Scheduled pending confirmations must also be at least 15 minutes past their previous attempt. Successful page cursors can be checkpointed even if a later page fails, so completed pages are not repeatedly classified. Only safe error codes and timestamps are persisted. Manual requests during cooldown return HTTP 429 with Retry-After. Settings show the account pause deadline.

Provider quota is external: this stops wasteful retries but cannot refill Groq capacity. Interactive generation still has its existing free-tier limiter and may receive a provider cooldown. No paid fallback or automatic upgrade exists.

## Browser refresh

One owner-scoped Supabase channel listens to public.account_updates. Its row contains only user_id, a monotonic revision and updated_at. Private triggers increment it in the same transaction as application, resume, recommendation and sync changes. Browser writes and anonymous reads are revoked; owner SELECT is protected by RLS. The revision table alone is in the Realtime publication. Debounced notifications refresh current-account resources without clearing their loaded content. Subscription/reconnection refreshes missed changes, and cleanup removes old-account listeners. Existing focus refresh remains a fallback. There is no new dashboard polling timer. Read-only job views update while in-progress edits remain intact.

## Save generated matches

Saved-resume previews receive a Fernet-encrypted token with a one-hour lifetime, binding owner, selected resume, content hash, JD hash and validated analysis. A purpose-derived key separates preview tokens from mailbox ciphertext; tokens and inputs must never be logged. A job save carrying that token uses a single security-invoker RPC to write job fields and store the match in one transaction. Existing owner policies and input locks remain in force. Invalid, expired or changed-input previews fail without partial job writes. The UI preserves fields and offers discarding the preview so a normal save remains possible. No second model call is required for saving a valid preview.

Temporary file previews still never enter persistent storage implicitly. Choosing Save permanently changes the saved-resume identity/hash and requires a fresh match. Generation on an already saved, read-only job continues to store directly through its existing endpoint.

## Release and checks

Apply 20261102180448_coordinated_sync_and_matching.sql before backend/frontend deployment. It is additive and compatible with the prior backend. No records or credentials are deleted. Roll back application containers if necessary; retain the additive schema and migration history.

93 backend tests and 37 frontend tests passed, with lint/build. Rollback-only database tests exercised atomic create/edit failure, owner isolation, notification restrictions, cooldown admission, 15-minute pending-job selection and cursor preservation; all synthetic rows rolled back. The rendered local fixture generated a preview, saved its score with the job and retained the score after a page reload (simulated account/AI/storage; real backend signing/save routes). Fresh authenticated production WebSocket delivery and real-mail classification must be distinguished from these controlled checks. Supabase advisors report no new public-table access warning; the private deny-all cooldown table intentionally has no client policy. Existing capability-RPC and Auth advisory warnings were already present.

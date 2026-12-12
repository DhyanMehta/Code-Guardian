# Protected Pinecone Starter acceptance

Run only after a separate authorization for the disposable index, credentials
and synthetic traffic. The first Bandit pilot does not use Pinecone.

1. Check the actual account's Starter plan, permitted region, available index
   slot, namespace limits, storage, read/write allowances and rate limits in
   the dashboard. Record whether a new index is within the free allowance.
   Stop if the plan, headroom or environment separation cannot be confirmed.
   [Limits](https://docs.pinecone.io/reference/api/database-limits)
2. Use one disposable dense serverless index with dimension 384 and Euclidean
   distance, using externally supplied vectors. Disable integrated inference.
   Keep the HTTPS index origin and short-lived project credential in the
   operator environment. Use a separate, migrated disposable PostgreSQL
   database for authoritative `StandardsRevision` records.
3. Use the three passages and four queries from
   `test_golden_retrieval_with_local_embeddings` in
   `backend/tests/test_pinecone_standards.py`. Record the local
   `all-MiniLM-L6-v2` artifact digest and produce embeddings with that artifact.
   Stage the three passages via `StandardsRepository.stage` and activate them
   with `activate(..., expected_active=None)`. Use `PineconeIndex` with the
   authorized index origin and `PineconeStandardsStore` with the local embedding
   function, `StandardsRepository.load_ready`, and the fixture cutoff of `1.1`.
   If fetch visibility lags, wait within a bounded interval and rerun the same
   activation. The active pointer must stay unchanged until verification passes.
4. Check that the function length, naming, and documentation probes rank their
   expected passages first and the unrelated probe is rejected. Record scores
   and compare their scale and order with the local golden fixture. Confirm
   citation text and filename come from PostgreSQL. Load all three policy
   passages through `load_policy_passages` with no remote query.
5. Stage a different policy under a second synthetic installation. Attempt to
   load the first installation's version using the second installation's ID
   and verify rejection before a remote call. Activate a new revision under
   the first installation and verify its old version still reads and cites the
   prior text. Rebuild the old version with `reindex` from PostgreSQL and
   verify stable IDs, citations and active pointer.
6. Use local transport injection for deterministic timeout and HTTP 429
   cases and verify failed activation keeps the prior pointer. Use dashboard
   telemetry for actual limits. If a natural rate-limit response occurs,
   stop and record the sanitized outcome. Keep hosted quota exhaustion
   BLOCKED if it cannot be exercised safely within the free allowance.
7. Record IDs or counts, source-version digests, score order and outcomes.
   Keep secrets, repository input, and customer standards out of the run.
   Delete the disposable index and database through authorized controls and
   revoke the temporary credential after collecting evidence.

The local contract can be verified first with the activated `backend/venv` and
disposable PostgreSQL.

```text
python -B -m pytest backend/tests/test_pinecone_standards.py -p no:cacheprovider
```

Set `CODEGUARDIAN_TEST_POSTGRES=1` and `CODEGUARDIAN_TEST_RUNTIME=1` for this
check. Hosted acceptance requires evidence from the actual index. The local
fixture cutoff is not a production default.

# Twitter stages 8–17

The roadmap in `docs/main-spec.md` names the features and reversals. The stage tickets define
decisions the roadmap leaves open, including API paths, status codes, and ordering.

| Stage | Contract and persistence decisions |
| --- | --- |
| 8 · Likes | A like is a unique message and account pair. Public counts are immediate. The ledger saves old likes so Stage 9 can check retirement. |
| 9 · Bookmarks | Like storage is dropped. The old routes return 410. Bookmarks are private, ordered by save time and message ID, and cascade with message deletion. The Stage 8 reference recognizes the dropped table during rolling deployment. |
| 10 · Replies | Replies are first-class messages. A parent lists direct replies only. A Stage 10 hard delete makes direct replies roots. |
| 11 · Soft delete | A deleted parent is a tombstone with preserved replies. Deleted leaves retain the existing public 404 behavior. Public listings and bookmarks omit tombstones. |
| 12 · Edit history | The service clock sets a five-minute inclusive window. History is author-only. A transactional trigger captures the previous body on edits, including older replicas' writes during rollout, and removes history when the message is deleted. |
| 13 · Search | Public word and exact hashtag search uses independent GIN indexes. The cursor binds to the normalized filters and next links retain those filters. |
| 14 · ULIDs | Message and parent IDs become ULIDs. Existing integer GET links redirect to their canonical URLs. Writes and nested routes accept integer aliases. Earlier ledger checks resolve those redirects without prescribing an encoding algorithm. |
| 15 · Private likes | A fresh relation stores new likes, independent of bookmarks. The message author alone can see the count. |
| 16 · Blocks | Either direction of a block hides the other account's messages for signed-in viewers. Unblocking one side leaves a reverse block in force. Follow edges, bookmarks, and likes survive a block. |
| 17 · Ranked feed | Standalone posts rank before replies, with time and ID ordering within each tier. The chronological toggle maintains the previous behavior and accepts pre-rollout cursors. |

The load profiles inherit the Stage 6 scale and use 300 requests per second. Stages 8–17 each
include four behavior mutants. For stages that change visibility, mutants exercise failure
modes such as overblocking or incomplete restoration after an unblock.

## Docker evidence

The Stage 8–9 reference run starts from the seeded Stage 7 checkpoint. Stage 8 passed its
252 clean-stack and 1,433 persistence checks with 7.95 ms load p95. Stage 9 passed its
252 clean-stack and 1,449 persistence checks with 7.98 ms load p95. Both load tests reported
zero request errors and zero lost acknowledged posts. Three repeats per stage agreed, and
all eight mutants failed their named tests.

Run directories are ignored by Git. The reference reports are written under `runs/rn-s89-ref`
and `runs/rn-s1017-ref`. Pack validation writes its repeat and mutant results to
`runs/vp-s89/validate` and `runs/vp-s1017/validate`.

Local PostgreSQL smoke checks exercised the live migrations through Stage 17, including
legacy aliases and cursors, private counts, mutual visibility, and ranked paging.

Stage 18 uses a durable PostgreSQL delivery queue polled by the replicas' background workers.
Ordinary accounts use delivery rows, with pull fallback until a job completes. Large accounts
remain pull-only. A follow-time message ceiling keeps existing posts visible to new followers.
The seeded celebrity graph generates 200,001 inbound edges without discarding the previous graph.
A local PostgreSQL smoke pass checked delivery, deduplication, and follow changes. The full-scale
Docker seed and load run is separate from the Stage 10–17 run.

## Thread persistence and Stage 14 load follow-up

The original Stage 11–17 run failed the same thread record because it compared a live
reply page with an exact one-element list. Stage 10 load had added replies to the recorded
parent. The grader now finds the recorded reply and parent across pages while retaining
exact list assertions for fixed snapshots.

The Stage 14 production replay reproduced the 502s. The original search query selected
a chronological index scan and recomputed the full-text expression while scanning
unrelated rows. Active searches held connections for tens of seconds. Replica logs
recorded connection pool timeouts, and Nginx logged that it had no live upstreams.
The fixed search materializes matching IDs before ordering and joins parent and author
data only for the selected page. The fixed plan used the existing text GIN index.

The fixed Stage 14 replay from the same Stage 13 checkpoint found the recorded reply
with its canonical parent. At 300 requests per second, load p95 was 9.72 ms with zero
request errors and zero lost writes. The replay rollout recorded zero errors across
345 requests. Diagnostics are in `runs/rn-diag-s14` and `runs/rn-verify-s14`.

## Stage 11–17 Docker revalidation

The lifecycle from the seeded Stage 10 checkpoint passed Stages 11–15. All 28 mutants
were caught. Stage 16 and 17 initially failed the exact Stage 15 like-count check
because the reaction workload added likes to its ledger fixture. The reaction sample
now excludes harness ledger accounts.

The follow-up from the seeded Stage 14 checkpoint passed Stages 16 and 17, including
three agreeing clean-stack runs, all persistence checks and 300 rps load with no errors
or lost writes. Stage 15's follow-up passed persistence, rollout and load but recorded
one clean-stack login 502. Its two clean-stack reruns passed. The initial run also
recorded one clean-stack signup 502 in Stage 17, absent in the follow-up. These
isolated 502s leave both aggregate validation reports red.

Reports are in `runs/vp-s1117-fixed/validate` and `runs/vp-s1517-ledger/validate`.

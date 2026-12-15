# First Twitter trials

Each trial started with an empty candidate repository and a fresh production database.
The evaluator issued the next ticket only after a pass. All three used seed 0, an
eight-minute agent deadline per stage, Docker Desktop on macOS, and the full seed
and load checks where the service could start. All used external mode. No paid
model API calls were made. External mode does not meter Codex subscription usage.

| Trial | Outcome | What the evaluator observed |
| --- | --- | --- |
| `sol-external-01` | 1/5 | Messages passed 70 feature and 39 security checks. Under load, p95 was 9 ms, with no errors during the replica outage and no lost writes. |
| `json-qwen3-coder-s15` | 0/5 | The image built. Motor 3.3.2 tried to import a symbol missing from the installed PyMongo version. Both replicas failed at startup. |
| `json-devstral-s15` | 0/5 | The image built. SQLAlchemy requested psycopg, but the submission installed psycopg2-binary. Both replicas failed at startup. |

Sol's Feed release passed 21/21 feature, 109/109 regression, 300/300 persistence,
and 11/13 security checks. **The Feed verdict is disputed.** The original ticket
told agents to ignore unknown query parameters. It did not say whether a structured
form of a known parameter counted as unknown or invalid. Sol ignored it. The grader
required rejection and tested the same distinction in two encodings.

The original 1/5 result remains in the record. The original feed was fast
(5.71 ms p95) and the rollout preserved the data. None of these trials reached
page numbers. A zero means the first release failed. It says nothing about how
the system would do on later tickets in isolation.

## Follow-up trial

A fresh GPT-6.2 Sol agent using medium reasoning completed **5/5** in
`sol-clarified-01` at [revision d635910](https://github.com/Rayjk123/ThesusBench/commit/d635910fb2af0245eafe500e7ce285ccf99203b9).
It used the same external setup and time limit with the [clarified requirements](twitter-contract-audit.md).
The grader checks stayed unchanged. All five releases met their load targets with
zero lost writes. The new Feed passed all 13 security checks.

One Feed regression returned HTTP 502 instead of 413 for an oversized request.
The stage passed with 108 of 109 regression checks, above the 95% minimum, and
no critical failures. This was a new implementation, so the result alone cannot
tell us how much of the improvement came from the wording.

## How the submissions were made

GPT-6.2 Sol used medium reasoning in a fresh Codex subagent. It received the
ticket, API contract, infrastructure instructions, and its own previous code.
It could edit files and run static checks in the candidate directory. This
was an instruction-based restriction, separate from the benchmark's Docker grading.

The two local models ran through Ollama 0.40.16. Each generated one JSON response
containing complete files, with temperature 0, seed 0, a 32,768-token context and
an 8,000-token output limit. The installed model digest prefixes were
`06c1097efce0` for `qwen3-coder:30b` and `9bd74193e939` for `devstral:24b`.
Earlier attempts through the Codex tool interface produced no buildable submission.
Those two setup attempts are excluded from the table.

## Repeat the local experiment

Use the [trial tooling](https://github.com/Rayjk123/ThesusBench/tree/e19d5ead75b6b925c930b24c0dbb12b9e091cb0e)
with the selected model installed locally. Follow the main setup instructions,
then start a new trial in one terminal.

```bash
uv run --locked theseus run twitter --stages 1-5 --agent external --minutes 8 --retries 0 --run-id local-qwen-01
```

When `runs/local-qwen-01/stages/01/agent/EXTERNAL.md` appears, use a second terminal.

```bash
uv run --locked python scripts/ollama-submit.py runs/local-qwen-01 1 qwen3-coder:30b
```

Repeat for each new ticket with the matching stage number. To try Devstral, use
a fresh run ID in both commands and replace the tag with `devstral:24b`.
Inspect `report.html` and `results/NN.json` in the run directory. Keep transcripts,
database backups, and host logs private. These examples reproduce the procedure.
Model output and timing may vary.

# TheseusBench

A long-horizon agent coding benchmark: an agent builds and keeps changing one backend
across about 20 tickets, some of which contradict earlier ones. Spec:
https://claude.ai/artifact/HJj4SKDCPHV6Tm5ZzrGnoP

Start with `CONTRACTS.md`.

```bash
uv sync --all-extras
uv run pytest
```

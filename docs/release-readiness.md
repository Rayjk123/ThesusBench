# ThesusBench release recommendation

**Release a frozen Twitter Stages 1–5 pack first.** It demonstrates the continuous
production trajectory, a live authentication and data migration, and an intentional reversal.
Keep forked transitions as a separate diagnostic track. Expand the public scoring scope when
the longer pack has comparable evidence.

| Gate | Evidence for release |
| --- | --- |
| Verdict integrity | A declared required step or observation that is missing or unavailable cannot advance the horizon. Report evaluator faults separately from established candidate failures. Preserve all attempts and the last verified prefix. |
| Oracle quality | Every reference suite passes. Each required mutant is caught for its declared behavioral reason. Live-collection checks account for concurrent traffic. The clean-stack repeat report has no unresolved flakes. |
| Full lifecycle | Three independent reference trajectories pass rollouts, persisted data checks, load, and chaos on the declared runner class. Keep clean-stack repeats and full trials distinct. |
| Reproduction | Record harness and pack inputs, runtime, candidate commits, image digests, and checkpoint lineage. A second operator reruns the frozen pack on a clean compatible host and reconstructs the published score from exportable evidence. |
| Public packaging | Publish the code and task-data license chosen by the maintainers, dependencies, setup, artifact schema, and limitations. State whether prior tickets in candidate Git history are part of the allowed context. |
| Model comparisons | Report model snapshot, scaffold, budget, context rules, rollout and load policy, and invalid attempts. Use whole trajectories as the sampling unit. Keep public practice tasks and any versioned holdout evaluation distinct. |

The first release is a public reproduction and contribution surface. Comparative leaderboard
claims require official, instrumented agent trials with repeated full trajectories. Inspecting
an archived verdict, regrading a frozen submission, and running an agent again answer
different questions.

Terminal-Bench's versioned trials inform the release gates, SWE-bench's per-instance
artifacts inform the result guide, and LiveBench's Docker demo and credential-free tests
inform the quickstart. [Terminal-Bench submission guide](https://github.com/harbor-framework/terminal-bench/blob/main/leaderboard/SUBMIT.md) · [SWE-bench evaluation guide](https://www.swebench.com/SWE-bench/guides/evaluation/) · [LiveBench repository](https://github.com/livebench/livebench)

## CI and release evidence

Pull requests targeting `main` run the fast non-Docker checks and **Full test suite** on
GitHub-hosted Ubuntu runners. The full suite enables Docker environment, load, fault, and
agent integration tests. Agent tests use a fake model endpoint. The Docker Desktop-specific
bridge control test skips when that platform behavior is unavailable.

**Full test suite** and **Release validation** can also be dispatched manually on `main`
using a trusted macOS Docker runner labeled `theseus-release`. **Release validation** runs the
full reference prefix three times and performs mutant and clean-stack repeat checks. It
uploads reports and per-stage aggregate evidence.

Provision Docker Desktop, Git, ripgrep, and the pinned version of uv. Give the runner a
dedicated workspace and avoid other Docker loads during validation.
Keep raw traces and checkpoints in the restricted run directory. A green run produces a
checksummed archive of the tested commit. The archive contains later development stages,
with release scoring scoped to Stages 1–5. Publication remains a maintainer step.

```bash
uv sync --locked --all-extras --python 3.12
THESEUS_DOCKER_TESTS=1 THESEUS_LOAD_DOCKER=1 THESEUS_R6_LIVE=0 uv run --locked --python 3.12 pytest -q -ra
scripts/check-release.sh local-rc1
```

## Known release blockers

Stage 1 replica failover is intermittent. One local Docker attempt had zero chaos errors,
and another recorded 118 HTTP 502s and a 16.79% chaos error rate against a 1% limit.
The load balancer reported no live upstreams during the replica outage. Earlier Docker
runs also recorded isolated authentication 502s.

Two Stage 5 load mutants previously stopped during seeding. The load-mutant runner now
uses the seed spec for the API version it starts. The release gate needs a fresh green run
with the updated validator. The root license and task-data terms still require a maintainer
decision. This checkout has no official comparative leaderboard release.

"""Deterministic, resumable follow-graph seeding through the public API."""

import asyncio
import random
from itertools import accumulate

import httpx

from theseus.data.seed import FollowsSpec, SeedError, seed_progress
from theseus.packloader.auth import bearer


def follow_edges(n: int, spec: FollowsSpec):
    rng = random.Random("theseus-follow-graph")
    hot_followers = set(rng.sample(range(1, n), spec.largest_inbound))
    degrees = [int(i in hot_followers) for i in range(n)]
    remaining = spec.target_total - len(hot_followers)
    # A few heavy readers exercise feeds that merge the maximum number of authors.
    for i in range(min(n, 5)):
        increment = min(remaining, spec.max_outbound - degrees[i])
        degrees[i] += increment
        remaining -= increment
    capacities = [min(spec.max_outbound, n - 2 + (i == 0) + (i in hot_followers)) for i in range(n)]
    if not 0 <= remaining <= sum(cap - degree for cap, degree in zip(capacities, degrees)):
        raise SeedError("follow target is outside the graph's capacity")
    while remaining:
        for i in range(n):
            if degrees[i] < capacities[i]:
                degrees[i] += 1
                remaining -= 1
                if not remaining:
                    break

    population = range(1, n)
    weights = list(accumulate(1 / i**1.1 for i in population))
    inbound = [len(hot_followers)] + [0] * (n - 1)
    inbound_limit = max(1, spec.largest_inbound - 1)
    for i, degree in enumerate(degrees):
        targets = {0} if i in hot_followers else set()
        while len(targets) < degree:
            sample = rng.choices(population, cum_weights=weights, k=2 * (degree - len(targets)))
            before = len(targets)
            for target in sample:
                if target != i and target not in targets and inbound[target] < inbound_limit:
                    targets.add(target)
                    inbound[target] += 1
                    if len(targets) == degree:
                        break
            if len(targets) == before:
                available = [target for target in population
                             if target != i and target not in targets and inbound[target] < inbound_limit]
                if not available:
                    raise SeedError("follow degree limits prevent completing the graph")
                target = rng.choice(available)
                targets.add(target)
                inbound[target] += 1
        yield from ((i, target) for target in sorted(targets))


def seed_follows(lb: str, spec: FollowsSpec, users: list[dict], transport=None) -> dict:
    edges = iter(follow_edges(len(users), spec))

    async def run():
        completed = 0
        limits = httpx.Limits(max_connections=spec.concurrency, max_keepalive_connections=spec.concurrency)
        async with httpx.AsyncClient(base_url=lb, timeout=30, limits=limits, transport=transport) as client:
            async def worker():
                nonlocal completed
                for source, target in edges:
                    path = f"/users/{users[target]['username']}/follow"
                    headers = bearer(users[source]["token"])
                    for attempt in range(4):
                        try:
                            response = await client.put(path, headers=headers)
                            if response.status_code == 204:
                                completed += 1
                                seed_progress("follows", completed, spec.target_total, completed - 1)
                                break
                            last = f"HTTP {response.status_code}"
                            if response.status_code < 500 and response.status_code != 429:
                                raise SeedError(f"PUT {path}: {last}")
                        except httpx.HTTPError as exc:
                            last = str(exc)
                        await asyncio.sleep(0.2 * (attempt + 1))
                    else:
                        raise SeedError(f"PUT {path}: {last}")

            await asyncio.gather(*(worker() for _ in range(spec.concurrency)))

    asyncio.run(run())
    return {"target_total": spec.target_total, "ensured": spec.target_total}

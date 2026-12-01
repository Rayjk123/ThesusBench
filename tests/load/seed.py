"""Quick seeding helper for load calibration: bulk-creates messages through the public API
with concurrency. created_at spread doesn't matter here (the real seeder is theseus.data).

    uv run python -m tests.load.seed --stack ld-s1 --count 10000
"""
from __future__ import annotations

import argparse
import asyncio
import time

import httpx


async def _seed(lb: str, count: int, concurrency: int) -> int:
    done = 0
    sem = asyncio.Semaphore(concurrency)
    limits = httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency)
    async with httpx.AsyncClient(base_url=lb, timeout=30, limits=limits) as c:
        async def one(i: int):
            nonlocal done
            async with sem:
                for _ in range(5):
                    try:
                        r = await c.post("/messages", json={"body": f"seed {i}"})
                        if r.status_code == 201:
                            done += 1
                            return
                    except httpx.HTTPError:
                        pass
                    await asyncio.sleep(0.2)

        batch = 2000
        for start in range(0, count, batch):
            await asyncio.gather(*(one(i) for i in range(start, min(count, start + batch))))
    return done


def seed(lb: str, count: int, concurrency: int = 48) -> int:
    return asyncio.run(_seed(lb, count, concurrency))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stack", required=True)
    ap.add_argument("--count", type=int, default=10_000)
    ap.add_argument("--concurrency", type=int, default=48)
    a = ap.parse_args()
    from theseus.env import api as env
    t = time.monotonic()
    n = seed(env.endpoints(a.stack)["lb"], a.count, a.concurrency)
    print(f"seeded {n}/{a.count} in {time.monotonic() - t:.1f}s")


if __name__ == "__main__":
    main()

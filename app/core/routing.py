import random
from dataclasses import dataclass

from fastapi import HTTPException


@dataclass
class Candidate:
    adapter: object
    cost: float
    latency: float
    weight: int


def priority(candidates):
    return candidates


def cost(candidates):
    return sorted(candidates, key=lambda c: c.cost)


def latency(candidates):
    return sorted(candidates, key=lambda c: c.latency)


def weighted(candidates):
    # Exponential races sample a weighted permutation without replacement.
    return sorted(candidates, key=lambda c: random.expovariate(c.weight))


STRATEGIES = {"priority": priority, "cost": cost, "latency": latency, "weighted": weighted}


async def select_route(state, team_id, input_tokens, output_tokens):
    rows = await state.repo.routing_policy(team_id)
    if not rows:
        return state.route
    strategy = rows[0].strategy
    latencies = await state.repo.recent_latencies(team_id) if strategy == "latency" else {}
    adapters = {(a.name, getattr(a, "model", "")): a for a in state.route}
    candidates = []
    for row in rows:
        adapter = adapters.get((row.provider, row.model))
        if adapter is not None:
            ip, op = state.settings.price(row.provider, row.model)
            candidates.append(
                Candidate(
                    adapter,
                    input_tokens * ip + output_tokens * op,
                    latencies.get((row.provider, row.model), float("inf")),
                    row.weight,
                )
            )
    if not candidates:
        raise HTTPException(503, "No configured provider matches the team routing policy")
    return [c.adapter for c in STRATEGIES[strategy](candidates)]

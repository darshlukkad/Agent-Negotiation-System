"""Runs the negotiation pipeline while reporting each live step."""

from typing import Any, Callable

from .agent_spawner import AgentSpawner
from .orchestrator import Orchestrator
from .prompt_analyzer import PromptAnalyzer
from .solver import Solver


AGENT_DETAILS = {
    "cost": ("Cost Agent", "Finds the most cost-efficient option."),
    "security": ("Security Agent", "Prioritizes security and hard security limits."),
    "performance": ("Performance Agent", "Optimizes speed and performance."),
}


def run_demo(
    prompt: str,
    on_progress: Callable[[dict[str, Any]], None],
) -> dict[str, Any]:
    """Run a deterministic negotiation and emit serializable progress events."""
    context = PromptAnalyzer().analyze(prompt)
    if not context.options:
        raise ValueError(
            "I couldn't find comparable options. Include options like "
            "'AWS ($800/mo, security 8/10, performance 9/10)'."
        )

    on_progress({
        "type": "analysis",
        "domain": context.domain,
        "goals": context.optimization_goals,
        "constraints": context.constraints,
        "options": [
            {
                "name": option.name,
                "cost": option.cost,
                "security": option.security,
                "performance": option.performance,
            }
            for option in context.options
        ],
    })

    agents = AgentSpawner().spawn_agents(context)
    if not agents:
        raise ValueError("No suitable agents were identified for this prompt.")
    on_progress({
        "type": "agents_spawned",
        "items": [
            {
                "type": agent.agent_type,
                "name": AGENT_DETAILS[agent.agent_type][0],
                "goal": AGENT_DETAILS[agent.agent_type][1],
                "weight": agent.priority_weight,
            }
            for agent in agents
        ],
    })

    options = [
        {
            "name": option.name,
            "cost": option.cost,
            "security": option.security,
            "performance": option.performance,
            **option.attributes,
        }
        for option in context.options
    ]
    negotiation = Orchestrator(max_rounds=3).run_negotiation(
        agents,
        options,
        on_progress=on_progress,
    )
    solution = Solver().solve(context, negotiation)
    evaluated = {
        option.name: option
        for option in context.options
    }
    ranking = []
    for result in solution.all_options_evaluated:
        source = evaluated[result["name"]]
        ranking.append({
            "name": result["name"],
            "cost": source.cost,
            "security": source.security,
            "performance": source.performance,
            "score": round(result.get("aggregate_score", 0), 1),
            "meets_constraints": result.get("meets_constraints", True),
            "scores": result.get("scores", {}),
        })
    ranking.sort(key=lambda item: (item["meets_constraints"], item["score"]), reverse=True)

    final = {
        "type": "complete",
        "recommendation": solution.recommendation,
        "confidence": solution.confidence,
        "constraint_status": solution.constraint_status,
        "summary": solution.negotiation_summary,
        "ranking": ranking,
        "rounds": negotiation.total_rounds,
        "agents": len(agents),
    }
    on_progress(final)
    return final

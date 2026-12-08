"""Runs the AI negotiation pipeline while reporting each live step."""

from typing import Any, Callable

from .agent_spawner import AgentSpawner
from .ai_negotiator import AINegotiator
from .prompt_analyzer import PromptAnalyzer


AGENT_DETAILS = {
    "cost": ("Cost Agent", "Finds the most cost-efficient option."),
    "security": ("Security Agent", "Prioritizes security and hard security limits."),
    "performance": ("Performance Agent", "Optimizes speed and performance."),
}


def run_demo(
    prompt: str,
    on_progress: Callable[[dict[str, Any]], None],
    negotiator: AINegotiator | None = None,
) -> dict[str, Any]:
    """Run role-based AI negotiations and emit serializable progress events."""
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
    result = (negotiator or AINegotiator()).negotiate(
        prompt=prompt,
        context=context,
        agents=agents,
        options=options,
        on_progress=on_progress,
    )
    final = {
        "type": "complete",
        "recommendation": result["recommendation"],
        "confidence": result["agreement"],
        "constraint_status": (
            "All hard constraints satisfied"
            if result["recommendation"] != "No valid option"
            else "CONSTRAINT VIOLATION: No options meet all hard constraints"
        ),
        "summary": result["summary"],
        "ranking": result["ranking"],
        "rounds": result["rounds"],
        "agents": len(agents),
    }
    on_progress(final)
    return final

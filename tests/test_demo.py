import unittest
from types import SimpleNamespace
from unittest.mock import patch

from src.agent_spawner import AgentSpawner
from src.demo import run_demo
from src.prompt_analyzer import PromptAnalyzer


class DemoPipelineTests(unittest.TestCase):
    def test_strict_cost_and_security_constraints_are_respected(self):
        prompt = (
            "Choose a cloud deployment balancing cost, security, and performance: "
            "AWS ($1,000/mo, security 9/10, performance 10/10), "
            "Azure ($999/mo, security 8/10, performance 8/10). "
            "Hard constraints: security of at least 8/10 and cost under $1,000/month."
        )
        events = []

        result = run_demo(prompt, events.append)

        self.assertEqual(result["recommendation"], "Azure")
        self.assertTrue(result["ranking"][0]["meets_constraints"])
        self.assertFalse(result["ranking"][1]["meets_constraints"])
        self.assertGreaterEqual(result["rounds"], 1)
        self.assertLessEqual(result["rounds"], 3)
        self.assertEqual(events[0]["type"], "analysis")
        self.assertEqual(events[1]["type"], "agents_spawned")
        self.assertEqual(events[-1]["type"], "complete")

    def test_agents_follow_prompt_objectives(self):
        context = PromptAnalyzer().analyze(
            "Choose the cheapest option: AWS ($800/mo, security 7/10, performance 9/10)"
        )

        agents = AgentSpawner().spawn_agents(context)

        self.assertEqual([agent.agent_type for agent in agents], ["cost"])

    def test_parenthesized_objectives_and_constraints_are_preserved(self):
        context = PromptAnalyzer().analyze(
            "Choose a cloud provider (minimize cost, maximize security, "
            "maximize performance; hard constraint: security >= 8/10): "
            "AWS ($800/mo, security 7/10, performance 9/10)"
        )

        agents = AgentSpawner().spawn_agents(context)

        self.assertEqual(
            [agent.agent_type for agent in agents],
            ["cost", "security", "performance"],
        )
        self.assertEqual(context.constraints["security"]["min"], 8)

    def test_uppercase_under_keeps_cost_limit_exclusive(self):
        context = PromptAnalyzer().analyze(
            "Choose an option with cost UNDER $1,000: "
            "AWS ($1,000/mo, security 8/10, performance 8/10)"
        )

        self.assertTrue(context.constraints["cost"]["max_exclusive"])

    def test_ranking_uses_unrounded_scores(self):
        prompt = (
            "Choose between options balancing cost: "
            "Option A ($800/mo, security 8/10, performance 8/10), "
            "Option B ($700/mo, security 8/10, performance 8/10)"
        )
        solution = SimpleNamespace(
            recommendation="Option B",
            confidence=0.9,
            constraint_status="All constraints satisfied",
            negotiation_summary="Completed.",
            all_options_evaluated=[
                {"name": "Option A", "aggregate_score": 8.40, "meets_constraints": True},
                {"name": "Option B", "aggregate_score": 8.43, "meets_constraints": True},
            ],
        )

        with patch("src.demo.Solver.solve", return_value=solution):
            result = run_demo(prompt, lambda _: None)

        self.assertEqual(result["ranking"][0]["name"], "Option B")
        self.assertEqual(result["ranking"][0]["score"], 8.43)

    def test_unparseable_options_are_reported_instead_of_invented(self):
        context = PromptAnalyzer().analyze("What is the best cloud provider?")
        self.assertEqual(context.options, [])

        with self.assertRaisesRegex(ValueError, "couldn't find comparable options"):
            run_demo("What is the best cloud provider?", lambda _: None)


if __name__ == "__main__":
    unittest.main()

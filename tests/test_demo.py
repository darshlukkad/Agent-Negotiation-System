import json
import os
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

from src.agent_spawner import AgentSpawner
from src.ai_negotiator import (
    AINegotiator,
    AINegotiationError,
    AIConfigurationError,
    ai_configuration_status,
)
from src.demo import run_demo
from src.prompt_analyzer import PromptAnalyzer
from web_app import DemoHandler


class FakeGroqClient:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.requests = []
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=self.create_completion)
        )

    def create_completion(self, **request):
        self.requests.append(request)
        content = json.dumps(next(self.replies))
        return SimpleNamespace(
            choices=[
                SimpleNamespace(message=SimpleNamespace(content=content))
            ]
        )


def agent_reply(option, reasoning=None):
    return {
        "preferred_option": option,
        "reasoning": reasoning or f"{option} is a balanced choice for my objective.",
        "challenge": "The other proposals should explain their trade-offs.",
        "compromise": "I will reconsider after reviewing the other agents' evidence.",
    }


class DemoPipelineTests(unittest.TestCase):
    def test_ai_agents_negotiate_and_constraints_filter_choices(self):
        prompt = (
            "Choose a cloud deployment balancing cost, security, and performance: "
            "AWS ($1,000/mo, security 9/10, performance 10/10), "
            "Azure ($999/mo, security 8/10, performance 8/10). "
            "Hard constraints: security of at least 8/10 and cost under $1,000/month."
        )
        events = []
        client = FakeGroqClient([agent_reply("Azure") for _ in range(3)])

        result = run_demo(
            prompt,
            events.append,
            negotiator=AINegotiator(client=client),
        )

        self.assertEqual(result["recommendation"], "Azure")
        self.assertTrue(result["ranking"][0]["meets_constraints"])
        self.assertFalse(result["ranking"][1]["meets_constraints"])
        self.assertEqual(result["ranking"][0]["votes"], 3)
        self.assertEqual(result["rounds"], 1)
        self.assertEqual(len(client.requests), 3)
        first_request = client.requests[0]
        self.assertEqual(first_request["reasoning_effort"], "low")
        self.assertEqual(first_request["max_completion_tokens"], 2000)
        self.assertEqual(
            first_request["response_format"]["type"],
            "json_schema",
        )
        self.assertTrue(
            first_request["response_format"]["json_schema"]["strict"]
        )
        first_agent_input = json.loads(client.requests[0]["messages"][1]["content"])
        self.assertEqual(first_agent_input["eligible_option_names"], ["Azure"])
        self.assertEqual(events[0]["type"], "analysis")
        self.assertEqual(events[1]["type"], "agents_spawned")
        self.assertEqual(
            [event["type"] for event in events if event["type"] == "agent_turn"],
            ["agent_turn", "agent_turn", "agent_turn"],
        )
        self.assertEqual(events[-1]["type"], "complete")

    def test_agents_follow_prompt_objectives(self):
        context = PromptAnalyzer().analyze(
            "Choose the cheapest option: AWS ($800/mo, security 7/10, performance 9/10)"
        )

        agents = AgentSpawner().spawn_agents(context)

        self.assertEqual([agent.agent_type for agent in agents], ["cost"])

    def test_agents_reconsider_proposals_after_hearing_other_agents(self):
        prompt = (
            "Choose a cloud deployment balancing cost, security, and performance: "
            "AWS ($800/mo, security 8/10, performance 9/10), "
            "Azure ($750/mo, security 9/10, performance 8/10), "
            "GCP ($900/mo, security 9/10, performance 9/10)"
        )
        client = FakeGroqClient([
            agent_reply("AWS"),
            agent_reply("Azure"),
            agent_reply("GCP"),
            agent_reply("Azure", "After reviewing the other agents, Azure is the best balance."),
            agent_reply("Azure"),
            agent_reply("Azure"),
        ])
        events = []

        result = run_demo(
            prompt,
            events.append,
            negotiator=AINegotiator(client=client),
        )

        second_round_first_agent = json.loads(client.requests[3]["messages"][1]["content"])
        second_round_second_agent = json.loads(client.requests[4]["messages"][1]["content"])
        self.assertEqual(result["recommendation"], "Azure")
        self.assertEqual(result["rounds"], 2)
        self.assertEqual(len(second_round_first_agent["previous_round_agent_views"]), 3)
        self.assertEqual(
            [
                turn["agent"]
                for turn in second_round_first_agent["previous_round_agent_views"]
            ],
            ["cost", "security", "performance"],
        )
        self.assertEqual(len(second_round_second_agent["proposals_already_made_this_round"]), 1)
        self.assertTrue(any(event["type"] == "consensus" and event["reached"] for event in events))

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

    def test_tied_agents_are_arbitrated_by_ai_not_aggregate_scores(self):
        prompt = (
            "Choose between AWS, Azure, and GCP balancing cost, security, and performance: "
            "AWS ($800/mo, security 8/10, performance 8/10), "
            "Azure ($800/mo, security 8/10, performance 8/10), "
            "GCP ($800/mo, security 8/10, performance 8/10)"
        )
        context = PromptAnalyzer().analyze(prompt)
        agents = AgentSpawner().spawn_agents(context)
        options = [
            {
                "name": item.name,
                "cost": item.cost,
                "security": item.security,
                "performance": item.performance,
            }
            for item in context.options
        ]
        client = FakeGroqClient([
            agent_reply("AWS"),
            agent_reply("Azure"),
            agent_reply("GCP"),
            {
                "preferred_option": "Azure",
                "reasoning": "Azure best balances the final agent arguments.",
            },
        ])
        events = []

        result = AINegotiator(client=client).negotiate(
            prompt,
            context,
            agents,
            options,
            events.append,
            max_rounds=1,
        )

        self.assertEqual(result["recommendation"], "Azure")
        self.assertEqual(result["ranking"][0]["votes"], 1)
        self.assertEqual(client.requests[-1]["messages"][0]["role"], "system")
        self.assertIn("arbitration", [event["type"] for event in events])

    def test_no_valid_options_do_not_call_ai(self):
        prompt = (
            "Choose a cloud deployment balancing cost, security, and performance: "
            "AWS ($1,000/mo, security 8/10, performance 8/10). "
            "Constraints: cost under $1,000/month."
        )
        context = PromptAnalyzer().analyze(prompt)
        agents = AgentSpawner().spawn_agents(context)
        client = FakeGroqClient([])
        options = [
            {
                "name": item.name,
                "cost": item.cost,
                "security": item.security,
                "performance": item.performance,
            }
            for item in context.options
        ]

        result = AINegotiator(client=client).negotiate(
            prompt, context, agents, options, lambda _: None
        )

        self.assertEqual(result["recommendation"], "No valid option")
        self.assertEqual(client.requests, [])

    def test_invalid_ai_recommendation_is_rejected(self):
        prompt = (
            "Choose a cloud deployment balancing cost, security, and performance: "
            "AWS ($800/mo, security 8/10, performance 8/10)"
        )
        context = PromptAnalyzer().analyze(prompt)
        agents = AgentSpawner().spawn_agents(context)
        options = [
            {
                "name": item.name,
                "cost": item.cost,
                "security": item.security,
                "performance": item.performance,
            }
            for item in context.options
        ]
        client = FakeGroqClient([agent_reply("Not an option")])

        with self.assertRaisesRegex(AINegotiationError, "outside the eligible list"):
            AINegotiator(client=client).negotiate(
                prompt, context, agents, options, lambda _: None
            )

    def test_rate_limit_errors_explain_quota_and_request_limit_cases(self):
        quota_error = SimpleNamespace(
            body={"error": {"code": "insufficient_quota"}}
        )
        request_limit_error = SimpleNamespace(
            body={"error": {"code": "rate_limit_exceeded"}}
        )

        self.assertIn("billing, credits", AINegotiator._rate_limit_message(quota_error))
        self.assertIn("Wait and retry", AINegotiator._rate_limit_message(request_limit_error))

    def test_api_error_detail_is_actionable_and_redacts_keys(self):
        error = SimpleNamespace(
            body={
                "error": {
                    "message": "Invalid credential gsk_test_secret",
                    "code": "invalid_request",
                }
            }
        )

        detail = AINegotiator._api_error_detail(error)

        self.assertIn("Invalid credential [redacted key]", detail)
        self.assertIn("invalid_request", detail)
        self.assertNotIn("gsk_test_secret", detail)

    def test_groq_configuration_uses_api_key_and_endpoint(self):
        with patch.dict(
            os.environ,
            {"GROQ_API_KEY": "test-groq-key", "GROQ_MODEL": "test-model"},
            clear=True,
        ), patch("openai.OpenAI") as openai_client:
            client = AINegotiator._create_client()
            self.assertIs(client, openai_client.return_value)
            openai_client.assert_called_once_with(
                api_key="test-groq-key",
                base_url="https://api.groq.com/openai/v1",
                timeout=60.0,
                max_retries=1,
            )
            self.assertEqual(
                ai_configuration_status(),
                {"configured": True, "model": "test-model"},
            )

    def test_groq_configuration_defaults_to_supported_model(self):
        with patch.dict(
            os.environ, {"GROQ_API_KEY": "test-groq-key"}, clear=True
        ), patch("dotenv.load_dotenv"):
            self.assertEqual(
                ai_configuration_status(),
                {"configured": True, "model": "openai/gpt-oss-20b"},
            )

    def test_groq_configuration_requires_api_key(self):
        with patch.dict(os.environ, {}, clear=True), patch("dotenv.load_dotenv"):
            with self.assertRaisesRegex(AIConfigurationError, "GROQ_API_KEY"):
                AINegotiator._create_client()

    def test_missing_openai_client_dependency_is_a_configuration_error(self):
        with patch.dict(sys.modules, {"openai": None}):
            with self.assertRaisesRegex(AIConfigurationError, "dependencies are missing"):
                AINegotiator(client=object(), model="test-model")._complete(
                    "system",
                    "user",
                    schema_name="test",
                    response_schema={},
                )

    def test_unparseable_options_are_reported_instead_of_invented(self):
        context = PromptAnalyzer().analyze("What is the best cloud provider?")
        self.assertEqual(context.options, [])

        with self.assertRaisesRegex(ValueError, "couldn't find comparable options"):
            run_demo("What is the best cloud provider?", lambda _: None)


class DemoHandlerRequestTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), DemoHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.origin = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def _post(self, headers):
        request = Request(
            f"{self.origin}/api/negotiate",
            data=b'{"prompt":"test prompt"}',
            headers=headers,
            method="POST",
        )
        try:
            with urlopen(request, timeout=2) as response:
                return response.status, response.read()
        except HTTPError as error:
            try:
                return error.code, error.read()
            finally:
                error.close()

    def test_rejects_cross_origin_negotiation_without_running_pipeline(self):
        with patch("web_app.run_demo") as run_demo_mock:
            status, body = self._post({
                "Origin": "https://attacker.example",
                "Content-Type": "application/json",
            })

        self.assertEqual(status, 403)
        self.assertIn(b"Cross-origin requests", body)
        run_demo_mock.assert_not_called()

    def test_rejects_missing_origin_and_non_json_content_type(self):
        with patch("web_app.run_demo") as run_demo_mock:
            missing_origin_status, _ = self._post({
                "Content-Type": "application/json",
            })
            content_type_status, body = self._post({
                "Origin": self.origin,
                "Content-Type": "text/plain",
            })

        self.assertEqual(missing_origin_status, 403)
        self.assertEqual(content_type_status, 415)
        self.assertIn(b"application/json", body)
        run_demo_mock.assert_not_called()

    def test_accepts_same_origin_json_negotiation(self):
        def emit_complete(prompt, emit):
            self.assertEqual(prompt, "test prompt")
            emit({"type": "complete"})

        with patch(
            "web_app.run_demo",
            side_effect=emit_complete,
        ) as run_demo_mock:
            status, body = self._post({
                "Origin": self.origin,
                "Content-Type": "application/json",
            })

        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"type": "complete"})
        self.assertEqual(run_demo_mock.call_args.args[0], "test prompt")


if __name__ == "__main__":
    unittest.main()

import io
import json
import unittest
import urllib.error
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import orchestration


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.credential = MagicMock()
        self.credential.get_token.return_value.token = "token"
        self.endpoint = "https://example.services.ai.azure.com/api/projects/demo"

    def response(self, route, probabilities=None):
        probabilities = probabilities or {name: 0.1 for name in orchestration.ROUTES}
        return io.BytesIO(json.dumps({
            "answers": {
                "specialist": {"type": "choice", "choice": route},
                **{name: {"type": "noul", "noul": value} for name, value in probabilities.items()},
            }
        }).encode())

    def test_choice_request_and_specialist_routing(self):
        with patch("orchestration.urllib.request.urlopen", return_value=self.response("voos")) as send:
            route = orchestration.select_route("Quero planejar um voo", self.endpoint, "decision", self.credential)
        request = send.call_args.args[0]
        payload = json.loads(request.data)
        self.assertEqual(route, "voos")
        self.assertEqual(request.full_url, "https://example.services.ai.azure.com/providers/microsoft/v1/systemone")
        self.assertEqual(payload["model"], "decision")
        self.assertEqual(payload["questions"]["specialist"]["type"], "choice")
        self.assertEqual(set(payload["questions"]["specialist"]["criteria"]), {
            "voos", "carros", "hoteis", "servicos_adicionais", "servico_ao_consumidor",
        })
        self.assertIn("servico_ao_consumidor", payload["questions"]["specialist"]["instructions"])
        self.credential.get_token.assert_called_once_with(orchestration.TOKEN_SCOPE)

    def test_each_travel_route_is_a_valid_choice(self):
        for route in ("voos", "carros", "hoteis", "servicos_adicionais", "servico_ao_consumidor"):
            with self.subTest(route=route), patch("orchestration.urllib.request.urlopen", return_value=self.response(route)):
                self.assertEqual(orchestration.select_route("Olá", self.endpoint, "decision", self.credential), route)

    def test_multiple_independent_probabilities_select_multiple_routes(self):
        values = {name: 0.1 for name in orchestration.ROUTES}
        values.update(voos=0.9, hoteis=0.7)
        with patch("orchestration.urllib.request.urlopen", return_value=self.response("voos", values)):
            decision = orchestration.select_routes("Voo e hotel", self.endpoint, "decision", self.credential)
        self.assertEqual(decision["selected"], ["voos", "hoteis"])
        self.assertEqual(decision["probabilities"], values)

    def test_primary_is_included_and_invalid_probability_fails(self):
        values = {name: 0.1 for name in orchestration.ROUTES}
        with patch("orchestration.urllib.request.urlopen", return_value=self.response("servico_ao_consumidor", values)):
            self.assertEqual(orchestration.select_routes("Olá", self.endpoint, "decision", self.credential)["selected"], ["servico_ao_consumidor"])
        values["voos"] = 1.1
        with patch("orchestration.urllib.request.urlopen", return_value=self.response("voos", values)):
            with self.assertRaises(orchestration.DecisionError):
                orchestration.select_routes("Olá", self.endpoint, "decision", self.credential)

    def test_invalid_decisions_fail(self):
        for data in (b"not json", b"{}", b'{"answers":{"specialist":{"type":"choice","choice":"unknown"}}}'):
            with self.subTest(data=data), patch("orchestration.urllib.request.urlopen", return_value=io.BytesIO(data)):
                with self.assertRaises(orchestration.DecisionError):
                    orchestration.select_route("test", self.endpoint, "decision", self.credential)

    def test_http_and_authentication_failures_propagate(self):
        error = urllib.error.HTTPError("https://example", 403, "Forbidden", {}, None)
        with patch("orchestration.urllib.request.urlopen", side_effect=error):
            with self.assertRaisesRegex(orchestration.DecisionError, "403"):
                orchestration.select_route("test", self.endpoint, "decision", self.credential)
        error.close()
        self.credential.get_token.side_effect = RuntimeError("authentication failed")
        with self.assertRaisesRegex(RuntimeError, "authentication failed"):
            orchestration.select_route("test", self.endpoint, "decision", self.credential)

    def test_empty_input_is_rejected(self):
        with self.assertRaises(ValueError):
            orchestration.select_route("  ", self.endpoint, "decision", self.credential)
        self.credential.get_token.assert_not_called()


class WorkflowTests(unittest.TestCase):
    @patch.dict("os.environ", {"FOUNDRY_PROJECT_ENDPOINT": "https://example/api/projects/demo", "CHAT_MODEL_DEPLOYMENT": "chat"})
    @patch("orchestration.AIProjectClient")
    @patch("orchestration.select_routes")
    @patch("orchestration.DefaultAzureCredential")
    def test_selected_agent_is_used(self, credential, select, project):
        chat = project.return_value.__enter__.return_value.get_openai_client.return_value.__enter__.return_value
        chat.responses.create.return_value = SimpleNamespace(status="completed", output_text='{"answer":"Como posso ajudar?","recommendations":[]}')
        for route in ("voos", "carros", "hoteis", "servicos_adicionais", "servico_ao_consumidor"):
            with self.subTest(route=route):
                select.return_value = {"primary": route, "selected": [route], "probabilities": {}}
                result = orchestration.run_workflow("Planejar viagem")
                self.assertEqual(result, f"Selected agent: {route}\n\nComo posso ajudar?")
                self.assertTrue(chat.responses.create.call_args.kwargs["instructions"].startswith(orchestration.INSTRUCTIONS[route]))
                self.assertEqual(chat.responses.create.call_args.kwargs["model"], "chat")

    @patch.dict("os.environ", {"FOUNDRY_PROJECT_ENDPOINT": "https://example/api/projects/demo"})
    @patch("orchestration.AIProjectClient")
    @patch("orchestration.select_routes", return_value={"selected": ["servico_ao_consumidor"]})
    @patch("orchestration.DefaultAzureCredential")
    def test_incomplete_specialist_response_fails(self, credential, select, project):
        chat = project.return_value.__enter__.return_value.get_openai_client.return_value.__enter__.return_value
        chat.responses.create.return_value = SimpleNamespace(status="incomplete", output_text="partial")
        with self.assertRaisesRegex(RuntimeError, "incomplete"):
            orchestration.run_workflow("Hello")

    @patch.dict("os.environ", {"FOUNDRY_PROJECT_ENDPOINT": "https://example/api/projects/demo"})
    @patch("orchestration.AIProjectClient")
    @patch("orchestration.select_routes", side_effect=orchestration.DecisionError("unavailable"))
    @patch("orchestration.DefaultAzureCredential")
    def test_decision_failure_does_not_invoke_specialist(self, credential, select, project):
        with self.assertRaisesRegex(orchestration.DecisionError, "unavailable"):
            orchestration.run_workflow("Test this")
        project.assert_not_called()

    @patch.dict("os.environ", {"FOUNDRY_PROJECT_ENDPOINT": "https://example/api/projects/demo"})
    @patch("orchestration.AIProjectClient")
    @patch("orchestration.select_routes", return_value={"selected": ["voos", "hoteis"], "probabilities": {"voos": 0.8, "hoteis": 0.7}})
    @patch("orchestration.DefaultAzureCredential")
    def test_multiple_agents_and_recommendations(self, credential, select, project):
        chat = project.return_value.__enter__.return_value.get_openai_client.return_value.__enter__.return_value
        chat.responses.create.side_effect = [
            SimpleNamespace(status="completed", output_text='{"answer":"Voo","recommendations":["Voo direto"]}'),
            SimpleNamespace(status="completed", output_text='{"answer":"Hotel","recommendations":["Hotel central"]}'),
        ]
        result = orchestration.run_workflow_details("Voo e hotel")
        self.assertEqual([item["route"] for item in result["responses"]], ["voos", "hoteis"])
        self.assertEqual(result["responses"][1]["recommendations"], ["Hotel central"])
        self.assertEqual(chat.responses.create.call_count, 2)

    @patch.dict("os.environ", {"FOUNDRY_PROJECT_ENDPOINT": "https://example/api/projects/demo"})
    @patch("orchestration.AIProjectClient")
    @patch("orchestration.select_routes", return_value={"selected": ["voos"]})
    @patch("orchestration.DefaultAzureCredential")
    def test_invalid_specialist_json_fails(self, credential, select, project):
        chat = project.return_value.__enter__.return_value.get_openai_client.return_value.__enter__.return_value
        chat.responses.create.return_value = SimpleNamespace(status="completed", output_text='{"answer":"Olá","recommendations":"invalid"}')
        with self.assertRaisesRegex(RuntimeError, "invalid response"):
            orchestration.run_workflow_details("Voo")


if __name__ == "__main__":
    unittest.main()

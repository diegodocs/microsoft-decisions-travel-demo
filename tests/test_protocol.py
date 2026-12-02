import unittest
from unittest.mock import patch

from starlette.testclient import TestClient

import main


class ResponsesProtocolTests(unittest.TestCase):
    def test_request_reaches_workflow_and_returns_response(self):
        with patch("main.run_workflow", return_value="Selected agent: voos\n\nQual é o destino?") as workflow:
            with TestClient(main.app) as client:
                response = client.post(
                    "/responses",
                    json={"input": "Quero planejar um voo", "stream": False},
                )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["status"], "completed")
        self.assertIn("Selected agent: voos", str(body["output"]))
        workflow.assert_called_once_with("Quero planejar um voo")


if __name__ == "__main__":
    unittest.main()

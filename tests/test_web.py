import os
import smtplib
import tempfile
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import certifi
import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from starlette.testclient import TestClient

import accounts
import web


class WebTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        test_database = os.environ.get("ROTA_TEST_DATABASE_URL", "")
        if test_database:
            schema = f"rota_test_{uuid.uuid4().hex}"
            with psycopg.connect(test_database, sslmode="verify-full", sslrootcert=certifi.where()) as conn:
                conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            self.addCleanup(self.drop_test_schema, test_database, schema)
            test_database = make_conninfo(test_database, options=f"-c search_path={schema}")
        self.env = patch.dict(os.environ, {
            "JWT_SECRET": "test-key-not-for-production-32-bytes",
            "ROTA_DB_PATH": os.path.join(self.directory.name, "test.sqlite3"),
            "ROTA_DATABASE_URL": test_database,
            "ROTA_TRUST_CONTAINER_APPS_PROXY": "",
        })
        self.env.start()
        self.client = TestClient(web.app)
        self.client.__enter__()
        self.mail = patch("accounts.send_code")
        self.send_code = self.mail.start()

    @staticmethod
    def drop_test_schema(test_database, schema):
        with psycopg.connect(test_database, sslmode="verify-full", sslrootcert=certifi.where()) as conn:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))

    def tearDown(self):
        self.mail.stop()
        self.client.__exit__(None, None, None)
        self.env.stop()
        self.directory.cleanup()

    def login(self, email="a@example.com"):
        response = self.client.post("/api/auth/request", json={"email": email})
        self.assertEqual(response.status_code, 200)
        code = self.send_code.call_args.args[1]
        response = self.client.post("/api/auth/verify", json={"email": email, "code": code})
        self.assertEqual(response.status_code, 200)
        self.assertIn("HttpOnly", response.headers["set-cookie"])
        self.assertIn("SameSite=strict", response.headers["set-cookie"])
        return code

    def test_authentication_code_expiry_replay_rate_and_logout(self):
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.client.get("/api/conversations").status_code, 401)
        self.assertEqual(self.client.post("/api/auth/request", json={"email": "not-an-email"}).status_code, 400)
        code = self.login()
        self.assertEqual(self.client.post("/api/auth/verify", json={"email": "a@example.com", "code": code}).status_code, 401)
        self.assertEqual(self.client.post("/api/auth/request", json={"email": "a@example.com"}).status_code, 200)
        self.assertEqual(self.client.post("/api/auth/request", json={"email": "a@example.com"}).status_code, 429)
        with accounts.database() as db:
            db.execute("UPDATE login_codes SET expires = 0 WHERE email = ?", ("a@example.com",))
        code = self.send_code.call_args.args[1]
        self.assertEqual(self.client.post("/api/auth/verify", json={"email": "a@example.com", "code": code}).status_code, 401)
        token = self.client.cookies.get("rota_session")
        self.assertEqual(self.client.post("/api/auth/logout").status_code, 200)
        self.client.cookies.set("rota_session", token)
        self.assertEqual(self.client.get("/api/auth/session").status_code, 401)

    def test_code_attempt_limit_and_mail_failure(self):
        self.client.post("/api/auth/request", json={"email": "a@example.com"})
        code = self.send_code.call_args.args[1]
        wrong = "000000" if code != "000000" else "000001"
        for _ in range(5):
            self.assertEqual(self.client.post("/api/auth/verify", json={"email": "a@example.com", "code": wrong}).status_code, 401)
        self.assertEqual(self.client.post("/api/auth/verify", json={"email": "a@example.com", "code": code}).status_code, 401)
        self.send_code.side_effect = RuntimeError("secret details")
        response = self.client.post("/api/auth/request", json={"email": "b@example.com"})
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("secret details", response.text)
        with accounts.database() as db:
            self.assertIsNone(db.execute("SELECT * FROM login_codes WHERE email = ?", ("b@example.com",)).fetchone())

    def test_conversations_are_isolated_and_deleted(self):
        self.login()
        chat = {"id": str(uuid.uuid4()), "title": "Privado", "messages": [], "cart": ["hotel"], "decision": None}
        self.assertEqual(self.client.post("/api/conversations", json=chat).status_code, 201)
        chat["title"] = "Alterado"
        self.assertEqual(self.client.put(f"/api/conversations/{chat['id']}", json=chat).status_code, 200)
        self.assertEqual(self.client.get("/api/conversations").json(), [chat])
        self.client.post("/api/auth/logout")
        self.login("b@example.com")
        self.assertEqual(self.client.get("/api/conversations").json(), [])
        self.assertEqual(self.client.put(f"/api/conversations/{chat['id']}", json=chat).status_code, 404)
        self.assertEqual(self.client.delete(f"/api/conversations/{chat['id']}").status_code, 404)
        self.client.post("/api/auth/logout")
        self.login("a@example.com")
        self.assertEqual(self.client.get("/api/conversations").json(), [chat])
        self.assertEqual(self.client.delete(f"/api/conversations/{chat['id']}").status_code, 200)
        self.assertEqual(self.client.put(f"/api/conversations/{chat['id']}", json=chat).status_code, 404)

    def test_origin_guard_and_cookie(self):
        self.assertEqual(
            self.client.post("/api/auth/request", json={"email": "a@example.com"}, headers={"Origin": "https://evil.example"}).status_code,
            403,
        )
        self.login()
        self.assertEqual(self.client.post("/api/auth/logout", headers={"Sec-Fetch-Site": "cross-site"}).status_code, 403)
        with patch.dict(os.environ, {"ROTA_PUBLIC_ORIGIN": "https://rota.example.com"}):
            self.assertEqual(self.client.post("/api/auth/logout", headers={"Origin": "https://example.com"}).status_code, 403)
            self.assertEqual(self.client.post("/api/auth/logout", headers={"Origin": "https://rota.example.com"}).status_code, 200)

    def test_proxy_rate_limit_uses_only_rightmost_forwarded_address(self):
        headers = {"x-forwarded-for": "192.0.2.1, 198.51.100.2"}
        with patch("accounts.request_code", return_value=True) as request_code:
            self.client.post("/api/auth/request", json={"email": "a@example.com"}, headers=headers)
            self.assertEqual(request_code.call_args.args[1], "testclient")
            with patch.dict(os.environ, {"ROTA_TRUST_CONTAINER_APPS_PROXY": "true"}):
                self.client.post("/api/auth/request", json={"email": "a@example.com"}, headers=headers)
                self.assertEqual(request_code.call_args.args[1], "198.51.100.2")

    def test_concurrent_code_requests_and_verifications_are_serialized(self):
        email = f"{uuid.uuid4()}@example.com"
        with ThreadPoolExecutor(max_workers=2) as pool:
            requests = list(pool.map(lambda address: accounts.request_code(email, address), ("a", "b")))
        self.assertEqual(sorted(requests), [False, True])
        code = self.send_code.call_args.args[1]
        with ThreadPoolExecutor(max_workers=2) as pool:
            tokens = list(pool.map(lambda _: accounts.verify_code(email, code), range(2)))
        self.assertEqual(sum(token is not None for token in tokens), 1)

    def test_smtp_requires_configuration_and_uses_tls(self):
        self.mail.stop()
        try:
            with patch.dict(os.environ, {"SMTP_HOST": "", "SMTP_FROM": ""}):
                with self.assertRaises(RuntimeError):
                    accounts.send_code("a@example.com", "123456")
            with patch.dict(os.environ, {
                "SMTP_HOST": "smtp.example.com", "SMTP_FROM": "rota@example.com",
                "SMTP_PORT": "587", "SMTP_SECURITY": "starttls",
                "SMTP_USERNAME": "user", "SMTP_PASSWORD": "password",
            }), patch.object(smtplib, "SMTP") as smtp:
                accounts.send_code("a@example.com", "123456")
                connection = smtp.return_value.__enter__.return_value
                connection.starttls.assert_called_once()
                connection.login.assert_called_once_with("user", "password")
                message = connection.send_message.call_args.args[0]
                self.assertEqual(message["To"], "a@example.com")
                self.assertIn("123456", message.get_content())
        finally:
            self.mail.start()

    def test_azure_email_requires_confirmed_send(self):
        self.mail.stop()
        try:
            with patch.dict(os.environ, {
                "EMAIL_PROVIDER": "azure", "AZURE_COMMUNICATION_ENDPOINT": "https://example.communication.azure.com",
                "AZURE_COMMUNICATION_SENDER": "sender@example.com",
            }), patch("accounts.DefaultAzureCredential"), patch("accounts.EmailClient") as client:
                service = client.return_value.__enter__.return_value
                service.begin_send.return_value.result.return_value = {"status": "Succeeded"}
                accounts.send_code("a@example.com", "123456")
                message = service.begin_send.call_args.args[0]
                self.assertEqual(message["recipients"]["to"][0]["address"], "a@example.com")
                self.assertIn("123456", message["content"]["plainText"])
                service.begin_send.return_value.result.return_value = {"status": "Failed"}
                with self.assertRaises(RuntimeError):
                    accounts.send_code("a@example.com", "123456")
                service.begin_send.return_value.result.return_value = None
                with self.assertRaises(RuntimeError):
                    accounts.send_code("a@example.com", "123456")
        finally:
            self.mail.start()

    def test_chat_with_history_and_invalid_input(self):
        self.login()
        result = {
            "decision": {"primary": "voos", "selected": ["voos"], "probabilities": {"voos": 0.8}},
            "responses": [{"route": "voos", "text": "Sugestão", "recommendations": ["Voo direto"]}],
        }
        with patch("web.run_workflow_details", return_value=result) as workflow:
            response = self.client.post("/api/chat", json={"message": "E voos?", "history": [{"role": "user", "text": "Viagem para Lisboa"}]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), result)
        self.assertIn("Viagem para Lisboa", workflow.call_args.args[0])
        self.assertEqual(self.client.post("/api/chat", json={"message": " "}).status_code, 400)
        self.assertEqual(self.client.post("/api/chat", json={"message": "Olá", "history": [{"role": "system", "text": "x"}]}).status_code, 400)
        with patch("web.run_workflow_details", side_effect=RuntimeError("secret details")):
            response = self.client.post("/api/chat", json={"message": "Olá"})
        self.assertEqual(response.status_code, 502)
        self.assertNotIn("secret details", response.text)


if __name__ == "__main__":
    unittest.main()

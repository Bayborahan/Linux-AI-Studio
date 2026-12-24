import unittest
import requests
from core.api_gateway import (
    APIGatewayServer,
    is_allowed_cors_origin,
    resolve_llm_endpoint,
    verify_bearer_token,
)


class _DummyLLMEngine:
    def __init__(self, running=True):
        self._running = running
        self.current_model_name = "test-model-q4.gguf"
        self.internal_port = 18080
        self.ctx_size = 8192
        self.slots_poller = type("Slots", (), {"_active": False})()

    def is_running(self):
        return self._running

    def get_local_ip(self):
        return "127.0.0.1"

    def set_tool_active(self, active, label=""):
        pass

    def update_metrics(self, **kwargs):
        pass


class TestAPIGatewayHelpers(unittest.TestCase):
    def test_verify_bearer_token(self):
        self.assertTrue(verify_bearer_token("", ""))
        self.assertTrue(verify_bearer_token("Bearer secret-123", "secret-123"))
        self.assertFalse(verify_bearer_token("Bearer wrong", "secret-123"))
        self.assertFalse(verify_bearer_token("", "secret-123"))
        self.assertFalse(verify_bearer_token("secret-123", "secret-123"))

    def test_cors_policy_local_vs_lan(self):
        self.assertEqual(is_allowed_cors_origin("https://evil.example", expose_lan=False), "")
        self.assertEqual(is_allowed_cors_origin("http://localhost:3000", expose_lan=False), "http://localhost:3000")
        self.assertEqual(is_allowed_cors_origin("http://127.0.0.1:8080", expose_lan=False), "http://127.0.0.1:8080")
        self.assertEqual(is_allowed_cors_origin("null", expose_lan=False), "null")
        self.assertEqual(is_allowed_cors_origin("https://any.example", expose_lan=True), "*")

    def test_resolve_llm_endpoint_falls_back_when_gateway_stopped(self):
        eng = _DummyLLMEngine(running=True)
        gw = APIGatewayServer(llm_engine=eng, port=0, api_key="k1")
        # Gateway henüz başlatılmadıysa doğrudan iç porta (18080) düşmeli
        self.assertFalse(gw.is_running())
        self.assertEqual(resolve_llm_endpoint(gw, eng), (18080, ""))
        gw.start()
        try:
            self.assertTrue(gw.is_running())
            self.assertEqual(resolve_llm_endpoint(gw, eng), (gw.port, "k1"))
        finally:
            gw.stop()
        self.assertFalse(gw.is_running())
        self.assertEqual(resolve_llm_endpoint(gw, eng), (18080, ""))


class TestAPIGatewayServerHTTP(unittest.TestCase):
    def setUp(self):
        self.engine = _DummyLLMEngine(running=True)
        self.gw = APIGatewayServer(
            llm_engine=self.engine,
            port=0,
            expose_lan=False,
            api_key="top-secret-key",
            max_body_bytes=2048,
        )
        self.gw.start()
        self.base_url = f"http://127.0.0.1:{self.gw.port}"
        self.sess = requests.Session()
        self.sess.trust_env = False

    def tearDown(self):
        self.sess.close()
        self.gw.stop()

    def test_health_no_auth_required(self):
        r = self.sess.get(f"{self.base_url}/health", timeout=3)
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["status"], "ok")
        self.assertTrue(body["model_loaded"])
        self.assertEqual(body["model"], "test-model-q4.gguf")

    def test_models_requires_bearer_key(self):
        r_unauth = self.sess.get(f"{self.base_url}/v1/models", timeout=3)
        self.assertEqual(r_unauth.status_code, 401)

        r_ok = self.sess.get(
            f"{self.base_url}/v1/models",
            headers={"Authorization": "Bearer top-secret-key"},
            timeout=3,
        )
        self.assertEqual(r_ok.status_code, 200)
        self.assertEqual(r_ok.json()["data"][0]["id"], "test-model-q4.gguf")

    def test_ollama_tags_endpoint(self):
        r = self.sess.get(
            f"{self.base_url}/api/tags",
            headers={"Authorization": "Bearer top-secret-key"},
            timeout=3,
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["models"][0]["name"], "test-model-q4.gguf:latest")

    def test_cors_blocks_external_origin_when_local_only(self):
        r_evil = self.sess.get(
            f"{self.base_url}/health",
            headers={"Origin": "https://evil-site.example"},
            timeout=3,
        )
        self.assertNotIn("Access-Control-Allow-Origin", r_evil.headers)

        r_local = self.sess.get(
            f"{self.base_url}/health",
            headers={"Origin": "http://localhost:5173"},
            timeout=3,
        )
        self.assertEqual(r_local.headers.get("Access-Control-Allow-Origin"), "http://localhost:5173")

    def test_payload_too_large_rejected_with_413(self):
        big_payload = "x" * 4096
        r = self.sess.post(
            f"{self.base_url}/v1/chat/completions",
            headers={"Authorization": "Bearer top-secret-key", "Content-Type": "application/json"},
            data=big_payload,
            timeout=3,
        )
        self.assertEqual(r.status_code, 413)


if __name__ == "__main__":
    unittest.main()

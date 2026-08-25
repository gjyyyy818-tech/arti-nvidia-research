import json
import subprocess
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from api import APIHandler


class CliTests(unittest.TestCase):
    def run_cli(self, *arguments):
        return subprocess.run(
            [sys.executable, "run.py", *arguments],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )

    def test_validate(self):
        result = self.run_cli("validate")

        self.assertEqual(result.returncode, 0)

        payload = json.loads(result.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["relationship_count"], 5)

    def test_supplier_filter(self):
        result = self.run_cli(
            "relations",
            "--company",
            "nvidia",
            "--type",
            "supplier",
            "--min-confidence",
            "90",
            "--page",
            "1",
            "--page-size",
            "5",
        )

        self.assertEqual(result.returncode, 0)

        payload = json.loads(result.stdout)
        self.assertEqual(payload["total"], 1)
        self.assertEqual(payload["items"][0]["id"], "rel-tsmc-supplier")

    def test_early_date_returns_no_relationships(self):
        result = self.run_cli(
            "relations",
            "--company",
            "nvidia",
            "--as-of",
            "2026-01-01",
        )

        self.assertEqual(result.returncode, 0)

        payload = json.loads(result.stdout)
        self.assertEqual(payload["total"], 0)

    def test_invalid_relationship_type_returns_error(self):
        result = self.run_cli(
            "relations",
            "--type",
            "not-a-real-type",
        )

        self.assertEqual(result.returncode, 2)

        payload = json.loads(result.stdout)
        self.assertEqual(payload["error"]["code"], "invalid_parameter")


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            APIHandler,
        )
        cls.thread = threading.Thread(
            target=cls.server.serve_forever,
            daemon=True,
        )
        cls.thread.start()

        host, port = cls.server.server_address
        cls.base_url = f"http://{host}:{port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def get_json(self, path):
        with urlopen(f"{self.base_url}{path}", timeout=3) as response:
            return response.status, json.loads(response.read().decode("utf-8"))

    def test_health(self):
        status, payload = self.get_json("/health")

        self.assertEqual(status, 200)
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["relationship_count"], 5)

    def test_evidence_query(self):
        status, payload = self.get_json(
            "/v1/evidence/rel-coreweave-investee"
        )

        self.assertEqual(status, 200)
        self.assertEqual(payload["relationship_id"], "rel-coreweave-investee")
        self.assertEqual(len(payload["sources"]), 2)

    def test_invalid_score_returns_http_400(self):
        with self.assertRaises(HTTPError) as context:
            urlopen(
                f"{self.base_url}/v1/relationships?min_confidence=101",
                timeout=3,
            )

        response = context.exception
        self.assertEqual(response.code, 400)

        payload = json.loads(response.read().decode("utf-8"))
        self.assertEqual(payload["error"]["code"], "invalid_parameter")


if __name__ == "__main__":
    unittest.main()
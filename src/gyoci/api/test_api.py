import unittest
from fastapi.testclient import TestClient
from gyoci.api.app import app

class ApiTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def test_health(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_schedule(self):
        payload = {
            "test_suites": [
                {
                    "suite_id": "test1",
                    "name": "test1",
                    "command": "cmd1",
                    "priority": 1,
                    "failure_impact": 10
                }
            ],
            "runners": [
                {
                    "runner_id": "r1",
                    "total_cpu": 2,
                    "total_memory": 1024
                }
            ]
        }
        response = self.client.post("/api/v1/schedule", json=payload)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn("allocations", data)
        self.assertEqual(data["allocations"][0]["suite_id"], "test1")
        self.assertEqual(data["allocations"][0]["status"], "allocated")

    def test_invalid_schedule(self):
        payload = {"invalid": "data"}
        response = self.client.post("/api/v1/schedule", json=payload)
        self.assertEqual(response.status_code, 422) # Unprocessable Entity

if __name__ == "__main__":
    unittest.main()

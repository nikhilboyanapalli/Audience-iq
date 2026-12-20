"""Small integration checks; run with: python -m unittest discover -s tests -v"""
import os
import unittest
from pathlib import Path

os.environ.setdefault("DATABASE_PATH", "/tmp/audience_iq_test_suite.db")
Path(os.environ["DATABASE_PATH"]).unlink(missing_ok=True)

from fastapi.testclient import TestClient
from app.main import app


class AudienceIQApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client_context = TestClient(app)
        cls.client = cls.client_context.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client_context.__exit__(None, None, None)

    def test_seeded_brands_and_dashboard_intelligence(self):
        brands = self.client.get("/api/brands")
        self.assertEqual(brands.status_code, 200)
        self.assertEqual(len(brands.json()), 3)

        dashboard = self.client.get("/api/dashboard/hyderabad-bites")
        self.assertEqual(dashboard.status_code, 200)
        payload = dashboard.json()
        self.assertEqual(payload["summary"]["posts"], 72)
        self.assertTrue(payload["forecasts"])
        self.assertIn("drift", payload)
        self.assertIn("competitors", payload)

    def test_learning_pass_persists_evidence(self):
        result = self.client.post("/api/learn/hyderabad-bites")
        self.assertEqual(result.status_code, 200)
        self.assertGreaterEqual(len(result.json()["learned"]), 3)
        memories = self.client.get("/api/memories/hyderabad-bites").json()
        self.assertGreater(memories["count"], 0)

    def test_competitor_import_is_visible_in_dashboard(self):
        csv = (
            "competitor,posted_at,format,topic,impressions,engagements\n"
            "City Food Page,2026-12-10T18:00:00,Reel,Local guides,10000,850\n"
            "City Food Page,2026-12-11T18:00:00,Carousel,Budget eats,9000,630\n"
        )
        upload = self.client.post(
            "/api/upload/competitors?brand_id=hyderabad-bites",
            files={"file": ("competitors.csv", csv, "text/csv")},
        )
        self.assertEqual(upload.status_code, 200)
        dashboard = self.client.get("/api/dashboard/hyderabad-bites").json()
        self.assertEqual(dashboard["competitors"][0]["name"], "City Food Page")
        self.assertEqual(dashboard["competitors"][0]["posts"], 2)

    def test_negative_post_metrics_are_rejected(self):
        csv = (
            "posted_at,format,topic,impressions,likes,comments,shares,saves\n"
            "2026-12-10T18:00:00,Reel,Local guides,10000,-1,2,3,4\n"
        )
        upload = self.client.post(
            "/api/upload/posts?brand_id=hyderabad-bites",
            files={"file": ("bad.csv", csv, "text/csv")},
        )
        self.assertEqual(upload.status_code, 400)

    def test_offline_strategist_works_without_api_key(self):
        result = self.client.post(
            "/api/chat",
            json={"brand_id": "hyderabad-bites", "message": "What content should we test next?"},
        )
        self.assertEqual(result.status_code, 200)
        self.assertIn("Hyderabad Bites", result.json()["answer"])
        memories = self.client.get("/api/memories/hyderabad-bites").json()
        self.assertFalse(any(item["kind"] == "conversation_experience" for item in memories["items"]))

    def test_learning_pass_is_idempotent(self):
        self.client.post("/api/learn/urbanwear")
        first = self.client.get("/api/memories/urbanwear").json()["count"]
        self.client.post("/api/learn/urbanwear")
        self.assertEqual(first, self.client.get("/api/memories/urbanwear").json()["count"])

    def test_chat_answers_do_not_nest_previous_answers(self):
        self.client.post("/api/learn/techpulse-india")
        for _ in range(3):
            r = self.client.post("/api/chat", json={"brand_id": "techpulse-india", "message": "What changed in our audience signals?"})
        answer = r.json()["answer"]
        self.assertEqual(answer.count("### Suggested next move"), 1)
        self.assertEqual(answer.count("What the brand memory adds"), 1)
        self.assertNotIn("Strategy conversation experience", answer)

    def test_customer_voice_examples_are_distinct(self):
        for theme in self.client.get("/api/customer-voice/hyderabad-bites").json()["themes"]:
            texts = [e["comment"] for e in theme["examples"]]
            self.assertEqual(len(texts), len(set(texts)))

    def test_duplicate_csv_import_is_blocked(self):
        csv = "competitor,posted_at,format,topic,impressions,engagements\nDup Cafe,2026-12-01T18:00:00,Reel,Eats,1000,50\n"
        url = "/api/upload/competitors?brand_id=urbanwear"
        self.assertEqual(self.client.post(url, files={"file": ("c.csv", csv, "text/csv")}).status_code, 200)
        self.assertEqual(self.client.post(url, files={"file": ("c.csv", csv, "text/csv")}).status_code, 409)
        self.assertEqual(self.client.post(url + "&force=true", files={"file": ("c.csv", csv, "text/csv")}).status_code, 200)

    def test_planner_includes_a_controlled_experiment(self):
        result = self.client.get("/api/plan/hyderabad-bites")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(len(result.json()["items"]), 7)
        self.assertIn("success_metric", result.json()["experiment"])

    def test_raw_comment_import_and_customer_voice(self):
        csv = (
            "comment,created_at\n"
            '"Your food is amazing but weekend wait is too long",2026-12-19T10:00:00\n'
            '"Please add more vegan options",2026-12-19T11:00:00\n'
        )
        upload = self.client.post(
            "/api/upload/raw-comments?brand_id=hyderabad-bites",
            files={"file": ("raw_comments.csv", csv, "text/csv")},
        )
        self.assertEqual(upload.status_code, 200)
        self.assertEqual(upload.json()["inserted"], 2)
        voice = self.client.get("/api/customer-voice/hyderabad-bites")
        self.assertEqual(voice.status_code, 200)
        self.assertGreaterEqual(voice.json()["total"], 2)
        self.assertTrue(voice.json()["themes"])

    def test_temporary_feedback_is_typed_and_persisted(self):
        result = self.client.post("/api/feedback", json={
            "brand_id": "hyderabad-bites",
            "content": "Video production is unavailable this week due to staff leave.",
            "outcome": "business_constraint",
            "category": "operational_constraint",
            "duration": "temporary",
        })
        self.assertEqual(result.status_code, 200)
        memories = self.client.get("/api/memories/hyderabad-bites").json()["items"]
        self.assertTrue(any(item["kind"] == "temporary_constraint" for item in memories))

    def test_expired_temporary_constraints_are_not_recalled_locally(self):
        result = self.client.post("/api/feedback", json={
            "brand_id": "hyderabad-bites",
            "content": "Temporary note: video production is unavailable.",
            "outcome": "business_constraint",
            "category": "operational_constraint",
            "duration": "temporary",
            "expires_at": "2000-01-01T00:00:00",
        })
        self.assertEqual(result.status_code, 200)
        memories = self.client.get("/api/memories/hyderabad-bites").json()["items"]
        self.assertFalse(any("Temporary note" in item["content"] for item in memories))

    def test_campaign_autopsy_is_saved_to_memory(self):
        created = self.client.post("/api/campaigns", json={
            "brand_id": "hyderabad-bites",
            "name": "Weekend local discovery",
            "goal": "Increase saves on restaurant guides",
            "start_date": "2026-12-01",
            "end_date": "2026-12-07",
            "notes": "Synthetic demo campaign window",
        })
        self.assertEqual(created.status_code, 200)
        campaign_id = created.json()["campaign_id"]
        review = self.client.post(f"/api/campaigns/{campaign_id}/autopsy")
        self.assertEqual(review.status_code, 200)
        self.assertGreater(review.json()["during"]["posts"], 0)
        self.assertIn("limitations", review.json())
        listing = self.client.get("/api/campaigns/hyderabad-bites").json()
        self.assertGreaterEqual(listing["count"], 1)
        self.assertTrue(any(item["id"] == campaign_id for item in listing["items"]))
        memories = self.client.get("/api/memories/hyderabad-bites").json()["items"]
        self.assertTrue(any(item["kind"] == "campaign_outcome" for item in memories))

    def test_campaign_date_range_is_validated(self):
        result = self.client.post("/api/campaigns", json={
            "brand_id": "hyderabad-bites", "name": "Invalid dates",
            "start_date": "2026-12-10", "end_date": "2026-12-01"
        })
        self.assertEqual(result.status_code, 400)

    def test_health_version_and_clean_autopsy_evidence(self):
        health = self.client.get("/api/health").json()
        self.assertEqual(health["version"], "3.1.0")
        memories = self.client.get("/api/memories/hyderabad-bites").json()["items"]
        for item in memories:
            self.assertNotIn("['", item.get("evidence", ""))
            self.assertNotIn("']", item.get("evidence", ""))

    def test_hindsight_adapter_idempotent_retain_recall_reflect(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from app.memory import MemoryService

        svc = MemoryService()
        mock_client = MagicMock()
        mock_client.recall.return_value = SimpleNamespace(results=[SimpleNamespace(text="Reel posts average 10.4%.")])
        mock_client.reflect.return_value = SimpleNamespace(text="Focus on Reels with local food guides.")
        svc.client = mock_client
        svc.mode = "hindsight"

        external = svc.retain("hyderabad-bites", "Reels lead engagement", "performance_observation", "Sample n=12", 0.9)
        self.assertTrue(external)
        retain_kwargs = mock_client.retain.call_args.kwargs
        self.assertEqual(retain_kwargs["bank_id"], "audience_iq_hyderabad-bites")
        self.assertEqual(retain_kwargs["update_mode"], "replace")
        self.assertTrue(retain_kwargs["document_id"].startswith("performance_observation-"))

        recalled = svc.recall("hyderabad-bites", "Reels engagement", 5)
        self.assertEqual(recalled["mode"], "hindsight")
        self.assertIn("Reel posts average 10.4%.", recalled["hindsight_result"])

        reflected = svc.reflect("hyderabad-bites", "What should we post?")
        self.assertEqual(reflected, "Focus on Reels with local food guides.")


if __name__ == "__main__":
    unittest.main()

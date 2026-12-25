"""Evidence-only verification tests on the actual CIHI blackboard."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from .agents import Answer, run
from .cihi import SAMPLE_PATH
from .test_system import model_replay
from .trends import RateTable


class GeneralReviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_cihi_evidence_only_reviewer_does_not_see_coordinator_draft(self):
        actions=[
            ("lookup_rates", {"metric":"falls rate","place":"","year":2024}),
            ("finish", {"answer":"Incorrect prior conclusion: 99%.","references":["E1"]}),
            ("endorse", {"answer":"The 2024 falls rate was 15%.","references":["E1"]}),
        ]
        client=model_replay([json.dumps({"tool":t,"arguments":a}) for t,a in actions])
        self.addAsyncCleanup(client.close)
        with TemporaryDirectory() as d:
            board=await run("What was the falls rate in 2024? Text only.", RateTable(SAMPLE_PATH),
                          client=client,provider="openai",max_queries=4,graph_dir=Path(d),
                          review_mode="evidence_only")
        self.assertEqual(board.latest(Answer).status,"accepted")
        self.assertIn("15%",board.latest(Answer).text)
        review=client.create_calls[2]["messages"]
        self.assertIn("Evidence-only verification mode",review[0].content)
        self.assertIn("lookup_rates",review[0].content)
        self.assertIn("source_evidence",review[1].content)
        self.assertNotIn("Incorrect prior conclusion",review[1].content)
        self.assertNotIn("99%",review[1].content)


    async def test_consolidated_cihi_workflow_preserves_user_explanation(self):
        actions=[
            ("lookup_rates", {"metric":"falls rate","place":"","year":2024}),
            ("finish", {"answer":"Unsupported prior conclusion: 99%.","references":["E1"]}),
            ("endorse", {"answer":"The 2024 falls rate was 15%; this is a descriptive rate, not evidence of cause.","references":["E1"]}),
        ]
        client=model_replay([json.dumps({"tool":t,"arguments":a}) for t,a in actions])
        self.addAsyncCleanup(client.close)
        with TemporaryDirectory() as d:
            board=await run("What was the falls rate in 2024? Text only.",RateTable(SAMPLE_PATH),
                          client=client,provider="openai",max_queries=4,graph_dir=Path(d),
                          review_mode="consolidated")
        self.assertEqual(board.latest(Answer).status,"accepted")
        self.assertIn("15%",board.latest(Answer).text)
        self.assertIn("descriptive",board.latest(Answer).text)
        review=client.create_calls[2]["messages"]
        self.assertIn("Efficient analytical workflow policy",review[0].content)
        self.assertIn("source_evidence",review[1].content)
        self.assertNotIn("Unsupported prior conclusion",review[1].content)
        self.assertNotIn("99%",review[1].content)

    async def test_consolidated_dashboard_uses_same_data_and_human_answer(self):
        import dashboard_server
        actions=[
            ("lookup_rates", {"metric":"falls rate","place":"","year":2024}),
            ("finish", {"answer":"Unsupported prior conclusion: 99%.","references":["E1"]}),
            ("endorse", {"answer":"The recorded 2024 falls rate was 15%. This is descriptive and does not establish causes.","references":["E1"]}),
        ]
        client=model_replay([json.dumps({"tool":t,"arguments":a}) for t,a in actions])
        with TemporaryDirectory() as d, patch.object(dashboard_server,"build_client",return_value=client):
            result=await dashboard_server.ask("What was the falls rate in 2024? Text only.",
                         RateTable(SAMPLE_PATH),"scripted-test-key",provider="openai",graph_dir=Path(d),
                         review_mode="consolidated")
        self.assertEqual(result["mode"],"model")
        self.assertEqual(result["status"],"accepted")
        self.assertIn("15%",result["answer"])
        self.assertIn("does not establish causes",result["answer"])
        self.assertNotIn("99%",result["answer"])

if __name__=="__main__": unittest.main()


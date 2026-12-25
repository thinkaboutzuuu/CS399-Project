"""Verify the same domain-neutral review policy on DABStep's baseline tools."""
import asyncio
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from blackboard_agent import solve


class BlindedClient:
    def __init__(self):
        self.actions=[
            ("run_sql",{"sql":"SELECT COUNT(*) n FROM payments"}),
            ("finish",{"answer":"WRONG_DRAFT_VALUE","references":["E1"]}),
            ("run_sql",{"sql":"SELECT COUNT(DISTINCT psp_reference) n FROM payments"}),
            ("endorse",{"answer":"138236","references":["E2"]}),
        ]
        self.messages=[]
    async def create(self,messages,**kwargs):
        self.messages.append(messages)
        t,a=self.actions.pop(0)
        return SimpleNamespace(content=json.dumps({"tool":t,"arguments":a}),
            usage=SimpleNamespace(prompt_tokens=0,completion_tokens=0))


class GeneralReviewTests(unittest.TestCase):
    def test_blinded_reviewer_can_recompute_same_data(self):
        client=BlindedClient()
        result=asyncio.run(solve({"question":"How many payments are recorded?","guidelines":"Integer only.",
              "context_dir":str(Path(__file__).resolve().parent/"data/context")},client,variant="general_review_raw"))
        self.assertEqual(result["status"],"accepted")
        self.assertEqual(result["agent_answer"],"138236")
        self.assertEqual(result["source_reads"],2)
        review=client.messages[2]
        self.assertIn("Evidence-only verification mode",review[0].content)
        self.assertIn("run_sql",review[0].content)
        self.assertNotIn("WRONG_DRAFT_VALUE",review[1].content)
        self.assertIn("source_evidence",review[1].content)
        self.assertNotIn("fee_simulation",review[0].content)


    def test_consolidated_retrieves_docs_and_hides_draft(self):
        client=BlindedClient()
        client.actions=[
            ("payment_metrics",{"group_by":[],"year":2023}),
            ("finish",{"answer":"WRONG_DRAFT_VALUE","references":["E1"]}),
            ("read_context",{"query":"payment dataset description","limit":2}),
            ("endorse",{"answer":"138236","references":["E1"]}),
        ]
        result=asyncio.run(solve({"question":"How many payments are recorded?","guidelines":"Integer only.",
              "context_dir":str(Path(__file__).resolve().parent/"data/context")},client,variant="consolidated"))
        self.assertEqual(result["status"],"accepted")
        self.assertEqual(result["agent_answer"],"138236")
        self.assertEqual(result["source_reads"],2)
        review=client.messages[2]
        self.assertIn("Efficient analytical workflow policy",review[0].content)
        self.assertIn("read_context",review[0].content)
        self.assertNotIn("WRONG_DRAFT_VALUE",review[1].content)
        self.assertIn("document_index",review[1].content)
        self.assertIn("source_evidence",review[1].content)
        self.assertNotIn("Payments Processor's Payment Processing Manual",review[1].content)

if __name__=="__main__": unittest.main()


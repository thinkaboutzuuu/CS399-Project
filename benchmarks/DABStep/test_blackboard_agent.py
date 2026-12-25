"""Offline checks only. These are transport and data tests, not model accuracy."""
import asyncio
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from blackboard_agent import Data, solve

CONTEXT = Path(__file__).resolve().parent / "data" / "context"

class ScriptedClient:
    def __init__(self):
        self.actions = iter([
            {"tool":"assign","arguments":{"role":"analysis","task":"Count transactions"}},
            {"tool":"run_sql","arguments":{"sql":"SELECT COUNT(*) AS n FROM payments"}},
            {"tool":"post","arguments":{"message":"Calculated count in E1."}},
            {"tool":"finish","arguments":{"answer":"138236","references":["E1"]}},
            {"tool":"endorse","arguments":{"answer":"138236","references":["E1"]}},
        ])
    async def create(self, messages, **kwargs):
        content=json.dumps(next(self.actions))
        return SimpleNamespace(content=content,usage=SimpleNamespace(prompt_tokens=0,completion_tokens=0))

class BaselineIntegration(unittest.TestCase):
    def test_domain_adapter_real_controller(self):
        result=asyncio.run(solve(
            {"question":"Count all payments.", "guidelines":"Return an integer only.",
             "context_dir":str(CONTEXT)}, ScriptedClient(), max_requests=12))
        self.assertEqual(result["agent_answer"],"138236")
        self.assertEqual(result["status"],"accepted")
        self.assertEqual(result["source_reads"],1)
        self.assertEqual(result["model_calls"],5)
        self.assertTrue(any(r["action"]=="assign" for r in result["trace"]))
        self.assertTrue(any(r["action"]=="endorse" for r in result["trace"]))

    def test_data_and_sql_guard(self):
        d=Data(CONTEXT)
        try:
            rows,more=d.query("SELECT COUNT(*) AS n, COUNT(DISTINCT merchant) AS m FROM payments",2)
            self.assertEqual(rows,[{"n":138236,"m":5}])
            self.assertFalse(more)
            self.assertGreater(d.query("SELECT COUNT(*) AS n FROM fees, json_each(fees.merchant_category_code)",2)[0][0]["n"],0)
            with self.assertRaises(ValueError): d.query("DELETE FROM payments",2)
            with self.assertRaises(ValueError): d.query("SELECT load_extension('x')",2)
        finally: d.close()

if __name__=="__main__": unittest.main()


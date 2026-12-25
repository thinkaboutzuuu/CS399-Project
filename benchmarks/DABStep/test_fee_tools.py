"""Independent tests for deterministic rule matching; no benchmark reference answers."""
import unittest
from decimal import Decimal
from pathlib import Path
from blackboard_agent import Data, PaymentWorkspace
from fee_tools import actual, hypothetical, matches, band_matches, capture_matches, payment_summary

CONTEXT=Path(__file__).resolve().parent/"data/context"

class FeeToolsTests(unittest.TestCase):
    def test_rule_matching(self):
        r={"card_scheme":"Example","account_type":"[]","merchant_category_code":"[1234]",
           "capture_delay":"3-5","is_credit":None,"aci":"[\"B\"]","intracountry":None,
           "monthly_volume":"100k-1m","monthly_fraud_level":"<7.2%"}
        self.assertTrue(matches(r,card_scheme="Example",account_type="R",mcc=1234,
            capture_delay="4",is_credit=True,aci="B",intracountry=True,
            monthly_volume=Decimal("500000"),monthly_fraud_rate=Decimal("6")))
        self.assertFalse(matches(r,mcc=1235))
        self.assertFalse(matches(r,aci="BB"))
        self.assertFalse(matches(r,monthly_fraud_rate=Decimal("7.2")))
        self.assertFalse(capture_matches("3-5","manual"))
        self.assertTrue(band_matches("100k-1m",Decimal(100000)))

    def test_independent_hypothetical_aggregate(self):
        d=Data(CONTEXT)
        try:
            result=hypothetical(d.db,card_scheme="NexPay",account_type="F",amount_eur=17)
            expected,_=d.query("""SELECT COUNT(*) AS n, AVG(fixed_amount+rate*17.0/10000) AS avg_fee
            FROM fees WHERE card_scheme='NexPay'
            AND (account_type IS NULL OR json_array_length(account_type)=0
            OR EXISTS(SELECT 1 FROM json_each(account_type) WHERE value='F'))""",10)
            self.assertEqual(result["rule_count"],expected[0]["n"])
            self.assertAlmostEqual(float(result["mean_fee_eur"]),expected[0]["avg_fee"],places=12)
            self.assertEqual(len(set(result["fee_ids"])),result["rule_count"])
        finally: d.close()

    def test_actual_period_counts_and_additivity(self):
        d=Data(CONTEXT)
        try:
            result=actual(d.db,merchant="Rafa_AI",year=2023,start_day=1,end_day=31)
            standard,_=d.query("SELECT COUNT(*) AS n FROM payments WHERE merchant='Rafa_AI' AND year=2023 AND day_of_year BETWEEN 1 AND 31",1)
            self.assertEqual(result["payments"],standard[0]["n"])
            self.assertEqual(result["payments"],result["payments_with_matching_fee"]+result["payments_without_matching_fee"])
            self.assertEqual(Decimal(result["total_fee_eur"]),sum(Decimal(v["fee_eur"]) for v in result["by_scheme"].values()))
            self.assertGreater(result["fee_rule_count"],0)
        finally: d.close()

    def test_payment_metric_totals(self):
        d=Data(CONTEXT)
        try:
            grouped=payment_summary(d.db,group_by=["merchant"],year=2023,sort_by="fraud_rate_pct")
            total=payment_summary(d.db,year=2023)
            self.assertEqual(sum(r["payment_count"] for r in grouped["rows"]),total["rows"][0]["payment_count"])
            self.assertAlmostEqual(sum(r["fraud_volume_eur"] for r in grouped["rows"]),total["rows"][0]["fraud_volume_eur"],places=5)
            self.assertTrue(all(r["fraud_rate_pct"]==100*r["fraud_volume_eur"]/r["payment_volume_eur"] for r in grouped["rows"]))
        finally: d.close()

    def test_rate_change_same_rate_zero_delta(self):
        d=Data(CONTEXT)
        try:
            baseline=actual(d.db,merchant="Rafa_AI",year=2023,start_day=1,end_day=31)
            some_id=baseline["fee_ids"][0]
            rule,_=d.query(f"SELECT rate FROM fees WHERE ID={int(some_id)}",1)
            result=actual(d.db,merchant="Rafa_AI",year=2023,start_day=1,end_day=31,rate_change_fee_id=some_id,new_rate=rule[0]["rate"])
            self.assertEqual(Decimal(result["rate_change_delta_eur"]),Decimal(0))
            self.assertEqual(Decimal(result["total_fee_eur"]),Decimal(baseline["total_fee_eur"]))
        finally: d.close()

    def test_variants_are_separate(self):
        baseline=PaymentWorkspace("q","g",CONTEXT,8,12,"openai",variant="baseline")
        enhanced=PaymentWorkspace("q","g",CONTEXT,8,12,"openai",variant="semantic_tools")
        try:
            self.assertNotIn("fee_rule_summary",baseline.tools("coordinator"))
            self.assertIn("fee_rule_summary",enhanced.tools("coordinator"))
            self.assertIn("fee_simulation",enhanced.tools("evaluation"))
        finally:
            baseline.database.close(); enhanced.database.close()

if __name__=="__main__": unittest.main()


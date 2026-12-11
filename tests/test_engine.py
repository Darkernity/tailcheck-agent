import copy, json, sys, unittest
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))
from engine import evaluate, snapshot_hash
from coingecko import is_mint
FIX=json.loads((Path(__file__).parent.parent/"fixtures/sample_snapshot.json").read_text())
NOW=datetime(2026,12,11,tzinfo=timezone.utc)
class T(unittest.TestCase):
 def test_replay_deterministic(self):
  a,b=evaluate(copy.deepcopy(FIX),NOW),evaluate(copy.deepcopy(FIX),NOW)
  self.assertEqual(a,b); self.assertEqual(a["verdict"],"LOWER_RISK")
  self.assertEqual(snapshot_hash(FIX),snapshot_hash(copy.deepcopy(FIX)))
 def test_refusal_no_pools(self):
  s=copy.deepcopy(FIX); s["pools"]=[]
  r=evaluate(s,NOW); self.assertEqual(r["verdict"],"INSUFFICIENT_EVIDENCE"); self.assertIsNone(r["risk_score"])
 def test_refusal_missing_reserve_not_zero(self):
  s=copy.deepcopy(FIX); s["token"]["total_reserve_in_usd"]=None
  self.assertTrue(evaluate(s,NOW)["refused"])
 def test_thin_active_authorities_high(self):
  s=copy.deepcopy(FIX); s["token"]["total_reserve_in_usd"]="3000"; s["pools"]=s["pools"][:1]
  s["pools"][0].update(reserve_in_usd="3000",pool_created_at="2026-12-10T12:00:00Z")
  s["info"].update(mint_authority="yes",freeze_authority="yes"); s["listing"]=None
  s["info"]["holders"]["distribution_percentage"]["top_10"]="90"
  r=evaluate(s,NOW); self.assertIn(r["verdict"],("HIGH_RISK","SEVERE_RISK"))
 def test_provenance_every_rule(self):
  for e in evaluate(copy.deepcopy(FIX),NOW)["evidence"]:
   self.assertTrue(e["endpoint"] and e["field"] and e["fetched_at"],e)
 def test_notice_floor_no_points(self):
  s=copy.deepcopy(FIX); s["listing"]["public_notice"]="notice"
  r=evaluate(s,NOW); self.assertEqual(r["verdict"],"CAUTION"); self.assertTrue(r["manual_review_required"])
 def test_mint_base58_32_bytes(self):
  self.assertTrue(is_mint("DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"))
  self.assertFalse(is_mint("BONK")); self.assertFalse(is_mint("0"*40))
 def test_unknown_honeypot_gap_interval(self):
  r=evaluate(copy.deepcopy(FIX),NOW); self.assertTrue(any("honeypot" in g for g in r["gaps"]))
  self.assertGreater(r["score_interval"][1],r["score_interval"][0])
if __name__=="__main__": unittest.main()

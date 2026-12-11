#!/usr/bin/env python3
"""Optional live smoke: COINGECKO_API_KEY=... python3 tests/live_smoke.py"""
import json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parent.parent))
from app import investigate
d=investigate("DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263")  # BONK mint via CoinGecko platforms.solana
print(json.dumps({k:d[k] for k in ("mint","verdict","risk_score","as_of","rules_version")},indent=2))
assert d["evidence"] and all(e["endpoint"] for e in d["evidence"])

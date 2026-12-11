#!/usr/bin/env python3
"""Offline replay of the SYNTHETIC fixture (not live data). No key needed."""
import json
from datetime import datetime, timezone
from pathlib import Path
from engine import evaluate, snapshot_hash
s=json.loads((Path(__file__).parent/"fixtures/sample_snapshot.json").read_text())
print(s["_label"]); print("snapshot_sha256",snapshot_hash(s))
print(json.dumps(evaluate(s,datetime(2026,12,11,tzinfo=timezone.utc)),indent=2))

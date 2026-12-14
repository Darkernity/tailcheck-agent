import subprocess
import json
import unittest
from unittest.mock import Mock
from test_draft import BODY,CONFLICT,order,simulation
from patrol_demo import report
import app
import draft

def draft_payload():
    def run(response):
        transport = Mock(side_effect=[(200,order()),(200,response)])
        return draft.prepare(BODY, lambda m: report(m), transport=transport, gate=draft.OrderGate())
    return {"body":BODY, "paused":draft.prepare(BODY, lambda m: CONFLICT), "success":run(simulation()),
            "failure":run(simulation("InvalidArgument")), "unknown":run({})}

class DraftDom(unittest.TestCase):
    def test_dom_and_narrow_layout(self):
        subprocess.run(["node","tests/draft_ui.cjs"],cwd=app.ROOT,input=json.dumps(draft_payload()),text=True,check=True,timeout=8)

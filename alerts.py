"""Feed projections of persisted, non-synthetic patrol events."""
import os
import xml.etree.ElementTree as ET
from datetime import datetime
from email.utils import format_datetime
from urllib.parse import urlencode

PUBLIC_URL = os.environ.get("TAILCHECK_PUBLIC_URL", "https://longtail.162-35-56-112.sslip.io").rstrip("/")


def item(row):
    mint, window = row["mint"], row["window"]
    short = mint[:5] + "…" + mint[-5:]
    error = row["status"] == "error"
    score = "withheld" if row.get("risk_score") is None else f'{row["risk_score"]}/100'
    summary = row["error"] if error else (
        "Changed " + ", ".join(row["changed_fields"]) + ". " + row["verdict"]
        + " · " + score + " · " + row["decision"]["state"])
    return {"id": f"tailcheck:{window}:{mint}", "url": f"{PUBLIC_URL}/?watch={mint}&window={window}#patrol",
            "title": ("Patrol error" if error else "Evidence changed") + " · " + short,
            "date_published": row["observed_at"], "content_text": mint + " · " + summary,
            "mint": mint, "status": row["status"], "window": window, "summary": summary,
            "changed_fields": row.get("changed_fields", []),
            "previous_window": row.get("previous_window"), "decision": row.get("decision"),
            "risk_score": row.get("risk_score"), "verdict": row.get("verdict")}


def feed(page, query):
    url = PUBLIC_URL + "/api/alerts"
    result = {"version": "https://jsonfeed.org/version/1.1", "title": "TailCheck patrol alerts",
              "home_page_url": PUBLIC_URL + "/#alerts",
              "feed_url": url + ("?" + urlencode(query) if query else ""),
              "total": page["total"], "items": [item(r) for r in page["items"]], "next_before": page["next_before"]}
    if result["next_before"]:
        result["next_url"] = url + "?" + urlencode({**query, "before": result["next_before"]})
    return result


def rss(data):
    root = ET.Element("rss", version="2.0")
    channel = ET.SubElement(root, "channel")
    ET.SubElement(channel, "title").text = data["title"]
    ET.SubElement(channel, "link").text = data["home_page_url"]
    ET.SubElement(channel, "description").text = "Recorded TailCheck patrol changes and errors."
    for row in data["items"]:
        node = ET.SubElement(channel, "item")
        ET.SubElement(node, "guid", isPermaLink="false").text = row["id"]
        ET.SubElement(node, "link").text = row["url"]
        ET.SubElement(node, "title").text = row["title"]
        ET.SubElement(node, "description").text = row["content_text"]
        ET.SubElement(node, "pubDate").text = format_datetime(
            datetime.fromisoformat(row["date_published"].replace("Z", "+00:00")), usegmt=True)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)

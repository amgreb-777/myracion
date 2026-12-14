"""Витягує відповіді рекламних MCP із транскрипту сесії Claude Code (*.jsonl):

  Meta Ads MCP   ads_get_ad_entities (level=campaign, time_increment=1) → raw/meta/{account_id}.json
  Google Ads MCP search_search (resource=campaign, поле segments.date)  → raw/google/{customer_id}.json
  GA4 MCP        run_report з виміром date → raw/ga4/{property}_ads.json (виміри sessionGoogleAds*)
                                            або raw/ga4/{property}_utm.json (sessionSource/Campaign)

Використання:
    python scripts/extract_mcp_dump.py <transcript.jsonl> [...] --out raw/meta --out-google raw/google
Режим потрібен, коли дані тягнуться інтерактивно через MCP у Claude Code,
а не напряму через Marketing API з токеном (див. src/ingest/meta.py).
"""
import argparse
import json
import pathlib
import re
import sys


def iter_records(path):
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


def _body(c) -> str:
    """Текст tool_result; великі відповіді Claude Code зберігає у файл — читаємо його."""
    body = c.get("content")
    if isinstance(body, list):
        body = "".join(x.get("text", "") for x in body if isinstance(x, dict))
    m = re.search(r"Full output saved to: (\S+)", body or "")
    if m and pathlib.Path(m.group(1)).exists():
        body = pathlib.Path(m.group(1)).read_text(encoding="utf-8")
    return body or ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("transcripts", nargs="+")
    ap.add_argument("--out", default="raw/meta")
    ap.add_argument("--out-google", default="raw/google")
    ap.add_argument("--out-ga4", default="raw/ga4")
    a = ap.parse_args()

    calls = {}  # tool_use_id -> input
    gcalls = {}
    rows_by_acc = {}
    rows_by_cid = {}
    ga4calls = {}
    ga4_reports = {}  # (property, kind) -> [run_report responses]
    for t in a.transcripts:
        for rec in iter_records(t):
            msg = rec.get("message") or {}
            content = msg.get("content")
            if not isinstance(content, list):
                continue
            for c in content:
                if c.get("type") == "tool_use" and c.get("name", "").endswith("ads_get_ad_entities"):
                    calls[c["id"]] = c["input"]
                elif c.get("type") == "tool_use" and c.get("name", "").endswith("run_report"):
                    ga4calls[c["id"]] = c["input"]
                elif c.get("type") == "tool_result" and c.get("tool_use_id") in ga4calls:
                    inp = ga4calls[c["tool_use_id"]]
                    dims = inp.get("dimensions") or []
                    if "date" not in dims:
                        continue
                    kind = "ads" if any(d.startswith("sessionGoogleAds") for d in dims) else \
                        "utm" if "sessionCampaignName" in dims else None
                    try:
                        resp = json.loads(_body(c))
                    except Exception:
                        continue
                    if kind:
                        prop = re.sub(r"\D", "", str(inp.get("property_id", "")))
                        ga4_reports.setdefault((prop, kind), []).append(resp)
                elif c.get("type") == "tool_use" and c.get("name", "").endswith("search_search"):
                    gcalls[c["id"]] = c["input"]
                elif c.get("type") == "tool_result" and c.get("tool_use_id") in gcalls:
                    inp = gcalls[c["tool_use_id"]]
                    if inp.get("resource") != "campaign" or "segments.date" not in (inp.get("fields") or []):
                        continue
                    try:
                        data = json.loads(_body(c))
                    except Exception:
                        continue
                    if isinstance(data, dict):
                        data = data.get("result") or data.get("results") or []
                    cid = re.sub(r"\D", "", str(inp["customer_id"]))
                    bucket = rows_by_cid.setdefault(cid, {})
                    for r in data:
                        bucket[(str(r.get("campaign.id")), r.get("segments.date"))] = r
                elif c.get("type") == "tool_result" and c.get("tool_use_id") in calls:
                    inp = calls[c["tool_use_id"]]
                    if str(inp.get("time_increment")) != "1" or inp.get("level") != "campaign":
                        continue
                    try:
                        payload = json.loads(_body(c))
                        ents = json.loads(payload["ad_entities"])
                    except Exception:
                        continue
                    acc = inp["ad_account_id"]
                    bucket = rows_by_acc.setdefault(acc, {})
                    for r in ents:
                        bucket[(r["id"], r["date_start"])] = r  # пізніший запит перезаписує

    out = pathlib.Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    for acc, rows in rows_by_acc.items():
        data = sorted(rows.values(), key=lambda r: (r["date_start"], r["id"]))
        (out / f"{acc}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"meta {acc}: {len(data)} рядків", file=sys.stderr)
    gout = pathlib.Path(a.out_google)
    for cid, rows in rows_by_cid.items():
        gout.mkdir(parents=True, exist_ok=True)
        data = sorted(rows.values(), key=lambda r: (r.get("segments.date") or "", str(r.get("campaign.id"))))
        (gout / f"{cid}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"google {cid}: {len(data)} рядків", file=sys.stderr)
    aout = pathlib.Path(a.out_ga4)
    for (prop, kind), reps in ga4_reports.items():
        aout.mkdir(parents=True, exist_ok=True)
        (aout / f"{prop}_{kind}.json").write_text(json.dumps(reps, ensure_ascii=False), encoding="utf-8")
        print(f"ga4 {prop}_{kind}: {len(reps)} звіт(ів)", file=sys.stderr)


if __name__ == "__main__":
    main()

"""Витягує відповіді Meta Ads MCP (ads_get_ad_entities з time_increment=1)
із транскрипту сесії Claude Code (*.jsonl) і зберігає як raw/meta/{account_id}.json.

Використання:
    python scripts/extract_mcp_dump.py <transcript.jsonl> [<transcript2.jsonl> ...] --out raw/meta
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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("transcripts", nargs="+")
    ap.add_argument("--out", default="raw/meta")
    a = ap.parse_args()

    calls = {}  # tool_use_id -> input
    rows_by_acc = {}
    for t in a.transcripts:
        for rec in iter_records(t):
            msg = rec.get("message") or {}
            content = msg.get("content")
            if not isinstance(content, list):
                continue
            for c in content:
                if c.get("type") == "tool_use" and c.get("name", "").endswith("ads_get_ad_entities"):
                    calls[c["id"]] = c["input"]
                elif c.get("type") == "tool_result" and c.get("tool_use_id") in calls:
                    inp = calls[c["tool_use_id"]]
                    if str(inp.get("time_increment")) != "1" or inp.get("level") != "campaign":
                        continue
                    body = c.get("content")
                    if isinstance(body, list):
                        body = "".join(x.get("text", "") for x in body if isinstance(x, dict))
                    m = re.search(r"Full output saved to: (\S+)", body or "")
                    if m and pathlib.Path(m.group(1)).exists():
                        body = pathlib.Path(m.group(1)).read_text(encoding="utf-8")
                    try:
                        payload = json.loads(body)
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
        print(f"{acc}: {len(data)} рядків", file=sys.stderr)


if __name__ == "__main__":
    main()

from src.insights import InsightReport, invalid_numbers

PAYLOAD = {"date": "2026-12-13", "kpi_table": [{"metric": "roas", "yesterday": 3.64, "avg_7d": 5.94, "delta": -0.39},
                                               {"metric": "spend", "yesterday": 1240.37}],
           "flags": [{"details": ["витрати 1 091 проти медіани 155 (+64%)"]}]}


def test_numbers_from_payload_pass():
    text = "2026-12-13 ROAS 3.64 проти 5.94 (−39%), витрати 1240.37 (≈1240), 1 091 і +64%, 2 дні поспіль"
    assert invalid_numbers(text, PAYLOAD) == []


def test_invented_numbers_fail():
    assert invalid_numbers("без цієї кампанії ROAS був би 4.5", PAYLOAD) == ["4.5"]
    assert invalid_numbers("втратили 2 300 доходу", PAYLOAD) == ["2 300"]


def test_sample_insights_valid():
    import json
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[1] / "reports"
    for name in ["client_a_2026-12-13", "client_a_2026-12-13_weekly"]:
        ins = InsightReport.model_validate_json((root / "insights" / f"{name}.json").read_text(encoding="utf-8"))
        payload = json.loads((root / "payloads" / f"{name}.json").read_text(encoding="utf-8"))
        assert invalid_numbers(ins.model_dump(), payload) == [], name

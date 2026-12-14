import datetime as dt
import sys
import pathlib

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from src.anomalies import complete_days  # noqa: E402
from src.config import load_clients, load_rules  # noqa: E402
from src.metrics import add_metrics, pacing  # noqa: E402
from src.normalize import build_fact  # noqa: E402

DATE = dt.date(2026, 12, 13)


@pytest.fixture(scope="session")
def rules():
    return load_rules()


@pytest.fixture(scope="session")
def clients():
    return load_clients("config/clients.yaml")[0]


@pytest.fixture(scope="session")
def prepared(clients):
    """client_id -> (df з метриками, attribution, pacing)."""
    out = {}
    for cid, c in clients.items():
        fact, att = build_fact(c, DATE - dt.timedelta(days=59), DATE)
        df = add_metrics(complete_days(fact), c)
        out[cid] = (df, att, pacing(df, DATE, c["targets"]["monthly_budget"]), fact)
    return out

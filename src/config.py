"""Завантаження config/*.yaml з підстановкою ${ENV_VAR}."""
from __future__ import annotations

import os
import pathlib
import re

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
_ENV = re.compile(r"\$\{([A-Z0-9_]+)\}")


def _expand(v):
    if isinstance(v, str):
        return _ENV.sub(lambda m: os.environ.get(m.group(1), ""), v)
    if isinstance(v, dict):
        return {k: _expand(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_expand(x) for x in v]
    return v


def load_yaml(path: str | pathlib.Path) -> dict:
    p = pathlib.Path(path)
    if not p.is_absolute():
        p = ROOT / p
    with open(p, encoding="utf-8") as f:
        return _expand(yaml.safe_load(f))


def load_clients(path: str = "config/clients.yaml") -> tuple[dict, dict]:
    """Повертає (clients, defaults). Кожен клієнт доповнюється id та defaults."""
    cfg = load_yaml(path)
    defaults = cfg.get("defaults", {})
    clients = {}
    for cid, c in cfg["clients"].items():
        c = {**c, "id": cid}
        c.setdefault("llm", defaults.get("llm", {}))
        c.setdefault("kpi", {"basis": "orders", "data": "crm"})
        clients[cid] = c
    return clients, defaults


def load_rules(path: str = "config/rules.yaml") -> dict:
    return load_yaml(path)

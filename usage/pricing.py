"""What the recorded tokens would cost at Anthropic's published API prices."""
import json
import re
from pathlib import Path

_TABLE = json.loads((Path(__file__).parent / "pricing.json").read_text(encoding="utf-8"))
MODELS = _TABLE["models"]
CHECKED = _TABLE["_checked"]
LONG_PROMPT = 100_000  # Claude Haiku 5.5 costs more above this prompt size


def normalise(model):
    """'us.anthropic.claude-opus-4-5-20251101-v1:0' and 'claude-opus-4-5[1m]' -> 'claude-opus-4-5'."""
    m = (model or "").lower()
    m = m[m.find("claude-"):] if "claude-" in m else m
    m = re.sub(r"\[.*?\]$", "", m)
    m = re.sub(r"(-v\d+(:\d+)?)$", "", m)
    m = re.sub(r"[-@]\d{8}$", "", m)
    return re.sub(r"^(claude-(?:opus|sonnet)-4)-0$", r"\1", m)


def cost(model, inp, out, cache_read, write_5m, write_1h, searches=0, fast=False, us=False, long_prompt=False):
    """Cost in USD, or None when the model isn't in pricing.json."""
    p = MODELS.get(model)
    if p is None:
        return None
    usd = (inp * p["input"] + out * p["output"] + cache_read * p["cache_read"]
           + write_5m * p["input"] * 1.25 + write_1h * p["input"] * 2) / 1e6
    if fast:
        usd *= p.get("fast", 1)
    if us:
        usd *= _TABLE["us_only_multiplier"]
    if long_prompt:
        usd *= p.get("long_prompt_multiplier", 1)
    return usd + searches * _TABLE["web_search_per_1000"] / 1000

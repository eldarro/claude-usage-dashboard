"""Estimate how much of the subscription's weekly limit went unused.

Anthropic shows the weekly limit only as a percentage, so its size has to be
inferred. Two things each set a minimum for what a full week is worth:
  * the busiest week seen on this computer, since the plan allowed that much
  * usage so far in a week divided by the percentage Claude reports as used
The larger one is used, unless the user enters a figure of their own.

The percentage covers the whole account, while the logs cover one computer. For a
week with a reading, the percentage therefore decides how much was left.
"""
from datetime import datetime, timedelta

WEEK = 7 * 86400
MIN_PERCENT = 5  # readings are whole percents, so small ones are too coarse to scale up


def next_monday(now):
    d = datetime.fromtimestamp(now)
    midnight = d.replace(hour=0, minute=0, second=0, microsecond=0)
    return int((midnight + timedelta(days=7 - d.weekday())).timestamp())


def estimate(usage, readings, own_value, now):
    """usage: [(epoch seconds, USD, tokens)] for everything on this computer.
    readings: {week end: (percent used, time of reading)}, from Claude's usage page."""
    if not usage:
        return None
    first = min(u[0] for u in usage)
    end = max(readings, default=next_monday(now))
    end += ((now - end) // WEEK + 1) * WEEK  # the week that contains now
    weeks = []
    while end > first:
        start = end - WEEK
        weeks.append({"start": start, "end": end, "usd": sum(u[1] for u in usage if start <= u[0] < end)})
        end = start
    weeks.reverse()

    value, basis = max(w["usd"] for w in weeks), "peak"
    for week_end, (percent, read_at) in readings.items():
        if percent >= MIN_PERCENT:
            used = sum(u[1] for u in usage if week_end - WEEK <= u[0] < min(read_at, week_end))
            if used / (percent / 100) > value:
                value, basis = used / (percent / 100), "reading"
    if own_value:
        value, basis = own_value, "yours"

    for w in weeks:
        # Count only time that has passed since the first use on this computer.
        w["from"], w["to"] = max(w["start"], first), min(w["end"], now)
        passed = max(0, w["to"] - w["from"]) / WEEK
        unused = value * passed - w["usd"]
        w["percent"] = next((p for e, (p, _) in readings.items() if abs(e - w["end"]) < 3600), None)
        if w["percent"] is not None:
            unused = min(unused, value * (passed - w["percent"] / 100))
        w["unused"] = round(max(0.0, unused), 4)
        w["usd"] = round(w["usd"], 4)
    usd, tokens = sum(u[1] for u in usage), sum(u[2] for u in usage)
    return {"weekly_value": round(value, 2), "basis": basis, "weeks": weeks,
            "tokens_per_usd": tokens / usd if usd else 0}

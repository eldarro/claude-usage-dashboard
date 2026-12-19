"""Claude's own weekly limit percentages, one set per plan week.

Anthropic counts the limit for the whole account and shows it only as a percentage.
The dashboard keeps that number as it is. It isn't added up over computers, because it
already covers all of them, and it isn't turned into dollars or tokens, because some
models use up the limit faster than others.
"""
WEEK = 7 * 86400


def weeks(readings, fable, now):
    """[{"start", "end", "percent", "fable", "read_at"}] from the first week with a reading to the current one.

    readings and fable: {week end: [percent used, time of reading]}. Weeks without a reading have percent None."""
    found = []
    for source, name in ((readings, "percent"), (fable, "fable")):
        for end, (percent, read_at) in source.items():
            end = int(end)
            week = next((w for w in found if abs(w["end"] - end) < 3600), None)
            if not week:
                week = {"start": end - WEEK, "end": end, "percent": None, "fable": None, "read_at": 0, "percent_at": 0, "fable_at": 0}
                found.append(week)
            if read_at >= week[name + "_at"]:
                week.update({name: percent, name + "_at": read_at, "read_at": max(read_at, week["read_at"])})
    result = []

    def fill(until):
        while result and until - result[-1]["end"] > 0:
            end = result[-1]["end"] + WEEK
            result.append({"start": end - WEEK, "end": end, "percent": None, "fable": None, "read_at": None})

    for week in sorted(found, key=lambda w: w["end"]):
        fill(week["end"] - WEEK * 1.5)
        result.append({k: week[k] for k in ("start", "end", "percent", "fable", "read_at")})
    fill(now + 1)
    return result

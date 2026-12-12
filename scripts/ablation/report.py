"""The markdown report: the judge's win rate, the hard-check pass rate for each arm, and the worst examples."""

from __future__ import annotations

from checks import CHECKLIST, CORE, passed


def _rate(values: list[bool | None]) -> str:
    vals = [v for v in values if v is not None]
    return f"{sum(vals)}/{len(vals)} ({100 * sum(vals) / len(vals):.0f}%)" if vals else "n/a"


def build(results: dict, calibration: dict | None, title: str, real: bool) -> str:
    """results: case id -> {"case", "on": {"record", "checks"}, "off": {...}, "judge": {...} or None}."""
    lines = [f"# {title}", ""]
    lines.append("Real run on your Claude subscription." if real else
                 "**Dry run** on fake CLIs: no model was called. The numbers only show the harness works.")
    lines.append("")
    done = {k: v for k, v in results.items() if "on" in v and "off" in v}
    lines.append(f"Cases run in both arms: {len(done)} of {len(results)}.")
    lines.append("")

    # judge
    lines += ["## Blind judge", ""]
    if calibration:
        lines.append(f"Calibration: the judge agreed with your labels on {calibration['agree']} of "
                     f"{calibration['labeled']} pairs" + (" (trusted)." if calibration["trusted"] else
                                                          " (**not trusted**: treat its verdicts as a hint only)."))
    else:
        lines.append("Calibration: **not done yet** (`run.py calibrate`), so treat the judge's verdicts as a hint only.")
    verdicts = [v["judge"]["better"] for v in done.values() if v.get("judge")]
    on, off, tie = verdicts.count("on"), verdicts.count("off"), verdicts.count("tie")
    other = len(verdicts) - on - off - tie
    decided = on + off
    lines.append("")
    lines.append(f"Checklist on won {on}, checklist off won {off}, ties {tie}" + (f", no verdict {other}" if other else "")
                 + (f". Win rate for the checklist: {100 * on / decided:.0f}% of decided cases." if decided else "."))
    lines.append("")

    # hard checks
    lines += ["## Hard checks (scored by code)", "", "| Check | Checklist on | Checklist off |", "|---|---|---|"]
    for name in CORE + CHECKLIST:
        lines.append(f"| {name}{' (core)' if name in CORE else ''} | "
                     f"{_rate([v['on']['checks'][name]['ok'] for v in done.values()])} | "
                     f"{_rate([v['off']['checks'][name]['ok'] for v in done.values()])} |")
    lines.append(f"| **all core checks** | {_rate([passed(v['on']['checks'], CORE) for v in done.values()])} | "
                 f"{_rate([passed(v['off']['checks'], CORE) for v in done.values()])} |")
    lines.append(f"| **every check** | {_rate([passed(v['on']['checks']) for v in done.values()])} | "
                 f"{_rate([passed(v['off']['checks']) for v in done.values()])} |")
    lines.append("")

    # per case
    lines += ["## By case", "", "| Case | On: failed checks | Off: failed checks | Judge |", "|---|---|---|---|"]
    for cid, v in done.items():
        fails = {arm: ", ".join(n for n, c in v[arm]["checks"].items() if c["ok"] is False) or "none" for arm in ("on", "off")}
        j = v.get("judge") or {}
        lines.append(f"| {cid} | {fails['on']} | {fails['off']} | {j.get('better', '-')} |")
    lines.append("")

    # worst examples
    lines += ["## Worst examples", ""]
    runs = []
    for cid, v in done.items():
        for arm in ("on", "off"):
            core_fails = [n for n in CORE if v[arm]["checks"][n]["ok"] is False]
            all_fails = [n for n, c in v[arm]["checks"].items() if c["ok"] is False]
            runs.append((len(core_fails), len(all_fails), cid, arm))
    runs.sort(reverse=True)
    shown = 0
    for core_n, all_n, cid, arm in runs:
        if not all_n or shown >= 6:
            break
        shown += 1
        v = done[cid][arm]
        lines.append(f"### {cid}, checklist {arm}: {all_n} failed check(s), {core_n} of them core")
        lines.append("")
        for n, c in v["checks"].items():
            if c["ok"] is False:
                lines.append(f"- **{n}**: {c['why'] or 'failed'}")
        last = v["record"]["messages"][-1]
        lines.append("")
        lines.append(f"> Last reply: {' '.join(last['reply'].split())[:500]}")
        lines.append("")
    if not shown:
        lines.append("No run failed a check.")
        lines.append("")
    losses = [(cid, v["judge"]) for cid, v in done.items() if (v.get("judge") or {}).get("better") == "off"]
    if losses:
        lines += ["### Where the judge preferred checklist off", ""]
        for cid, j in losses:
            lines.append(f"- **{cid}**: {j['reason']}")
        lines.append("")
    return "\n".join(lines)

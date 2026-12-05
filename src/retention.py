"""Audience-retention planning and analysis.

``minute_map`` builds the pacing skeleton for a video of a given length
(hook, setup, build, re-hooks, back half, payoff). ``analyse_retention``
turns raw retention points into dips, spikes and a verdict the learning
loop can act on.
"""

from __future__ import annotations


def minute_map(length_sec) -> list:
    """Return the pacing map for a video of ``length_sec`` seconds.

    Each entry is ``{"start_sec": int, "label": str, "job": str}``. The
    re-hook and back-half positions scale with the video length so the
    same map works for Shorts-length and long-form videos.
    """
    try:
        length = int(length_sec)
    except (TypeError, ValueError):
        length = 540
    length = max(length, 30)

    third = length // 3
    two_thirds = (2 * length) // 3
    payoff_start = length - min(30, max(5, length // 4))

    raw = [
        {
            "start_sec": 0,
            "label": "Hook (0-5s)",
            "job": "Stop the scroll: state the payoff and the stakes in the first 5 seconds.",
        },
        {
            "start_sec": 5,
            "label": "Setup (0-1 min)",
            "job": "Set up the central question and promise exactly what the viewer will learn.",
        },
        {
            "start_sec": 60,
            "label": "Build (1-3 min)",
            "job": "Deliver the first real insight fast and open a curiosity loop that must be closed later.",
        },
        {
            "start_sec": min(180, third),
            "label": "Re-hook (~3 min)",
            "job": "Re-hook before attention fades: a surprising fact, a twist, or a new open loop.",
        },
        {
            "start_sec": max(third + 1, 181) if length > 360 else third + 1,
            "label": "Deep dive (3-6 min)",
            "job": "Go deeper than any competing video: the evidence, the mechanism, the numbers.",
        },
        {
            "start_sec": min(360, two_thirds),
            "label": "Re-hook (~6 min)",
            "job": "Second re-hook: the biggest surprise so far, teased payoff, raise the stakes again.",
        },
        {
            "start_sec": two_thirds,
            "label": "Back half",
            "job": "Escalate towards the payoff: close open loops one by one, keep the biggest for last.",
        },
        {
            "start_sec": payoff_start,
            "label": "Payoff (final 30s)",
            "job": "Deliver the payoff, recap the one thing to remember, then the subscribe call to action.",
        },
    ]

    # Keep only segments inside the video, in order, one per start second.
    seen = set()
    segments = []
    for entry in sorted(raw, key=lambda item: item["start_sec"]):
        start = entry["start_sec"]
        if start >= length or start in seen:
            continue
        seen.add(start)
        segments.append(entry)

    # The payoff must always be the final segment.
    if segments and segments[-1]["label"] != "Payoff (final 30s)":
        segments.append(
            {
                "start_sec": payoff_start,
                "label": "Payoff (final 30s)",
                "job": "Deliver the payoff, recap the one thing to remember, then the subscribe call to action.",
            }
        )
    if not segments:  # pragma: no cover - length is clamped to >= 30 above
        segments = [
            {
                "start_sec": 0,
                "label": "Hook (0-5s)",
                "job": "Stop the scroll: state the payoff and the stakes in the first 5 seconds.",
            }
        ]
    return segments


def analyse_retention(points) -> dict:
    """Analyse retention points ``[{sec, pct}]`` into dips, spikes, verdict.

    A dip is a drop of 8+ percentage points versus the previous point; a
    spike is a rise of 5+ points. The verdict is one of ``strong``,
    ``needs work``, ``weak`` or ``no data``.
    """
    if not points:
        return {"dips": [], "spikes": [], "verdict": "no data"}

    ordered = sorted(
        (p for p in points if isinstance(p, dict) and "sec" in p and "pct" in p),
        key=lambda p: p["sec"],
    )
    if not ordered:
        return {"dips": [], "spikes": [], "verdict": "no data"}

    dips = []
    spikes = []
    for previous, current in zip(ordered, ordered[1:]):
        try:
            change = float(current["pct"]) - float(previous["pct"])
        except (TypeError, ValueError):
            continue
        if change <= -8:
            dips.append(
                {
                    "sec": int(current["sec"]),
                    "drop_pct": round(-change, 1),
                    "from_pct": float(previous["pct"]),
                    "to_pct": float(current["pct"]),
                }
            )
        elif change >= 5:
            spikes.append(
                {
                    "sec": int(current["sec"]),
                    "rise_pct": round(change, 1),
                    "from_pct": float(previous["pct"]),
                    "to_pct": float(current["pct"]),
                }
            )

    try:
        final_pct = float(ordered[-1]["pct"])
        first_pct = float(ordered[0]["pct"])
    except (TypeError, ValueError):
        final_pct = 0.0
        first_pct = 0.0

    if final_pct >= 50 and not dips:
        verdict = "strong"
    elif final_pct < 30 or (dips and final_pct < 40):
        verdict = "weak"
    elif dips:
        worst = max(dips, key=lambda d: d["drop_pct"])
        verdict = "needs work - fix dip at {}s (down {}pts)".format(
            worst["sec"], worst["drop_pct"]
        )
    elif final_pct >= 40:
        verdict = "strong"
    else:
        verdict = "needs work - lift late retention above 40%"

    return {
        "dips": dips,
        "spikes": spikes,
        "verdict": verdict,
        "start_pct": first_pct,
        "end_pct": final_pct,
    }

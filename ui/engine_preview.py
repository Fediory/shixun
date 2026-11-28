"""Read-only scheduling preview backed by the supplied member A engine."""
from copy import deepcopy
from datetime import datetime


def load_sample():
    from engine.database import load_demo_state

    return load_demo_state()


def summarize(state):
    from engine.api import calculate_metrics, detect_gaps

    return detect_gaps(state), calculate_metrics(state)


def preview_candidate(state, candidate):
    from engine.api import validate_assignment

    assignment = candidate["assignment"]
    checked = validate_assignment(state, assignment)
    if not checked["valid"]:
        return None, checked["violations"]

    result = deepcopy(state)
    result["shifts"].append(dict(assignment, id="replacement-engine-preview", status="confirmed"))
    return result, []


def violation_text(violation):
    if violation["code"] == "WEEKLY_HOURS_EXCEEDED":
        evidence = violation["evidence"]
        return (
            f"本周已排 {evidence['current_hours']:g} 小时，补班后达 "
            f"{evidence['projected_hours']:g} 小时，上限 {evidence['limit_hours']:g} 小时"
        )
    return violation["message"]


def display_period(row):
    start = datetime.fromisoformat(row["start_at"]).strftime("%H:%M")
    end = datetime.fromisoformat(row["end_at"]).strftime("%H:%M")
    return f"{start}–{end}"

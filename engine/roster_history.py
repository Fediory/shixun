"""Display-only work history for workspaces created with a shorter roster."""

from datetime import date, datetime, timedelta

from .hours import interval


def restore_workspace_week(state):
    """Record which missing days can be displayed using existing completed work."""
    if "historical_roster_dates" in state:
        return False
    as_of = datetime.fromisoformat(state["as_of"])
    anchor = date.fromisoformat(state["snapshots"]["scope"]["start_at"][:10])
    monday = anchor - timedelta(days=anchor.weekday())
    planned = {row["start_at"][:10] for row in state["rules"]["coverage_requirements"]}
    days = set()
    for row in state["worked_time"]:
        day = date.fromisoformat(row["start_at"][:10])
        if monday <= day < monday + timedelta(days=7) and day.isoformat() not in planned:
            if interval(row)[1] <= as_of:
                days.add(day.isoformat())
    if not days:
        return False
    state["historical_roster_dates"] = sorted(days)
    return True


def historical_shifts(state, store_id=None):
    """Project completed work without inventing a role or changing weekly hours."""
    days = set(state.get("historical_roster_dates", []))
    if not days:
        return []
    employees = {row["id"]: row for row in state["employees"]}
    as_of = datetime.fromisoformat(state["as_of"])
    rows = []
    for index, row in enumerate(state["worked_time"]):
        if row["start_at"][:10] not in days or interval(row)[1] > as_of:
            continue
        home = row.get("store_id") or employees[row["employee_id"]]["store_id"]
        if store_id is None or home == store_id:
            rows.append(dict(row, id=f"history-{index}", store_id=home,
                             role="historical_work", status="completed"))
    return rows

"""Prepare factual candidate evidence and validate an optional model plan."""

from datetime import datetime, timedelta

from .llm_client import get_default_model_client


MODEL_CANDIDATE_LIMIT = 20


def _window(row):
    if "start_at" in row and "end_at" in row:
        return datetime.fromisoformat(row["start_at"]), datetime.fromisoformat(row["end_at"])
    day = datetime.fromisoformat(row["date"])
    return day + timedelta(hours=row["start"]), day + timedelta(hours=row["end"])


def _employee_id(row):
    return row.get("employee_id") or row.get("employee")


def candidate_evidence(state, gap, candidates):
    """Use recorded shifts as workload and role-experience evidence."""
    start, end = _window(gap)
    demand = [row for row in state.get("rules", {}).get("coverage_requirements", [])
              if row.get("store_id") == gap.get("store_id")
              and _window(row)[0] < end and start < _window(row)[1]]
    peak_staff = max((sum(row.get("required", {}).values()) for row in demand), default=None)
    people = {row["id"]: row for row in state.get("employees", []) if "id" in row}
    evidence = []
    for candidate in candidates:
        employee_id = candidate["employee_id"]
        previous = []
        role_shifts = 0
        workload = []
        for shift in state.get("shifts", []):
            if _employee_id(shift) != employee_id or shift.get("status") in ("cancelled", "rejected"):
                continue
            shift_start, shift_end = _window(shift)
            if shift.get("role") == gap.get("role") and shift_end <= start:
                role_shifts += 1
            if shift_end <= start:
                previous.append(shift_end)
            if shift_start < start and shift_end > start - timedelta(days=7):
                workload.append((max(shift_start, start - timedelta(days=7)), min(shift_end, start)))
        for worked in state.get("worked_time", []):
            if _employee_id(worked) != employee_id:
                continue
            worked_start, worked_end = _window(worked)
            if worked_end <= start:
                previous.append(worked_end)
            if worked_start < start and worked_end > start - timedelta(days=7):
                workload.append((max(worked_start, start - timedelta(days=7)), min(worked_end, start)))
        merged = []
        for left, right in sorted(workload):
            if merged and left <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(right, merged[-1][1]))
            else:
                merged.append((left, right))
        recent_hours = sum((right - left).total_seconds() / 3600 for left, right in merged)
        rest = (start - max(previous)).total_seconds() / 3600 if previous else None
        evidence.append({
            "employee_id": employee_id,
            "cost_cents": candidate.get("cost", 0),
            "weekly_hours": candidate.get("weekly_hours", 0),
            "weekly_limit": state.get("rules", {}).get("weekly_limits", {}).get(
                people.get(employee_id, {}).get("employment_type")),
            "recent_7_day_hours": round(recent_hours, 1),
            "rest_hours": round(rest, 1) if rest is not None else None,
            "prior_role_shifts": role_shifts,
            "skills": people.get(employee_id, {}).get("skills", []),
            "certifications": people.get(employee_id, {}).get("certifications", []),
        })
    return {"gap": {"store_id": gap.get("store_id"), "role": gap.get("role"),
                    "start_at": start.isoformat(), "end_at": end.isoformat(),
                    "peak_required_staff": peak_staff},
            "candidates": evidence}


def plan_candidates(state, gap, candidates, model_client=None):
    """Return an ordered plan; reject incomplete or invented model rankings."""
    baseline = sorted(candidates, key=lambda row: (
        row.get("cost", 0), row.get("weekly_hours", 0), row["employee_id"]))
    limited = baseline[:MODEL_CANDIDATE_LIMIT]
    evidence = candidate_evidence(state, gap, limited)
    plan = {"source": "rules", "reason": "按补班费用、周工时排序",
            "candidate_ids": [row["employee_id"] for row in baseline],
            "baseline_ids": [row["employee_id"] for row in baseline],
            "evidence": evidence}
    client = model_client if model_client is not None else get_default_model_client()
    if client is None or len(limited) < 2:
        return baseline, plan
    try:
        response = client.rank_candidates(evidence)
        rows = response.get("ranking")
        expected = {row["employee_id"] for row in limited}
        if (not isinstance(rows, list) or len(rows) != len(limited)
                or any(not isinstance(row, dict) or not isinstance(row.get("reason"), str)
                       or not row["reason"].strip() for row in rows)):
            raise ValueError("候选顺序或理由不完整")
        ids = [row.get("employee_id") for row in rows]
        if len(set(ids)) != len(ids) or set(ids) != expected:
            raise ValueError("候选员工与合规名单不一致")
        by_id = {row["employee_id"]: row for row in limited}
        ordered = [dict(by_id[row["employee_id"]], plan_reason=row["reason"].strip()[:200])
                   for row in rows] + baseline[MODEL_CANDIDATE_LIMIT:]
        plan.update(source="model", reason=str(response.get("summary", "模型综合候选指标排序"))[:300],
                    candidate_ids=[row["employee_id"] for row in ordered],
                    model_response={"ranking": rows, "summary": response.get("summary", "")})
        return ordered, plan
    except Exception as error:
        plan["reason"] = "模型排序不可用，按补班费用、周工时排序"
        plan["model_error"] = type(error).__name__
        return baseline, plan

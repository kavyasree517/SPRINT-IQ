import math
from datetime import date, timedelta
from copy import deepcopy

from .allocation import (
    ALLOCATION_WEIGHTS,
    PRIORITY_SUITABILITY,
    _hours,
    candidate_score,
    count_working_days,
    member_workload,
    parse_skills,
    skill_match_score,
    sprint_capacity,
)
from .risk_analysis import build_risk_alerts


class SimProject:
    def __init__(self, id, name, status="active", owner_id=None):
        self.id = id
        self.name = name
        self.status = status
        self.owner_id = owner_id


class SimSprint:
    def __init__(self, id, name, project, start_date, end_date, status="active", sprint_goal=None):
        self.id = id
        self.name = name
        self.project = project
        self.project_id = project.id
        self.start_date = start_date
        self.end_date = end_date
        self.status = status
        self.sprint_goal = sprint_goal
        self.tasks = []


class SimMember:
    def __init__(self, id, name, email="", skills="", available_hours=0.0, daily_capacity=0.0, user_id=None):
        self.id = id
        self.name = name
        self.email = email
        self.skills = skills or ""
        self.available_hours = float(available_hours or 0)
        self.daily_capacity = float(daily_capacity or 0)
        self.user_id = user_id
        self.assignments = []


class SimTask:
    def __init__(
        self,
        id,
        title,
        description="",
        required_skills="",
        priority="medium",
        status="todo",
        estimated_hours=0.0,
        actual_hours=0.0,
        due_date=None,
        sprint=None,
        project=None,
    ):
        self.id = id
        self.title = title
        self.description = description or ""
        self.required_skills = required_skills or ""
        self.priority = priority or "medium"
        self.status = status or "todo"
        self.estimated_hours = float(estimated_hours or 0)
        self.actual_hours = float(actual_hours or 0)
        self.due_date = due_date
        self.sprint = sprint
        self.sprint_id = sprint.id if sprint else None
        self.project = project or (sprint.project if sprint else None)
        self.project_id = self.project.id if self.project else None
        self.assignments = []
        self.allocation_rejections = []

    @property
    def parent_project(self):
        return self.project or (self.sprint.project if self.sprint else None)


class SimAssignment:
    def __init__(self, task, team_member, assigned_hours=0.0):
        self.task = task
        self.task_id = task.id
        self.team_member = team_member
        self.team_member_id = team_member.id
        self.assigned_hours = float(assigned_hours or 0)


def create_simulation_environment(sprint, tasks, members):
    """
    Creates an isolated in-memory deep copy of sprint, tasks, and members.
    Live database models are never mutated during simulation.
    """
    sim_project = SimProject(
        id=sprint.project.id,
        name=sprint.project.name,
        status=sprint.project.status,
        owner_id=sprint.project.owner_id,
    )
    sim_sprint = SimSprint(
        id=sprint.id,
        name=sprint.name,
        project=sim_project,
        start_date=sprint.start_date,
        end_date=sprint.end_date,
        status=sprint.status,
        sprint_goal=sprint.sprint_goal,
    )

    members_map = {}
    for m in members:
        sim_m = SimMember(
            id=m.id,
            name=m.name,
            email=m.email,
            skills=m.skills,
            available_hours=m.available_hours,
            daily_capacity=m.daily_capacity,
            user_id=m.user_id if hasattr(m, "user_id") else None,
        )
        members_map[m.id] = sim_m

    tasks_map = {}
    for t in tasks:
        sim_t = SimTask(
            id=t.id,
            title=t.title,
            description=t.description,
            required_skills=t.required_skills,
            priority=t.priority,
            status=t.status,
            estimated_hours=t.estimated_hours,
            actual_hours=t.actual_hours,
            due_date=t.due_date,
            sprint=sim_sprint,
            project=sim_project,
        )
        sim_sprint.tasks.append(sim_t)
        tasks_map[t.id] = sim_t

    # Reconstruct assignments
    for t in tasks:
        sim_t = tasks_map[t.id]
        for a in t.assignments:
            if a.team_member_id in members_map:
                sim_m = members_map[a.team_member_id]
                sim_a = SimAssignment(
                    task=sim_t,
                    team_member=sim_m,
                    assigned_hours=a.assigned_hours,
                )
                sim_t.assignments.append(sim_a)
                sim_m.assignments.append(sim_a)

    return sim_sprint, list(tasks_map.values()), list(members_map.values())


def evaluate_state(sprint, tasks, members, as_of=None):
    """
    Calculates workloads, aggregate metrics, and risk alerts for a given state.
    """
    workloads = [member_workload(m, sprint) for m in members]
    total_capacity = round(sum(w["capacity"] for w in workloads), 2)
    total_allocated = round(sum(w["allocated"] for w in workloads), 2)
    overall_utilization = (
        round(100.0 * total_allocated / total_capacity, 2)
        if total_capacity > 0
        else (100.0 if total_allocated > 0 else 0.0)
    )
    overloaded_count = sum(1 for w in workloads if w["classification"] == "overloaded")
    underutilized_count = sum(1 for w in workloads if w["classification"] == "underutilized")
    balanced_count = sum(1 for w in workloads if w["classification"] == "balanced")

    risks = build_risk_alerts([sprint], tasks, members, as_of=as_of or date.today())

    return {
        "workloads": workloads,
        "risks": risks,
        "total_capacity": total_capacity,
        "total_allocated": total_allocated,
        "total_remaining": round(total_capacity - total_allocated, 2),
        "overall_utilization": overall_utilization,
        "overloaded_count": overloaded_count,
        "underutilized_count": underutilized_count,
        "balanced_count": balanced_count,
    }


def compare_states(baseline, simulated):
    """
    Compares baseline state vs simulated state, detecting workload deltas,
    new risks, resolved risks, and an overall verdict.
    """
    cap_diff = round(simulated["total_capacity"] - baseline["total_capacity"], 2)
    alloc_diff = round(simulated["total_allocated"] - baseline["total_allocated"], 2)
    util_diff = round(simulated["overall_utilization"] - baseline["overall_utilization"], 2)
    overload_diff = simulated["overloaded_count"] - baseline["overloaded_count"]

    # Compare risks by unique signature
    def risk_sig(r):
        return (r["risk_type"], r.get("task_id"), r.get("team_member_id"))

    base_sig_map = {risk_sig(r): r for r in baseline["risks"]}
    sim_sig_map = {risk_sig(r): r for r in simulated["risks"]}

    new_risks = [r for sig, r in sim_sig_map.items() if sig not in base_sig_map]
    resolved_risks = [r for sig, r in base_sig_map.items() if sig not in sim_sig_map]

    # Member-level differences
    member_workload_diffs = []
    base_wm = {w["member_id"]: w for w in baseline["workloads"]}
    for sim_w in simulated["workloads"]:
        bw = base_wm.get(sim_w["member_id"])
        if bw:
            member_workload_diffs.append({
                "member_id": sim_w["member_id"],
                "name": sim_w["member"].name,
                "base_capacity": bw["capacity"],
                "sim_capacity": sim_w["capacity"],
                "base_allocated": bw["allocated"],
                "sim_allocated": sim_w["allocated"],
                "base_utilization": bw["utilization"],
                "sim_utilization": sim_w["utilization"],
                "base_class": bw["classification"],
                "sim_class": sim_w["classification"],
                "utilization_delta": round(sim_w["utilization"] - bw["utilization"], 2),
            })

    # Verdict determination
    if len(resolved_risks) > len(new_risks) and overload_diff <= 0:
        verdict = "improved"
        verdict_badge = "success"
    elif len(new_risks) > len(resolved_risks) or overload_diff > 0:
        verdict = "deteriorated"
        verdict_badge = "danger"
    elif len(resolved_risks) > 0 and len(new_risks) > 0:
        verdict = "mixed"
        verdict_badge = "warning"
    else:
        verdict = "neutral"
        verdict_badge = "secondary"

    return {
        "capacity_diff": cap_diff,
        "allocated_diff": alloc_diff,
        "utilization_diff": util_diff,
        "overload_diff": overload_diff,
        "new_risks": new_risks,
        "resolved_risks": resolved_risks,
        "member_diffs": member_workload_diffs,
        "verdict": verdict,
        "verdict_badge": verdict_badge,
    }


# ─────────────────────────────────────────────────────────────
# 6 SIMULATION SCENARIO RUNNERS
# ─────────────────────────────────────────────────────────────

def run_scenario_1_absence(sprint, tasks, members, member_id, reduction_percent=100.0):
    """
    SCENARIO 1 — Member Absence / Reduced Capacity
    Simulates a team member taking leave (100% absence) or having hours reduced.
    """
    sim_sprint, sim_tasks, sim_members = create_simulation_environment(sprint, tasks, members)
    target_member = next((m for m in sim_members if m.id == member_id), None)
    if not target_member:
        raise ValueError(f"Member with ID {member_id} not found in sprint.")

    baseline = evaluate_state(sim_sprint, sim_tasks, sim_members)

    original_hours = target_member.available_hours
    factor = max(0.0, min(100.0, 100.0 - float(reduction_percent))) / 100.0
    simulated_hours = round(original_hours * factor, 2)
    target_member.available_hours = simulated_hours

    simulated = evaluate_state(sim_sprint, sim_tasks, sim_members)
    comparison = compare_states(baseline, simulated)

    summary = (
        f"Simulating {reduction_percent:.0f}% reduction in {target_member.name}'s available hours "
        f"({original_hours:.1f}h → {simulated_hours:.1f}h). Total sprint capacity drops by "
        f"{abs(comparison['capacity_diff']):.1f}h."
    )

    return {
        "scenario_id": 1,
        "scenario_name": "Member Absence / Reduced Capacity",
        "sprint_id": sprint.id,
        "project_id": sprint.project_id,
        "summary": summary,
        "parameters": {
            "member_id": member_id,
            "member_name": target_member.name,
            "reduction_percent": reduction_percent,
            "original_hours": original_hours,
            "simulated_hours": simulated_hours,
        },
        "baseline": baseline,
        "simulated": simulated,
        "comparison": comparison,
        "can_apply": True,
        "actionable_data": {
            "type": "update_member_capacity",
            "member_id": member_id,
            "new_available_hours": simulated_hours,
        },
    }


def run_scenario_2_scope_creep(sprint, tasks, members, inflation_percent=25.0, task_scope="all", selected_task_id=None):
    """
    SCENARIO 2 — Scope Creep / Task Effort Inflation
    Simulates an unexpected increase in estimated task effort (e.g. 25% or 50%).
    Supports all tasks, critical tasks only, or a specific task.
    """
    sim_sprint, sim_tasks, sim_members = create_simulation_environment(sprint, tasks, members)
    baseline = evaluate_state(sim_sprint, sim_tasks, sim_members)

    inflation_factor = 1.0 + (float(inflation_percent) / 100.0)
    affected_tasks = []

    for sim_t in sim_tasks:
        if task_scope == "selected" and selected_task_id:
            if sim_t.id != int(selected_task_id):
                continue
        elif task_scope == "critical":
            if sim_t.priority not in ("critical", "high"):
                continue

        old_hours = sim_t.estimated_hours
        new_hours = round(old_hours * inflation_factor, 2)
        sim_t.estimated_hours = new_hours

        # Update assignment hours proportionally
        for a in sim_t.assignments:
            a.assigned_hours = round(a.assigned_hours * inflation_factor, 2)

        affected_tasks.append({
            "task_id": sim_t.id,
            "title": sim_t.title,
            "old_hours": old_hours,
            "new_hours": new_hours,
            "delta": round(new_hours - old_hours, 2),
        })

    simulated = evaluate_state(sim_sprint, sim_tasks, sim_members)
    comparison = compare_states(baseline, simulated)

    summary = (
        f"Simulating {inflation_percent:.0f}% scope inflation across {len(affected_tasks)} task(s) ({task_scope}). "
        f"Total committed effort increases by {comparison['allocated_diff']:.1f}h."
    )

    return {
        "scenario_id": 2,
        "scenario_name": "Scope Creep / Task Effort Inflation",
        "sprint_id": sprint.id,
        "project_id": sprint.project_id,
        "summary": summary,
        "parameters": {
            "inflation_percent": inflation_percent,
            "task_scope": task_scope,
            "selected_task_id": selected_task_id,
            "affected_tasks": affected_tasks,
        },
        "baseline": baseline,
        "simulated": simulated,
        "comparison": comparison,
        "can_apply": len(affected_tasks) > 0,
        "actionable_data": {
            "type": "update_task_effort",
            "updates": [{t["task_id"]: t["new_hours"]} for t in affected_tasks],
        },
    }


def run_scenario_3_reassignment(sprint, tasks, members, task_id, new_member_id):
    """
    SCENARIO 3 — Candidate Reassignment / Swapping
    Simulates reassigning a task to an alternative team member, calculating
    exact allocation score components (skill 40%, capacity 30%, availability 20%, priority 10%).
    """
    sim_sprint, sim_tasks, sim_members = create_simulation_environment(sprint, tasks, members)
    target_task = next((t for t in sim_tasks if t.id == task_id), None)
    new_candidate = next((m for m in sim_members if m.id == new_member_id), None)

    if not target_task or not new_candidate:
        raise ValueError("Task or alternative candidate not found in sprint scope.")

    # Identify current assignee
    current_assignee = target_task.assignments[0].team_member if target_task.assignments else None
    if current_assignee and current_assignee.id == new_candidate.id:
        raise ValueError(f"{new_candidate.name} is already assigned to this task.")

    baseline = evaluate_state(sim_sprint, sim_tasks, sim_members)

    # Calculate Candidate Scores for BOTH candidates before reassignment
    curr_workload = member_workload(current_assignee, sim_sprint) if current_assignee else None
    new_workload = member_workload(new_candidate, sim_sprint)

    curr_score_data = candidate_score(target_task, curr_workload) if curr_workload else None
    new_score_data = candidate_score(target_task, new_workload)

    # Perform in-memory reassignment
    task_effort = target_task.estimated_hours
    if current_assignee:
        current_assignee.assignments = [
            a for a in current_assignee.assignments if a.task_id != target_task.id
        ]
    target_task.assignments = [SimAssignment(task=target_task, team_member=new_candidate, assigned_hours=task_effort)]
    new_candidate.assignments.append(target_task.assignments[0])

    simulated = evaluate_state(sim_sprint, sim_tasks, sim_members)
    comparison = compare_states(baseline, simulated)

    summary = (
        f"Simulating reassignment of '{target_task.title}' ({task_effort:.1f}h) from "
        f"{current_assignee.name if current_assignee else 'Unassigned'} to {new_candidate.name}. "
        f"Candidate score: {new_score_data['score']}/100 (Skill: {new_score_data['skill_match']}%, "
        f"Capacity: {new_score_data['capacity_score']}%)."
    )

    return {
        "scenario_id": 3,
        "scenario_name": "Candidate Reassignment / Swapping",
        "sprint_id": sprint.id,
        "project_id": sprint.project_id,
        "summary": summary,
        "parameters": {
            "task_id": task_id,
            "task_title": target_task.title,
            "effort": task_effort,
            "current_assignee_id": current_assignee.id if current_assignee else None,
            "current_assignee_name": current_assignee.name if current_assignee else "Unassigned",
            "new_member_id": new_member_id,
            "new_member_name": new_candidate.name,
            "current_candidate_score": curr_score_data,
            "new_candidate_score": new_score_data,
        },
        "baseline": baseline,
        "simulated": simulated,
        "comparison": comparison,
        "can_apply": True,
        "actionable_data": {
            "type": "reassign_task",
            "task_id": task_id,
            "old_member_id": current_assignee.id if current_assignee else None,
            "new_member_id": new_member_id,
            "assigned_hours": task_effort,
        },
    }


def run_scenario_4_deadline_compression(sprint, tasks, members, task_id, days_compressed=2):
    """
    SCENARIO 4 — Deadline Compression
    Simulates advancing a task's due date by 2–5 days and evaluates feasibility.
    """
    sim_sprint, sim_tasks, sim_members = create_simulation_environment(sprint, tasks, members)
    target_task = next((t for t in sim_tasks if t.id == task_id), None)
    if not target_task:
        raise ValueError(f"Task with ID {task_id} not found in sprint.")

    if not target_task.due_date:
        raise ValueError(f"Task '{target_task.title}' has no deadline set to compress.")

    baseline = evaluate_state(sim_sprint, sim_tasks, sim_members)

    orig_due = target_task.due_date
    new_due = orig_due - timedelta(days=int(days_compressed))
    target_task.due_date = new_due

    simulated = evaluate_state(sim_sprint, sim_tasks, sim_members)
    comparison = compare_states(baseline, simulated)

    # Check feasibility
    feasibility_notes = []
    if new_due < sim_sprint.start_date:
        feasibility_notes.append("Deadline compressed prior to sprint start date.")
    if new_due < date.today():
        feasibility_notes.append("Deadline is now overdue relative to today.")

    summary = (
        f"Simulating compressing deadline for '{target_task.title}' by {days_compressed} days "
        f"({orig_due} → {new_due})."
    )

    return {
        "scenario_id": 4,
        "scenario_name": "Deadline Compression",
        "sprint_id": sprint.id,
        "project_id": sprint.project_id,
        "summary": summary,
        "parameters": {
            "task_id": task_id,
            "task_title": target_task.title,
            "days_compressed": days_compressed,
            "original_due_date": orig_due.isoformat(),
            "simulated_due_date": new_due.isoformat(),
            "feasibility_notes": feasibility_notes,
        },
        "baseline": baseline,
        "simulated": simulated,
        "comparison": comparison,
        "can_apply": True,
        "actionable_data": {
            "type": "update_due_date",
            "task_id": task_id,
            "new_due_date": new_due.isoformat(),
        },
    }


def run_scenario_5_skill_bottleneck(sprint, tasks, members, member_id, new_skill):
    """
    SCENARIO 5 — Skill Bottleneck / Cross-Skilling
    Simulates adding a new skill to a team member to see if it resolves unassigned/unsuitable tasks.
    """
    sim_sprint, sim_tasks, sim_members = create_simulation_environment(sprint, tasks, members)
    target_member = next((m for m in sim_members if m.id == member_id), None)
    if not target_member:
        raise ValueError(f"Member with ID {member_id} not found.")

    skill_str = (new_skill or "").strip()
    if not skill_str:
        raise ValueError("Skill to add cannot be empty.")

    baseline = evaluate_state(sim_sprint, sim_tasks, sim_members)

    # Calculate candidate scores for unassigned/unsuitable tasks BEFORE adding skill
    pre_scores = {}
    for t in sim_tasks:
        if t.status != "done":
            workload = member_workload(target_member, sim_sprint)
            pre_scores[t.id] = candidate_score(t, workload)

    # Simulate adding skill
    existing_skills = target_member.skills or ""
    updated_skills = f"{existing_skills}, {skill_str}".strip(", ")
    target_member.skills = updated_skills

    simulated = evaluate_state(sim_sprint, sim_tasks, sim_members)
    comparison = compare_states(baseline, simulated)

    # Calculate candidate scores AFTER adding skill and identify improvements
    improved_tasks = []
    for t in sim_tasks:
        if t.status != "done":
            workload = member_workload(target_member, sim_sprint)
            post_score = candidate_score(t, workload)
            pre_score = pre_scores[t.id]
            if post_score["score"] > pre_score["score"] or (not pre_score["eligible"] and post_score["eligible"]):
                improved_tasks.append({
                    "task_id": t.id,
                    "title": t.title,
                    "required_skills": t.required_skills,
                    "old_score": pre_score["score"],
                    "new_score": post_score["score"],
                    "became_eligible": not pre_score["eligible"] and post_score["eligible"],
                })

    summary = (
        f"Simulating adding skill '{skill_str}' to {target_member.name}. "
        f"Improves allocation suitability or eligibility for {len(improved_tasks)} task(s)."
    )

    return {
        "scenario_id": 5,
        "scenario_name": "Skill Bottleneck / Cross-Skilling",
        "sprint_id": sprint.id,
        "project_id": sprint.project_id,
        "summary": summary,
        "parameters": {
            "member_id": member_id,
            "member_name": target_member.name,
            "added_skill": skill_str,
            "improved_tasks": improved_tasks,
        },
        "baseline": baseline,
        "simulated": simulated,
        "comparison": comparison,
        "can_apply": True,
        "actionable_data": {
            "type": "add_member_skill",
            "member_id": member_id,
            "new_skills": updated_skills,
        },
    }


def run_scenario_6_overtime_boost(sprint, tasks, members, boost_percent=15.0, target_member_id=None):
    """
    SCENARIO 6 — Sprint Capacity / Overtime Boost
    Simulates increasing team available hours by 10–20% to mitigate existing risks.
    """
    sim_sprint, sim_tasks, sim_members = create_simulation_environment(sprint, tasks, members)
    baseline = evaluate_state(sim_sprint, sim_tasks, sim_members)

    boost_factor = 1.0 + (float(boost_percent) / 100.0)
    boosted_members = []

    for m in sim_members:
        if target_member_id and m.id != int(target_member_id):
            continue
        old_hours = m.available_hours
        new_hours = round(old_hours * boost_factor, 2)
        m.available_hours = new_hours
        boosted_members.append({
            "member_id": m.id,
            "name": m.name,
            "old_hours": old_hours,
            "new_hours": new_hours,
            "delta": round(new_hours - old_hours, 2),
        })

    simulated = evaluate_state(sim_sprint, sim_tasks, sim_members)
    comparison = compare_states(baseline, simulated)

    summary = (
        f"Simulating {boost_percent:.0f}% capacity boost across {len(boosted_members)} member(s). "
        f"Total capacity increases by {comparison['capacity_diff']:.1f}h."
    )

    return {
        "scenario_id": 6,
        "scenario_name": "Sprint Capacity / Overtime Boost",
        "sprint_id": sprint.id,
        "project_id": sprint.project_id,
        "summary": summary,
        "parameters": {
            "boost_percent": boost_percent,
            "target_member_id": target_member_id,
            "boosted_members": boosted_members,
        },
        "baseline": baseline,
        "simulated": simulated,
        "comparison": comparison,
        "can_apply": len(boosted_members) > 0,
        "actionable_data": {
            "type": "boost_member_capacity",
            "updates": [{bm["member_id"]: bm["new_hours"]} for bm in boosted_members],
        },
    }

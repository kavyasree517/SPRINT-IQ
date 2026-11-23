"""
SprintIQ — Phase C: Sprint Performance Analytics and Reporting Module
Module 3 of the SprintIQ Software Engineering Capstone.

Provides:
1. Deadline Adherence Rate calculation.
2. Workload Balance Percentage & distribution.
3. Sprint Planning Efficiency calculation.
4. Task health (completed, pending, overdue).
5. Velocity and performance trends.
6. CSV report generator.
7. PDF report generator via ReportLab.
"""

from datetime import date, datetime
import io
import csv

from reportlab.lib.pagesizes import letter
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, HRFlowable
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib import colors
from reportlab.lib.units import inch

from app.models import AuditLog, Task, Sprint, Project, TeamMember, ProjectMember
from app.management.allocation import count_working_days, sprint_capacity, _hours


def get_task_completion_date(task):
    """
    Determines the date a completed task was marked 'done'.

    Resolution order:
    1. Explicit `completed_date` or `completed_at` attribute on the Task object
       (e.g., set by testing harnesses or explicit tracking).
    2. AuditLog query for the latest status transition to 'done' or 'task_completed'.
    3. If neither is available, returns None.

    DOCUMENTATION NOTICE:
    Per Phase C specifications, this function NEVER silently substitutes the
    current date for a missing completion timestamp. If a task was marked done
    without an audit log or completion timestamp, its completion date is considered
    unrecorded/unverified.
    """
    if hasattr(task, "completed_date") and task.completed_date:
        return task.completed_date
    if hasattr(task, "completed_at") and task.completed_at:
        dt = task.completed_at
        return dt.date() if hasattr(dt, "date") else dt

    if not task.id:
        return None

    log = (
        AuditLog.query.filter(
            AuditLog.entity_type == "Task",
            AuditLog.entity_id == task.id,
            AuditLog.action.in_(["task_completed", "task_status_updated", "task_updated"]),
        )
        .order_by(AuditLog.created_at.desc())
        .first()
    )
    if log and log.created_at:
        return log.created_at.date()

    return None


def calculate_deadline_adherence(tasks):
    """
    Calculates Deadline Adherence Rate:
    (Completed tasks completed on or before their due dates / Total completed tasks with due dates) * 100

    Rules:
    - Counts only completed tasks (status == 'done') with due_date is not None.
    - Safely returns 0.0 when zero eligible tasks exist.
    - Does NOT substitute current date for missing completion dates.
    """
    eligible_tasks = [t for t in tasks if t.status == "done" and t.due_date is not None]
    total_eligible = len(eligible_tasks)

    if total_eligible == 0:
        return {
            "rate": 0.0,
            "adherent_count": 0,
            "late_count": 0,
            "unrecorded_count": 0,
            "total_eligible": 0,
            "description": "No completed tasks with assigned deadlines.",
        }

    adherent_count = 0
    late_count = 0
    unrecorded_count = 0

    for task in eligible_tasks:
        comp_date = get_task_completion_date(task)
        if comp_date is not None:
            if comp_date <= task.due_date:
                adherent_count += 1
            else:
                late_count += 1
        else:
            # Unrecorded completion date cannot be verified as on/before due date
            unrecorded_count += 1

    rate = round((adherent_count / total_eligible) * 100.0, 1)

    return {
        "rate": rate,
        "adherent_count": adherent_count,
        "late_count": late_count,
        "unrecorded_count": unrecorded_count,
        "total_eligible": total_eligible,
        "description": f"{adherent_count} of {total_eligible} completed tasks met their deadlines.",
    }


def calculate_workload_balance(members, sprints, selected_project=None):
    """
    Calculates Workload Balance Percentage:
    (Active team members with utilization between 70% and 100% / Total active team members) * 100

    Rules:
    - Excludes inactive members (capacity == 0 and allocated == 0).
    - Safely returns 0.0 when no active members exist.
    - Categorizes members:
        * Balanced: 70% <= utilization <= 100%
        * Overloaded: utilization > 100%
        * Underutilized: utilization < 70%
    """
    sprint_ids = {s.id for s in sprints} if sprints else set()

    # Determine project member scope if a project is selected
    project_member_ids = None
    if selected_project:
        project_memberships = ProjectMember.query.filter_by(project_id=selected_project.id).all()
        if project_memberships:
            project_member_ids = {pm.team_member_id for pm in project_memberships}

    member_records = []
    balanced_count = 0
    overloaded_count = 0
    underutilized_count = 0

    for m in members:
        if project_member_ids is not None and m.id not in project_member_ids:
            # Skip members not assigned to this project
            continue

        # Compute capacity across evaluated sprints
        if sprints:
            total_capacity = 0.0
            for s in sprints:
                sc = sprint_capacity(m, s)
                total_capacity += sc["capacity"]
        else:
            total_capacity = _hours(m.available_hours)

        allocated = sum(
            _hours(a.assigned_hours)
            for a in m.assignments
            if (not sprint_ids or (a.task and a.task.sprint_id in sprint_ids))
        )

        # Inactive member check
        if total_capacity == 0.0 and allocated == 0.0:
            continue

        if total_capacity > 0:
            utilization = round((allocated / total_capacity) * 100.0, 1)
        else:
            utilization = 100.0 if allocated > 0 else 0.0

        if utilization > 100.0 or (total_capacity == 0.0 and allocated > 0):
            classification = "overloaded"
            overloaded_count += 1
        elif utilization >= 70.0:
            classification = "balanced"
            balanced_count += 1
        else:
            classification = "underutilized"
            underutilized_count += 1

        member_records.append({
            "member_id": m.id,
            "name": m.name,
            "email": m.email,
            "skills": m.skills or "",
            "capacity": round(total_capacity, 1),
            "allocated": round(allocated, 1),
            "utilization": utilization,
            "classification": classification,
        })

    total_active = len(member_records)
    balance_rate = (
        round((balanced_count / total_active) * 100.0, 1) if total_active > 0 else 0.0
    )

    return {
        "rate": balance_rate,
        "total_active": total_active,
        "balanced_count": balanced_count,
        "overloaded_count": overloaded_count,
        "underutilized_count": underutilized_count,
        "member_records": member_records,
    }


def calculate_planning_efficiency(tasks):
    """
    Calculates Sprint Planning Efficiency:
    Planning Efficiency = max(0, 1 - abs(Estimated Hours - Actual Hours) / Estimated Hours) * 100

    Rules:
    - Uses actual recorded task effort data.
    - Handles missing actual_hours (treated as 0.0) safely.
    - Handles zero estimated effort safely:
        * If estimated == 0 and actual == 0: 100.0% if tasks exist, else 0.0%.
        * If estimated == 0 and actual > 0: 0.0% (unplanned execution).
    """
    total_est = sum(float(t.estimated_hours or 0.0) for t in tasks)
    total_act = sum(float(t.actual_hours or 0.0) for t in tasks)

    if total_est == 0.0:
        if total_act == 0.0:
            rate = 100.0 if tasks else 0.0
        else:
            rate = 0.0
    else:
        variance_ratio = abs(total_est - total_act) / total_est
        rate = max(0.0, round((1.0 - variance_ratio) * 100.0, 1))

    return {
        "rate": rate,
        "total_estimated": round(total_est, 1),
        "total_actual": round(total_act, 1),
        "variance_hours": round(abs(total_est - total_act), 1),
        "formula": "max(0, 1 - abs(Est - Act) / Est) * 100",
    }


def calculate_task_health(tasks):
    """
    Calculates task completion, pending, and overdue counts.
    """
    today = date.today()
    completed = 0
    pending = 0
    overdue = 0

    for t in tasks:
        if t.status == "done":
            completed += 1
        else:
            pending += 1
            if t.due_date and t.due_date < today:
                overdue += 1

    total = len(tasks)
    completion_rate = round((completed / total) * 100.0, 1) if total > 0 else 0.0

    return {
        "total": total,
        "completed": completed,
        "pending": pending,
        "overdue": overdue,
        "completion_rate": completion_rate,
    }


def calculate_velocity_and_trends(sprints, tasks):
    """
    Calculates sprint velocity (done tasks, completed effort) and completion trends.
    """
    sprint_trends = []
    total_velocity_tasks = 0
    total_velocity_hours = 0.0

    for s in sprints:
        s_tasks = [t for t in tasks if t.sprint_id == s.id]
        done_tasks = [t for t in s_tasks if t.status == "done"]
        s_total = len(s_tasks)
        s_done = len(done_tasks)
        s_pct = round(s_done / s_total * 100.0, 1) if s_total > 0 else 0.0
        s_done_hours = sum(float(t.actual_hours or t.estimated_hours or 0.0) for t in done_tasks)

        sprint_trends.append({
            "sprint_id": s.id,
            "name": s.name,
            "project_name": s.project.name if s.project else "N/A",
            "start_date": str(s.start_date),
            "end_date": str(s.end_date),
            "total_tasks": s_total,
            "done_tasks": s_done,
            "completion_pct": s_pct,
            "velocity_hours": round(s_done_hours, 1),
        })

        total_velocity_tasks += s_done
        total_velocity_hours += s_done_hours

    avg_velocity_tasks = (
        round(total_velocity_tasks / len(sprints), 1) if sprints else 0.0
    )
    avg_velocity_hours = (
        round(total_velocity_hours / len(sprints), 1) if sprints else 0.0
    )

    return {
        "sprint_trends": sprint_trends,
        "avg_velocity_tasks": avg_velocity_tasks,
        "avg_velocity_hours": avg_velocity_hours,
    }


def generate_csv_report(project, sprint, metrics_summary, sprint_rows, tasks, member_records):
    """
    Generates a downloadable CSV performance report string.
    """
    output = io.StringIO()
    writer = csv.writer(output)

    # 1. Header Information
    writer.writerow(["SPRINTIQ PERFORMANCE ANALYTICS & SPRINT REPORT"])
    writer.writerow(["Generated At", datetime.now().strftime("%Y-%m-%d %H:%M:%S")])
    writer.writerow(["Project Filter", project.name if project else "All Projects"])
    writer.writerow(["Sprint Filter", sprint.name if sprint else "All Sprints"])
    writer.writerow([])

    # 2. Executive Performance KPIs
    writer.writerow(["--- EXECUTIVE PERFORMANCE KPIS ---"])
    writer.writerow(["Metric", "Value", "Benchmark / Status", "Notes"])
    writer.writerow([
        "Sprint Completion Rate",
        f"{metrics_summary['completion_rate']}%",
        "Target: 100%",
        f"{metrics_summary['completed_tasks']}/{metrics_summary['total_tasks']} tasks finished"
    ])
    writer.writerow([
        "Deadline Adherence Rate",
        f"{metrics_summary['deadline_adherence_rate']}%",
        "Target: >= 85%",
        f"{metrics_summary['adherent_tasks']}/{metrics_summary['eligible_deadline_tasks']} completed tasks on-time"
    ])
    writer.writerow([
        "Workload Balance Percentage",
        f"{metrics_summary['workload_balance_rate']}%",
        "Target: >= 75%",
        f"{metrics_summary['balanced_members']}/{metrics_summary['total_active_members']} active members balanced (70-100%)"
    ])
    writer.writerow([
        "Sprint Planning Efficiency",
        f"{metrics_summary['planning_efficiency_rate']}%",
        "Target: >= 80%",
        f"Est: {metrics_summary['total_estimated']}h, Act: {metrics_summary['total_actual']}h (Variance: {metrics_summary['variance_hours']}h)"
    ])
    writer.writerow([])

    # 3. Task Status Health
    writer.writerow(["--- TASK HEALTH SUMMARY ---"])
    writer.writerow(["Total Tasks", "Completed", "Pending", "Overdue"])
    writer.writerow([
        metrics_summary["total_tasks"],
        metrics_summary["completed_tasks"],
        metrics_summary["pending_tasks"],
        metrics_summary["overdue_tasks"],
    ])
    writer.writerow([])

    # 4. Sprint Overview Table
    writer.writerow(["--- SPRINT PERFORMANCE BREAKDOWN ---"])
    writer.writerow([
        "Sprint Name",
        "Project",
        "Start Date",
        "End Date",
        "Total Tasks",
        "Done Tasks",
        "Remaining Tasks",
        "Completion %",
        "Remaining Effort (h)",
    ])
    for row in sprint_rows:
        writer.writerow([
            row["name"],
            row["project_name"],
            row["start_date"],
            row["end_date"],
            row["total_tasks"],
            row["done_tasks"],
            row["remaining_tasks"],
            f"{row['completion']}%",
            row["remaining_effort"],
        ])
    writer.writerow([])

    # 5. Team Workload Distribution
    writer.writerow(["--- TEAM WORKLOAD & UTILIZATION ---"])
    writer.writerow([
        "Member Name",
        "Email",
        "Skills",
        "Capacity (h)",
        "Allocated (h)",
        "Utilization %",
        "Classification",
    ])
    for m in member_records:
        writer.writerow([
            m["name"],
            m["email"],
            m["skills"],
            m["capacity"],
            m["allocated"],
            f"{m['utilization']}%",
            m["classification"].title(),
        ])
    writer.writerow([])

    # 6. Task Level Detail
    writer.writerow(["--- DETAILED TASK RECORDS ---"])
    writer.writerow([
        "Task ID",
        "Title",
        "Project",
        "Sprint",
        "Priority",
        "Status",
        "Due Date",
        "Estimated Hours",
        "Actual Hours",
        "Assigned Members",
    ])
    for t in tasks:
        p_name = t.parent_project.name if t.parent_project else "N/A"
        s_name = t.sprint.name if t.sprint else "Product Backlog"
        assignees = ", ".join(a.team_member.name for a in t.assignments if a.team_member)
        writer.writerow([
            t.id,
            t.title,
            p_name,
            s_name,
            (t.priority or "medium").title(),
            (t.status or "todo").replace("_", " ").title(),
            str(t.due_date) if t.due_date else "None",
            t.estimated_hours or 0.0,
            t.actual_hours or 0.0,
            assignees or "Unassigned",
        ])

    return output.getvalue()


def generate_pdf_report(project, sprint, metrics_summary, sprint_rows, tasks, member_records):
    """
    Generates a professionally styled PDF report using ReportLab.
    Returns bytes of the compiled PDF.
    """
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        leftMargin=36,
        rightMargin=36,
        topMargin=36,
        bottomMargin=36,
    )

    styles = getSampleStyleSheet()

    title_style = ParagraphStyle(
        "ReportTitle",
        parent=styles["Heading1"],
        fontName="Helvetica-Bold",
        fontSize=18,
        leading=22,
        textColor=colors.HexColor("#0F172A"),
        spaceAfter=4,
    )
    subtitle_style = ParagraphStyle(
        "ReportSubtitle",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9.5,
        leading=13,
        textColor=colors.HexColor("#64748B"),
        spaceAfter=10,
    )
    section_heading = ParagraphStyle(
        "SectionHeading",
        parent=styles["Heading2"],
        fontName="Helvetica-Bold",
        fontSize=12,
        leading=15,
        textColor=colors.HexColor("#1E293B"),
        spaceBefore=10,
        spaceAfter=5,
    )
    table_cell = ParagraphStyle(
        "TableCell",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=8,
        leading=10.5,
        textColor=colors.HexColor("#1E293B"),
    )
    table_cell_bold = ParagraphStyle(
        "TableCellBold",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=8,
        leading=10.5,
        textColor=colors.HexColor("#0F172A"),
    )
    table_header = ParagraphStyle(
        "TableHeader",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=8,
        leading=10.5,
        textColor=colors.white,
    )

    story = []

    # Title & Header
    story.append(Paragraph("SprintIQ — Performance Analytics & Sprint Report", title_style))
    scope_str = (
        f"Project: <b>{project.name}</b>" if project else "Scope: <b>All Accessible Projects</b>"
    )
    if sprint:
        scope_str += f" &nbsp;|&nbsp; Sprint: <b>{sprint.name}</b>"
    scope_str += f" &nbsp;|&nbsp; Generated: <b>{datetime.now().strftime('%Y-%m-%d %H:%M')}</b>"
    story.append(Paragraph(scope_str, subtitle_style))
    story.append(HRFlowable(width="100%", thickness=1.5, color=colors.HexColor("#3B82F6"), spaceAfter=10))

    # 1. Executive Performance KPIs Table
    story.append(Paragraph("1. Executive Performance Metrics", section_heading))
    kpi_data = [
        [
            Paragraph("Metric", table_header),
            Paragraph("Value", table_header),
            Paragraph("Benchmark", table_header),
            Paragraph("Operational Status & Context", table_header),
        ],
        [
            Paragraph("Sprint Completion Rate", table_cell_bold),
            Paragraph(f"<b>{metrics_summary['completion_rate']}%</b>", table_cell),
            Paragraph("100% Target", table_cell),
            Paragraph(f"{metrics_summary['completed_tasks']} of {metrics_summary['total_tasks']} tasks completed across evaluated sprints", table_cell),
        ],
        [
            Paragraph("Deadline Adherence Rate", table_cell_bold),
            Paragraph(f"<b>{metrics_summary['deadline_adherence_rate']}%</b>", table_cell),
            Paragraph(">= 85% Target", table_cell),
            Paragraph(f"{metrics_summary['adherent_tasks']} of {metrics_summary['eligible_deadline_tasks']} completed tasks met or beat deadline", table_cell),
        ],
        [
            Paragraph("Workload Balance Percentage", table_cell_bold),
            Paragraph(f"<b>{metrics_summary['workload_balance_rate']}%</b>", table_cell),
            Paragraph(">= 75% Target", table_cell),
            Paragraph(f"{metrics_summary['balanced_members']} of {metrics_summary['total_active_members']} active developers balanced (70–100%)", table_cell),
        ],
        [
            Paragraph("Sprint Planning Efficiency", table_cell_bold),
            Paragraph(f"<b>{metrics_summary['planning_efficiency_rate']}%</b>", table_cell),
            Paragraph(">= 80% Target", table_cell),
            Paragraph(f"Estimated: {metrics_summary['total_estimated']}h, Actual: {metrics_summary['total_actual']}h (Variance: {metrics_summary['variance_hours']}h)", table_cell),
        ],
    ]
    kpi_table = Table(kpi_data, colWidths=[1.8 * inch, 0.9 * inch, 1.1 * inch, 3.7 * inch])
    kpi_table.setStyle(
        TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E293B")),
            ("ALIGN", (0, 0), (-1, -1), "LEFT"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#E2E8F0")),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ])
    )
    story.append(kpi_table)
    story.append(Spacer(1, 8))

    # 2. Task Health Summary
    story.append(Paragraph("2. Task Health & Execution Status", section_heading))
    health_data = [
        [
            Paragraph("Total Tasks", table_header),
            Paragraph("Completed", table_header),
            Paragraph("Pending / In Progress", table_header),
            Paragraph("Overdue", table_header),
        ],
        [
            Paragraph(str(metrics_summary["total_tasks"]), table_cell_bold),
            Paragraph(f"<font color='#10B981'><b>{metrics_summary['completed_tasks']}</b></font>", table_cell),
            Paragraph(f"<font color='#3B82F6'><b>{metrics_summary['pending_tasks']}</b></font>", table_cell),
            Paragraph(f"<font color='#EF4444'><b>{metrics_summary['overdue_tasks']}</b></font>", table_cell),
        ],
    ]
    health_table = Table(health_data, colWidths=[1.875 * inch] * 4)
    health_table.setStyle(
        TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#334155")),
            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#E2E8F0")),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ])
    )
    story.append(health_table)
    story.append(Spacer(1, 8))

    # 3. Workload Balance Distribution Table
    story.append(Paragraph("3. Team Member Workload & Capacity", section_heading))
    workload_rows = [
        [
            Paragraph("Team Member", table_header),
            Paragraph("Skills", table_header),
            Paragraph("Capacity", table_header),
            Paragraph("Allocated", table_header),
            Paragraph("Util %", table_header),
            Paragraph("Status", table_header),
        ]
    ]
    for m in member_records[:12]:
        color_tag = (
            "#10B981" if m["classification"] == "balanced"
            else ("#EF4444" if m["classification"] == "overloaded" else "#64748B")
        )
        workload_rows.append([
            Paragraph(m["name"], table_cell_bold),
            Paragraph(m["skills"][:28] + ("..." if len(m["skills"]) > 28 else ""), table_cell),
            Paragraph(f"{m['capacity']}h", table_cell),
            Paragraph(f"{m['allocated']}h", table_cell),
            Paragraph(f"<b>{m['utilization']}%</b>", table_cell),
            Paragraph(f"<font color='{color_tag}'><b>{m['classification'].title()}</b></font>", table_cell),
        ])
    if not member_records:
        workload_rows.append([Paragraph("No active member workload data.", table_cell), Paragraph("-", table_cell), Paragraph("-", table_cell), Paragraph("-", table_cell), Paragraph("-", table_cell), Paragraph("-", table_cell)])

    wl_table = Table(workload_rows, colWidths=[1.7 * inch, 2.0 * inch, 0.9 * inch, 0.9 * inch, 0.9 * inch, 1.1 * inch])
    wl_table.setStyle(
        TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E293B")),
            ("ALIGN", (0, 0), (-1, -1), "LEFT"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#E2E8F0")),
            ("TOPPADDING", (0, 0), (-1, -1), 3.5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
        ])
    )
    story.append(wl_table)
    story.append(Spacer(1, 8))

    # 4. Sprints Overview Table
    if sprint_rows:
        story.append(Paragraph("4. Sprint Performance Overview", section_heading))
        sp_data = [
            [
                Paragraph("Sprint", table_header),
                Paragraph("Project", table_header),
                Paragraph("Dates", table_header),
                Paragraph("Completion", table_header),
                Paragraph("Tasks", table_header),
                Paragraph("Done", table_header),
                Paragraph("Remaining", table_header),
            ]
        ]
        for row in sprint_rows[:8]:
            sp_data.append([
                Paragraph(row["name"], table_cell_bold),
                Paragraph(row["project_name"], table_cell),
                Paragraph(f"{row['start_date']} — {row['end_date']}", table_cell),
                Paragraph(f"<b>{row['completion']}%</b>", table_cell),
                Paragraph(str(row["total_tasks"]), table_cell),
                Paragraph(str(row["done_tasks"]), table_cell),
                Paragraph(f"{row['remaining_tasks']} ({row['remaining_effort']}h)", table_cell),
            ])
        sp_table = Table(sp_data, colWidths=[1.4 * inch, 1.4 * inch, 1.7 * inch, 0.9 * inch, 0.7 * inch, 0.6 * inch, 0.8 * inch])
        sp_table.setStyle(
            TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E293B")),
                ("ALIGN", (0, 0), (-1, -1), "LEFT"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#E2E8F0")),
                ("TOPPADDING", (0, 0), (-1, -1), 3.5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
            ])
        )
        story.append(sp_table)

    doc.build(story)
    return buffer.getvalue()

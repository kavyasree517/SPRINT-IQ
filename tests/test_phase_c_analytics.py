"""
SprintIQ — Phase C Automated Test Suite
Module 3: Sprint Performance Analytics and Reporting

Tests:
1. Deadline Adherence Rate (normal, edge cases, zero division, audit-log tracking).
2. Workload Balance Percentage (70-100% threshold, overloaded, underutilized, inactive filter, zero division).
3. Sprint Planning Efficiency (effort estimation accuracy, zero estimated, variance clamping).
4. Task Health & Execution Status (completed, pending, overdue).
5. Analytics Web Route (rendering KPIs, charts data, filters).
6. CSV Report Export (GET /analytics/export/csv, format, content, audit logging).
7. PDF Report Export (GET /analytics/export/pdf, binary validity, content, audit logging).
8. RBAC and Cross-Project Isolation (team_member 403, cross-PM 403, admin access).
"""

from datetime import date, datetime, timedelta
import io
import csv
import pytest

from app import create_app, db
from app.models import AuditLog, Project, ProjectMember, Sprint, Task, TaskAssignment, TeamMember, User
from app.management.analytics import (
    calculate_deadline_adherence,
    calculate_planning_efficiency,
    calculate_task_health,
    calculate_velocity_and_trends,
    calculate_workload_balance,
    generate_csv_report,
    generate_pdf_report,
    get_task_completion_date,
)


@pytest.fixture
def app(tmp_path):
    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "phase-c-test-secret",
            "WTF_CSRF_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'phase_c.db'}",
        }
    )
    yield app
    with app.app_context():
        db.session.remove()
        db.engine.dispose()


@pytest.fixture
def client(app):
    return app.test_client()


def add_user(app, username, role="project_manager"):
    with app.app_context():
        user = User(
            username=username,
            email=f"{username}@example.com",
            role=role,
        )
        user.set_password("phase-c-pass")
        db.session.add(user)
        db.session.commit()
        return user.id


def sign_in(client, username):
    client.post("/auth/logout")
    return client.post(
        "/auth/login",
        data={
            "email": f"{username}@example.com",
            "password": "phase-c-pass",
        },
        follow_redirects=True,
    )


# ─────────────────────────────────────────────────────────────
# 1. Metric Unit Tests: Deadline Adherence Rate
# ─────────────────────────────────────────────────────────────

def test_deadline_adherence_calculations(app):
    with app.app_context():
        today = date.today()

        # Task 1: completed on-time (completed date <= due date)
        t1 = Task(title="Task 1", status="done", due_date=today + timedelta(days=2))
        t1.completed_date = today  # on-time

        # Task 2: completed late (completed date > due date)
        t2 = Task(title="Task 2", status="done", due_date=today - timedelta(days=2))
        t2.completed_date = today  # late

        # Task 3: not completed (in_progress) - should be excluded from deadline adherence
        t3 = Task(title="Task 3", status="in_progress", due_date=today + timedelta(days=5))

        # Task 4: completed but has NO due date - should be excluded
        t4 = Task(title="Task 4", status="done", due_date=None)

        res = calculate_deadline_adherence([t1, t2, t3, t4])
        # Eligible: t1, t2 (2 tasks). Adherent: t1 (1 task). Rate = 50.0%
        assert res["total_eligible"] == 2
        assert res["adherent_count"] == 1
        assert res["late_count"] == 1
        assert res["rate"] == 50.0


def test_deadline_adherence_zero_division(app):
    with app.app_context():
        # Empty tasks list
        res_empty = calculate_deadline_adherence([])
        assert res_empty["rate"] == 0.0
        assert res_empty["total_eligible"] == 0

        # Tasks exist but none completed with due date
        t1 = Task(title="Todo Task", status="todo", due_date=date.today())
        t2 = Task(title="Done without due", status="done", due_date=None)
        res_none_eligible = calculate_deadline_adherence([t1, t2])
        assert res_none_eligible["rate"] == 0.0
        assert res_none_eligible["total_eligible"] == 0


def test_deadline_adherence_via_audit_log(app):
    with app.app_context():
        user = User(username="pm_audit", email="pm_audit@example.com", role="project_manager")
        user.set_password("pass")
        project = Project(owner=user, name="Audit Proj", start_date=date(2026, 1, 1), end_date=date(2026, 1, 31))
        sprint = Sprint(project=project, name="Sprint 1", start_date=date(2026, 1, 1), end_date=date(2026, 1, 15))
        db.session.add_all([user, project, sprint])
        db.session.flush()

        task = Task(sprint=sprint, title="Audited Task", status="done", due_date=date(2026, 1, 10))
        db.session.add(task)
        db.session.flush()

        # Log completion audit entry on 2026-01-08 (on time)
        log = AuditLog(
            action="task_completed",
            entity_type="Task",
            entity_id=task.id,
            user_id=user.id,
            project_id=project.id,
            details="Status changed to done",
            created_at=datetime(2026, 1, 8, 14, 0, 0),
        )
        db.session.add(log)
        db.session.commit()

        # get_task_completion_date should retrieve the audit log date
        comp_date = get_task_completion_date(task)
        assert comp_date == date(2026, 1, 8)

        res = calculate_deadline_adherence([task])
        assert res["rate"] == 100.0
        assert res["adherent_count"] == 1


# ─────────────────────────────────────────────────────────────
# 2. Metric Unit Tests: Workload Balance Percentage
# ─────────────────────────────────────────────────────────────

def test_workload_balance_calculations(app):
    with app.app_context():
        user = User(username="pm_wl", email="pm_wl@example.com", role="project_manager")
        user.set_password("pass")
        project = Project(owner=user, name="WL Proj", start_date=date(2026, 2, 1), end_date=date(2026, 2, 28))
        # Monday to Friday sprint = 10 working days
        sprint = Sprint(project=project, name="WL Sprint", start_date=date(2026, 2, 2), end_date=date(2026, 2, 13))
        db.session.add_all([user, project, sprint])
        db.session.flush()

        # Member 1: Balanced (80h capacity, 64h allocated -> 80% utilization)
        m1 = TeamMember(name="Balanced Dev", email="m1@example.com", available_hours=80, daily_capacity=8)
        # Member 2: Overloaded (80h capacity, 90h allocated -> 112.5% utilization)
        m2 = TeamMember(name="Overloaded Dev", email="m2@example.com", available_hours=80, daily_capacity=8)
        # Member 3: Underutilized (80h capacity, 40h allocated -> 50% utilization)
        m3 = TeamMember(name="Under Dev", email="m3@example.com", available_hours=80, daily_capacity=8)
        # Member 4: Inactive (0 capacity, 0 allocated) - should be excluded
        m4 = TeamMember(name="Inactive Dev", email="m4@example.com", available_hours=0, daily_capacity=0)

        db.session.add_all([m1, m2, m3, m4])
        db.session.flush()

        # Create tasks and assignments
        t1 = Task(sprint=sprint, title="T1", estimated_hours=64)
        t2 = Task(sprint=sprint, title="T2", estimated_hours=90)
        t3 = Task(sprint=sprint, title="T3", estimated_hours=40)
        db.session.add_all([t1, t2, t3])
        db.session.flush()

        db.session.add(TaskAssignment(task=t1, team_member=m1, assigned_hours=64))
        db.session.add(TaskAssignment(task=t2, team_member=m2, assigned_hours=90))
        db.session.add(TaskAssignment(task=t3, team_member=m3, assigned_hours=40))
        db.session.commit()

        res = calculate_workload_balance([m1, m2, m3, m4], [sprint], selected_project=project)
        # Active: m1, m2, m3 (3 active members). Balanced: m1 (1 member).
        # Rate = (1 / 3) * 100 = 33.3%
        assert res["total_active"] == 3
        assert res["balanced_count"] == 1
        assert res["overloaded_count"] == 1
        assert res["underutilized_count"] == 1
        assert res["rate"] == 33.3


def test_workload_balance_empty_teams(app):
    with app.app_context():
        res = calculate_workload_balance([], [])
        assert res["rate"] == 0.0
        assert res["total_active"] == 0
        assert res["balanced_count"] == 0


# ─────────────────────────────────────────────────────────────
# 3. Metric Unit Tests: Sprint Planning Efficiency
# ─────────────────────────────────────────────────────────────

def test_planning_efficiency_calculations(app):
    with app.app_context():
        # Case A: Perfect match (est == act)
        t_perf = [Task(title="P", estimated_hours=40, actual_hours=40)]
        res_perf = calculate_planning_efficiency(t_perf)
        assert res_perf["rate"] == 100.0
        assert res_perf["variance_hours"] == 0.0

        # Case B: 20% variance (est=50, act=40 -> 1 - |50-40|/50 = 80%)
        t_var = [Task(title="V", estimated_hours=50, actual_hours=40)]
        res_var = calculate_planning_efficiency(t_var)
        assert res_var["rate"] == 80.0
        assert res_var["variance_hours"] == 10.0

        # Case C: Overrun variance (est=40, act=50 -> 1 - |40-50|/40 = 75%)
        t_over = [Task(title="O", estimated_hours=40, actual_hours=50)]
        res_over = calculate_planning_efficiency(t_over)
        assert res_over["rate"] == 75.0
        assert res_over["variance_hours"] == 10.0

        # Case D: Massive overrun (est=20, act=60 -> 1 - 40/20 = -1 -> clamped to 0%)
        t_huge = [Task(title="H", estimated_hours=20, actual_hours=60)]
        res_huge = calculate_planning_efficiency(t_huge)
        assert res_huge["rate"] == 0.0

        # Case E: Empty tasks list
        assert calculate_planning_efficiency([])["rate"] == 0.0

        # Case F: Zero estimated with positive actual (unplanned effort)
        t_unplanned = [Task(title="U", estimated_hours=0, actual_hours=15)]
        assert calculate_planning_efficiency(t_unplanned)["rate"] == 0.0


# ─────────────────────────────────────────────────────────────
# 4. Metric Unit Tests: Task Health & Velocity
# ─────────────────────────────────────────────────────────────

def test_task_health_and_velocity(app):
    with app.app_context():
        today = date.today()
        user = User(username="pm_h", email="pm_h@example.com", role="project_manager")
        user.set_password("pass")
        project = Project(owner=user, name="Health Proj", start_date=today, end_date=today + timedelta(days=30))
        sprint = Sprint(project=project, name="Sprint H", start_date=today, end_date=today + timedelta(days=14))
        db.session.add_all([user, project, sprint])
        db.session.flush()

        t_done = Task(sprint=sprint, title="T Done", status="done", estimated_hours=10, actual_hours=8)
        t_prog = Task(sprint=sprint, title="T Prog", status="in_progress", estimated_hours=15, due_date=today + timedelta(days=5))
        t_late = Task(sprint=sprint, title="T Late", status="todo", estimated_hours=5, due_date=today - timedelta(days=3))
        db.session.add_all([t_done, t_prog, t_late])
        db.session.commit()

        tasks = [t_done, t_prog, t_late]
        health = calculate_task_health(tasks)
        assert health["total"] == 3
        assert health["completed"] == 1
        assert health["pending"] == 2
        assert health["overdue"] == 1
        assert health["completion_rate"] == 33.3

        trends = calculate_velocity_and_trends([sprint], tasks)
        assert trends["avg_velocity_tasks"] == 1
        assert trends["avg_velocity_hours"] == 8.0


# ─────────────────────────────────────────────────────────────
# 5. Integration Tests: Analytics Web Route
# ─────────────────────────────────────────────────────────────

def test_analytics_dashboard_displays_all_kpis(app, client):
    pm_id = add_user(app, "pm_analytics", role="project_manager")
    with app.app_context():
        pm = db.session.get(User, pm_id)
        project = Project(owner=pm, name="Alpha Core", start_date=date(2026, 3, 1), end_date=date(2026, 3, 31))
        sprint = Sprint(project=project, name="Sprint 101", start_date=date(2026, 3, 2), end_date=date(2026, 3, 13))
        member = TeamMember(name="Bob Smith", email="bob@example.com", available_hours=80, daily_capacity=8)
        db.session.add_all([project, sprint, member])
        db.session.flush()

        t1 = Task(sprint=sprint, title="Feature Login", status="done", estimated_hours=20, actual_hours=18, due_date=date(2026, 3, 10))
        t1.completed_date = date(2026, 3, 9)  # on time
        db.session.add(t1)
        db.session.flush()
        db.session.add(TaskAssignment(task=t1, team_member=member, assigned_hours=60))  # 75% util -> balanced
        db.session.commit()

        p_id = project.id
        s_id = sprint.id

    sign_in(client, "pm_analytics")
    resp = client.get(f"/analytics?project_id={p_id}&sprint_id={s_id}")
    assert resp.status_code == 200
    html = resp.data.decode("utf-8")

    # Check that all 3 Module 3 metrics are present in the HTML
    assert "Deadline Adherence Rate" in html
    assert "Workload Balance Rate" in html
    assert "Planning Efficiency" in html
    assert "Task Health & Execution Summary" in html

    # Check export buttons
    assert "Export CSV" in html
    assert "Export PDF" in html
    assert f"/analytics/export/csv?project_id={p_id}&amp;sprint_id={s_id}" in html or f"/analytics/export/csv?project_id={p_id}&sprint_id={s_id}" in html
    assert f"/analytics/export/pdf?project_id={p_id}&amp;sprint_id={s_id}" in html or f"/analytics/export/pdf?project_id={p_id}&sprint_id={s_id}" in html


# ─────────────────────────────────────────────────────────────
# 6. Integration Tests: CSV Report Export
# ─────────────────────────────────────────────────────────────

def test_export_analytics_csv(app, client):
    pm_id = add_user(app, "pm_csv", role="project_manager")
    with app.app_context():
        pm = db.session.get(User, pm_id)
        project = Project(owner=pm, name="CSV Project", start_date=date(2026, 5, 1), end_date=date(2026, 5, 31))
        sprint = Sprint(project=project, name="Sprint CSV", start_date=date(2026, 5, 4), end_date=date(2026, 5, 15))
        member = TeamMember(name="Alice Coder", email="alice@example.com", available_hours=80, daily_capacity=8)
        db.session.add_all([project, sprint, member])
        db.session.flush()

        task = Task(sprint=sprint, title="CSV Task", status="done", estimated_hours=10, actual_hours=10, due_date=date(2026, 5, 10))
        task.completed_date = date(2026, 5, 9)
        db.session.add(task)
        db.session.flush()
        db.session.add(TaskAssignment(task=task, team_member=member, assigned_hours=60))
        db.session.commit()
        p_id = project.id

    sign_in(client, "pm_csv")
    resp = client.get(f"/analytics/export/csv?project_id={p_id}")
    assert resp.status_code == 200
    assert "text/csv" in resp.content_type
    assert "attachment;" in resp.headers["Content-Disposition"]
    assert "sprintiq_analytics_csv_project_" in resp.headers["Content-Disposition"]

    csv_text = resp.data.decode("utf-8")
    assert "SPRINTIQ PERFORMANCE ANALYTICS & SPRINT REPORT" in csv_text
    assert "Deadline Adherence Rate" in csv_text
    assert "Workload Balance Percentage" in csv_text
    assert "Sprint Planning Efficiency" in csv_text
    assert "CSV Task" in csv_text
    assert "Alice Coder" in csv_text

    # Verify AuditLog recorded the CSV export
    with app.app_context():
        log = AuditLog.query.filter_by(action="analytics_exported_csv").first()
        assert log is not None
        assert log.user_id == pm_id
        assert log.project_id == p_id


# ─────────────────────────────────────────────────────────────
# 7. Integration Tests: PDF Report Export
# ─────────────────────────────────────────────────────────────

def test_export_analytics_pdf(app, client):
    pm_id = add_user(app, "pm_pdf", role="project_manager")
    with app.app_context():
        pm = db.session.get(User, pm_id)
        project = Project(owner=pm, name="PDF Project", start_date=date(2026, 6, 1), end_date=date(2026, 6, 30))
        sprint = Sprint(project=project, name="Sprint PDF", start_date=date(2026, 6, 1), end_date=date(2026, 6, 12))
        member = TeamMember(name="Bob Designer", email="bob_pdf@example.com", available_hours=80, daily_capacity=8)
        db.session.add_all([project, sprint, member])
        db.session.flush()

        task = Task(sprint=sprint, title="PDF Wireframes", status="done", estimated_hours=15, actual_hours=14, due_date=date(2026, 6, 10))
        task.completed_date = date(2026, 6, 9)
        db.session.add(task)
        db.session.flush()
        db.session.add(TaskAssignment(task=task, team_member=member, assigned_hours=65))
        db.session.commit()
        p_id = project.id

    sign_in(client, "pm_pdf")
    resp = client.get(f"/analytics/export/pdf?project_id={p_id}")
    assert resp.status_code == 200
    assert "application/pdf" in resp.content_type
    assert "attachment;" in resp.headers["Content-Disposition"]
    assert "sprintiq_analytics_pdf_project_" in resp.headers["Content-Disposition"]

    # Validate PDF binary data
    assert resp.data.startswith(b"%PDF-")
    assert len(resp.data) > 1000

    # Verify AuditLog recorded the PDF export
    with app.app_context():
        log = AuditLog.query.filter_by(action="analytics_exported_pdf").first()
        assert log is not None
        assert log.user_id == pm_id
        assert log.project_id == p_id


# ─────────────────────────────────────────────────────────────
# 8. RBAC and Cross-Project Isolation
# ─────────────────────────────────────────────────────────────

def test_rbac_and_cross_project_isolation(app, client):
    pm1_id = add_user(app, "pm_one", role="project_manager")
    pm2_id = add_user(app, "pm_two", role="project_manager")
    tm_id = add_user(app, "team_worker", role="team_member")
    admin_id = add_user(app, "admin_user", role="administrator")

    with app.app_context():
        pm1 = db.session.get(User, pm1_id)
        proj1 = Project(owner=pm1, name="Project PM1", start_date=date(2026, 7, 1), end_date=date(2026, 7, 31))
        db.session.add(proj1)
        db.session.commit()
        proj1_id = proj1.id

    # A) Team member is forbidden from /analytics and exports
    sign_in(client, "team_worker")
    assert client.get("/analytics").status_code == 403
    assert client.get(f"/analytics/export/csv?project_id={proj1_id}").status_code == 403
    assert client.get(f"/analytics/export/pdf?project_id={proj1_id}").status_code == 403

    # B) PM2 cannot export PM1's project (cross-project leak prevention)
    sign_in(client, "pm_two")
    assert client.get(f"/analytics/export/csv?project_id={proj1_id}").status_code == 403
    assert client.get(f"/analytics/export/pdf?project_id={proj1_id}").status_code == 403

    # C) Administrator can view and export any project
    sign_in(client, "admin_user")
    res_admin_csv = client.get(f"/analytics/export/csv?project_id={proj1_id}")
    assert res_admin_csv.status_code == 200
    res_admin_pdf = client.get(f"/analytics/export/pdf?project_id={proj1_id}")
    assert res_admin_pdf.status_code == 200


# ─────────────────────────────────────────────────────────────
# 9. Task Status Update Audit Logging
# ─────────────────────────────────────────────────────────────

def test_task_status_update_audit_log(app, client):
    pm_id = add_user(app, "pm_status_test", role="project_manager")
    with app.app_context():
        pm = db.session.get(User, pm_id)
        project = Project(owner=pm, name="Status Proj", start_date=date(2026, 8, 1), end_date=date(2026, 8, 31))
        sprint = Sprint(project=project, name="Sprint S", start_date=date(2026, 8, 1), end_date=date(2026, 8, 15))
        db.session.add_all([project, sprint])
        db.session.flush()

        task = Task(sprint=sprint, title="Status Task", status="todo", estimated_hours=5)
        db.session.add(task)
        db.session.commit()
        t_id = task.id

    sign_in(client, "pm_status_test")
    resp = client.post(
        f"/tasks/{t_id}/status",
        data={"status": "done"},
        follow_redirects=True,
    )
    assert resp.status_code == 200

    with app.app_context():
        task = db.session.get(Task, t_id)
        assert task.status == "done"

        # Check AuditLog entry
        log = AuditLog.query.filter_by(action="task_completed", entity_id=t_id).first()
        assert log is not None
        assert "Status changed from todo to done" in log.details

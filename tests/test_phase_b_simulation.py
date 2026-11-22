import json
from datetime import date, timedelta
import pytest

from app import create_app, db
from app.models import AuditLog, Project, Sprint, Task, TaskAssignment, TeamMember, User
from app.management.simulation import (
    run_scenario_1_absence,
    run_scenario_2_scope_creep,
    run_scenario_3_reassignment,
    run_scenario_4_deadline_compression,
    run_scenario_5_skill_bottleneck,
    run_scenario_6_overtime_boost,
)


@pytest.fixture
def app(tmp_path):
    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "phase-b-test-secret",
            "WTF_CSRF_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'phase_b.db'}",
        }
    )
    yield app
    with app.app_context():
        db.session.remove()
        db.engine.dispose()


@pytest.fixture
def client(app):
    return app.test_client()


def add_user(app, username, role, email=None):
    email = email or f"{username}@example.com"
    with app.app_context():
        user = User(username=username, email=email, role=role)
        user.set_password("pass123")
        db.session.add(user)
        db.session.commit()
        return user.id


def sign_in(client, email):
    return client.post(
        "/auth/login",
        data={"email": email, "password": "pass123"},
        follow_redirects=True,
    )


def setup_simulation_test_data(app):
    with app.app_context():
        pm = User(username="sim_pm", email="pm@example.com", role="project_manager")
        pm.set_password("pass123")
        other_pm = User(username="other_pm", email="other_pm@example.com", role="project_manager")
        other_pm.set_password("pass123")
        member_user = User(username="sim_dev", email="dev@example.com", role="team_member")
        member_user.set_password("pass123")
        db.session.add_all([pm, other_pm, member_user])
        db.session.commit()

        project = Project(
            name="Simulation Test Project",
            description="Testing What-if simulation engine",
            status="active",
            owner_id=pm.id,
            start_date=date(2026, 1, 1),
            end_date=date(2026, 6, 30),
        )
        other_project = Project(
            name="Other PM Project",
            status="active",
            owner_id=other_pm.id,
            start_date=date(2026, 1, 1),
            end_date=date(2026, 6, 30),
        )
        db.session.add_all([project, other_project])
        db.session.commit()

        sprint = Sprint(
            name="Sprint 1",
            project_id=project.id,
            start_date=date(2026, 1, 5),
            end_date=date(2026, 1, 16),
            status="active",
            sprint_goal="Test simulation scenarios",
        )
        other_sprint = Sprint(
            name="Other Sprint",
            project_id=other_project.id,
            start_date=date(2026, 1, 5),
            end_date=date(2026, 1, 16),
            status="active",
        )
        db.session.add_all([sprint, other_sprint])
        db.session.commit()

        # Alice: Python, Docker; 40 hours available, 8h/day
        m1 = TeamMember(
            name="Alice Developer",
            email="alice@example.com",
            skills="Python, Docker",
            available_hours=40.0,
            daily_capacity=8.0,
        )
        # Bob: JavaScript, React; 40 hours available, 8h/day
        m2 = TeamMember(
            name="Bob Frontend",
            email="bob@example.com",
            skills="JavaScript, React",
            available_hours=40.0,
            daily_capacity=8.0,
        )
        db.session.add_all([m1, m2])
        db.session.commit()

        # Task 1: Assigned to Alice, 30h (Python)
        t1 = Task(
            title="Backend API Service",
            description="Build core endpoints",
            project_id=project.id,
            sprint_id=sprint.id,
            required_skills="Python",
            priority="critical",
            status="in_progress",
            estimated_hours=30.0,
            due_date=date(2026, 1, 15),
        )
        # Task 2: Assigned to Bob, 20h (React)
        t2 = Task(
            title="Frontend Dashboard",
            description="Build responsive UI",
            project_id=project.id,
            sprint_id=sprint.id,
            required_skills="React",
            priority="high",
            status="todo",
            estimated_hours=20.0,
            due_date=date(2026, 1, 14),
        )
        # Task 3: Unassigned, requires Docker, 15h
        t3 = Task(
            title="Container Orchestration",
            description="Deploy with docker",
            project_id=project.id,
            sprint_id=sprint.id,
            required_skills="Docker",
            priority="medium",
            status="todo",
            estimated_hours=15.0,
            due_date=date(2026, 1, 16),
        )
        db.session.add_all([t1, t2, t3])
        db.session.commit()

        a1 = TaskAssignment(task=t1, team_member=m1, assigned_hours=30.0)
        a2 = TaskAssignment(task=t2, team_member=m2, assigned_hours=20.0)
        db.session.add_all([a1, a2])
        db.session.commit()

        return {
            "pm_id": pm.id,
            "other_pm_id": other_pm.id,
            "project_id": project.id,
            "other_project_id": other_project.id,
            "sprint_id": sprint.id,
            "other_sprint_id": other_sprint.id,
            "m1_id": m1.id,
            "m2_id": m2.id,
            "t1_id": t1.id,
            "t2_id": t2.id,
            "t3_id": t3.id,
        }


def test_scenario_1_member_absence_isolated_calculation(app):
    """Test Scenario 1: Member absence / reduced capacity drops capacity and raises overload/risk without DB mutations."""
    data = setup_simulation_test_data(app)
    with app.app_context():
        sprint = db.session.get(Sprint, data["sprint_id"])
        tasks = Task.query.filter_by(sprint_id=sprint.id).all()
        members = TeamMember.query.all()
        m1 = db.session.get(TeamMember, data["m1_id"])

        # 100% absence simulation
        res = run_scenario_1_absence(sprint, tasks, members, member_id=m1.id, reduction_percent=100.0)
        assert res["scenario_id"] == 1
        assert res["comparison"]["capacity_diff"] < 0
        assert res["simulated"]["total_capacity"] == 40.0  # Only Bob's 40h remains
        assert res["simulated"]["overloaded_count"] >= 1   # Alice has 30h allocated with 0h capacity -> overloaded!

        # 50% part-time reduction
        res_50 = run_scenario_1_absence(sprint, tasks, members, member_id=m1.id, reduction_percent=50.0)
        assert res_50["parameters"]["simulated_hours"] == 20.0
        assert res_50["comparison"]["capacity_diff"] == -20.0

        # Verify live database remains totally untouched
        live_m1 = db.session.get(TeamMember, data["m1_id"])
        assert live_m1.available_hours == 40.0


def test_scenario_2_scope_creep_effort_inflation(app):
    """Test Scenario 2: Scope creep / task effort inflation recalculates workloads and risks."""
    data = setup_simulation_test_data(app)
    with app.app_context():
        sprint = db.session.get(Sprint, data["sprint_id"])
        tasks = Task.query.filter_by(sprint_id=sprint.id).all()
        members = TeamMember.query.all()

        # 50% inflation on critical tasks only
        res = run_scenario_2_scope_creep(sprint, tasks, members, inflation_percent=50.0, task_scope="critical")
        assert res["scenario_id"] == 2
        # T1 (Backend API, 30h, critical) inflated by 50% -> 45h (+15h)
        # T2 (Frontend Dashboard, 20h, high) inflated by 50% -> 30h (+10h)
        # Total delta = 15h + 10h = 25.0h
        assert res["comparison"]["allocated_diff"] == 25.0
        # Alice (40h capacity) now has 45h allocated -> overloaded!
        alice_diff = next(d for d in res["comparison"]["member_diffs"] if d["member_id"] == data["m1_id"])
        assert alice_diff["sim_allocated"] == 45.0
        assert alice_diff["sim_class"] == "overloaded"

        # Verify live database tasks remain untouched
        live_t1 = db.session.get(Task, data["t1_id"])
        assert live_t1.estimated_hours == 30.0


def test_scenario_3_candidate_reassignment_formula_weights(app):
    """Test Scenario 3: Candidate reassignment evaluates exact 0.40, 0.30, 0.20, 0.10 formula weights."""
    data = setup_simulation_test_data(app)
    with app.app_context():
        sprint = db.session.get(Sprint, data["sprint_id"])
        tasks = Task.query.filter_by(sprint_id=sprint.id).all()
        members = TeamMember.query.all()

        # Reassign Task 2 (Frontend Dashboard, 20h, React) from Bob to Alice
        res = run_scenario_3_reassignment(sprint, tasks, members, task_id=data["t2_id"], new_member_id=data["m1_id"])
        assert res["scenario_id"] == 3

        new_cs = res["parameters"]["new_candidate_score"]
        # Alice has Python, Docker, but task requires React -> skill_match = 0.0
        assert new_cs["skill_match"] == 0.0
        assert not new_cs["eligible"]

        # Check formula: 0.40*skill + 0.30*capacity + 0.20*availability + 0.10*priority
        expected_score = round(
            0.40 * new_cs["skill_match"]
            + 0.30 * new_cs["capacity_score"]
            + 0.20 * new_cs["availability_score"]
            + 0.10 * new_cs["priority_suitability"],
            2,
        )
        assert new_cs["score"] == expected_score

        # Bob's allocated effort dropped from 20h to 0h
        bob_diff = next(d for d in res["comparison"]["member_diffs"] if d["member_id"] == data["m2_id"])
        assert bob_diff["sim_allocated"] == 0.0

        # Alice's allocated effort increased from 30h to 50h (30 + 20)
        alice_diff = next(d for d in res["comparison"]["member_diffs"] if d["member_id"] == data["m1_id"])
        assert alice_diff["sim_allocated"] == 50.0

        # Live DB remains untouched
        live_t2 = db.session.get(Task, data["t2_id"])
        assert live_t2.assignments[0].team_member_id == data["m2_id"]


def test_scenario_4_deadline_compression(app):
    """Test Scenario 4: Deadline compression advances due date by 2–5 days and evaluates feasibility."""
    data = setup_simulation_test_data(app)
    with app.app_context():
        sprint = db.session.get(Sprint, data["sprint_id"])
        tasks = Task.query.filter_by(sprint_id=sprint.id).all()
        members = TeamMember.query.all()

        t1 = db.session.get(Task, data["t1_id"])
        orig_due = t1.due_date

        res = run_scenario_4_deadline_compression(sprint, tasks, members, task_id=t1.id, days_compressed=3)
        assert res["scenario_id"] == 4
        expected_sim_due = (orig_due - timedelta(days=3)).isoformat()
        assert res["parameters"]["simulated_due_date"] == expected_sim_due

        # Live task due date unchanged
        assert db.session.get(Task, data["t1_id"]).due_date == orig_due


def test_scenario_5_skill_bottleneck_cross_skilling(app):
    """Test Scenario 5: Skill bottleneck simulation adds skill in memory and detects resolved bottleneck."""
    data = setup_simulation_test_data(app)
    with app.app_context():
        sprint = db.session.get(Sprint, data["sprint_id"])
        tasks = Task.query.filter_by(sprint_id=sprint.id).all()
        members = TeamMember.query.all()

        # Bob has 'JavaScript, React'. Task 1 requires 'Python'.
        # Simulate cross-skilling Bob with 'Python'.
        res = run_scenario_5_skill_bottleneck(sprint, tasks, members, member_id=data["m2_id"], new_skill="Python")
        assert res["scenario_id"] == 5
        assert "Python" in res["parameters"]["added_skill"]

        # Improved tasks should include Task 1 (Backend API Service)
        improved_t1 = next((it for it in res["parameters"]["improved_tasks"] if it["task_id"] == data["t1_id"]), None)
        assert improved_t1 is not None
        assert improved_t1["new_score"] > improved_t1["old_score"]

        # Live Bob skills unchanged
        live_bob = db.session.get(TeamMember, data["m2_id"])
        assert "Python" not in live_bob.skills


def test_scenario_6_overtime_boost(app):
    """Test Scenario 6: Overtime capacity boost increases available hours and reduces utilization."""
    data = setup_simulation_test_data(app)
    with app.app_context():
        sprint = db.session.get(Sprint, data["sprint_id"])
        tasks = Task.query.filter_by(sprint_id=sprint.id).all()
        members = TeamMember.query.all()

        # 20% boost across all members
        res = run_scenario_6_overtime_boost(sprint, tasks, members, boost_percent=20.0)
        assert res["scenario_id"] == 6
        # Both members (40h each) boosted by 20% -> 48h each (+16h total capacity)
        assert res["comparison"]["capacity_diff"] == 16.0
        assert res["simulated"]["total_capacity"] == 96.0

        # Live member hours unchanged
        assert db.session.get(TeamMember, data["m1_id"]).available_hours == 40.0
        assert db.session.get(TeamMember, data["m2_id"]).available_hours == 40.0


def test_simulation_preview_does_not_mutate_live_database(app, client):
    """Test preview via web route renders comparison with ZERO mutations to SQLite records."""
    data = setup_simulation_test_data(app)
    sign_in(client, "pm@example.com")

    # Access simulation preview with Scenario 1 (Absence of Alice)
    resp = client.get(
        f"/simulation?project_id={data['project_id']}&sprint_id={data['sprint_id']}&scenario_id=1&member_id={data['m1_id']}&reduction_percent=100"
    )
    assert resp.status_code == 200
    assert b"Member Absence / Reduced Capacity" in resp.data
    assert b"Approve &amp; Apply Live" in resp.data or b"Approve & Apply Live" in resp.data

    # Reload from database - Alice available_hours must still be 40.0
    with app.app_context():
        live_alice = db.session.get(TeamMember, data["m1_id"])
        assert live_alice.available_hours == 40.0


def test_simulation_approval_workflow_with_authorization(app, client):
    """Test decision and approval workflow: PM explicitly applies simulation, persisting changes and audit log."""
    data = setup_simulation_test_data(app)
    sign_in(client, "pm@example.com")

    # Apply Scenario 1 (Reduced capacity)
    resp = client.post(
        "/simulation/apply",
        data={
            "sprint_id": data["sprint_id"],
            "scenario_id": 1,
            "action_type": "update_member_capacity",
            "member_id": data["m1_id"],
            "new_available_hours": 15.0,
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200

    # Verify change IS applied to SQLite
    with app.app_context():
        updated_alice = db.session.get(TeamMember, data["m1_id"])
        assert updated_alice.available_hours == 15.0

        # Verify Audit Log entry created
        log = AuditLog.query.filter_by(action="simulation_applied").order_by(AuditLog.id.desc()).first()
        assert log is not None
        assert "Scenario 1" in log.details
        assert log.user_id == data["pm_id"]


def test_simulation_rbac_restrictions(app, client):
    """Test RBAC: Team members cannot access simulation or apply changes; PMs cannot apply to other PM's project."""
    data = setup_simulation_test_data(app)

    # 1. Team member login
    sign_in(client, "dev@example.com")

    # Team member gets 403 on simulation page
    resp_view = client.get(f"/simulation?project_id={data['project_id']}")
    assert resp_view.status_code == 403

    # Team member gets 403 on apply simulation
    resp_apply = client.post(
        "/simulation/apply",
        data={
            "sprint_id": data["sprint_id"],
            "scenario_id": 1,
            "action_type": "update_member_capacity",
            "member_id": data["m1_id"],
            "new_available_hours": 10.0,
        },
    )
    assert resp_apply.status_code == 403

    # 2. PM login attempting to apply simulation to another PM's project
    sign_in(client, "pm@example.com")
    resp_cross = client.post(
        "/simulation/apply",
        data={
            "sprint_id": data["other_sprint_id"],
            "scenario_id": 1,
            "action_type": "update_member_capacity",
            "member_id": data["m1_id"],
            "new_available_hours": 10.0,
        },
    )
    assert resp_cross.status_code == 403


def test_simulation_invalid_inputs(app, client):
    """Test that invalid scenario configuration returns appropriate error without crashing."""
    data = setup_simulation_test_data(app)
    sign_in(client, "pm@example.com")

    # Missing member_id for scenario 1
    resp = client.get(
        f"/simulation?project_id={data['project_id']}&sprint_id={data['sprint_id']}&scenario_id=1"
    )
    assert resp.status_code == 200
    assert b"Please select a team member" in resp.data

    # Invalid scenario ID
    resp_inv = client.get(
        f"/simulation?project_id={data['project_id']}&sprint_id={data['sprint_id']}&scenario_id=99"
    )
    assert resp_inv.status_code == 200
    assert b"Invalid simulation scenario." in resp_inv.data

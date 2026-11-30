import pytest
from app import create_app, db
from app.models import AuditLog, Project, ProjectMember, Sprint, Task, TaskAssignment, TeamMember, User


@pytest.fixture
def app(tmp_path):
    database_path = tmp_path / "test_rbac.db"
    test_app = create_app(
        {
            "TESTING": True,
            "WTF_CSRF_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{database_path}",
        }
    )

    with test_app.app_context():
        # Create standard test users: 1 Admin, 2 Project Managers, 2 Team Members
        admin = User(username="admin_user", email="admin@example.com", role="administrator", is_active=True)
        admin.set_password("AdminPass123!")

        pm1 = User(username="pm_alice", email="pm1@example.com", role="project_manager", is_active=True)
        pm1.set_password("PmPass123!")

        pm2 = User(username="pm_bob", email="pm2@example.com", role="project_manager", is_active=True)
        pm2.set_password("PmPass123!")

        dev1 = User(username="dev_carol", email="dev1@example.com", role="team_member", is_active=True)
        dev1.set_password("DevPass123!")

        inactive_dev = User(username="dev_inactive", email="inactive@example.com", role="team_member", is_active=False)
        inactive_dev.set_password("DevPass123!")

        db.session.add_all([admin, pm1, pm2, dev1, inactive_dev])
        db.session.flush()

        # Create TeamMember profiles
        tm1 = TeamMember(name="Carol Developer", email=dev1.email, skills="Python, Flask", available_hours=40, user=dev1)
        db.session.add(tm1)
        db.session.flush()

        # PM1 creates Project 1
        proj1 = Project(name="Project 1 (PM1)", owner=pm1, status="active")
        # PM2 creates Project 2
        proj2 = Project(name="Project 2 (PM2)", owner=pm2, status="active")
        db.session.add_all([proj1, proj2])
        db.session.flush()

        # Add dev1 as member of Project 1
        pm_link = ProjectMember(project=proj1, team_member=tm1)
        db.session.add(pm_link)
        db.session.commit()

    yield test_app

    with test_app.app_context():
        db.session.remove()
        db.engine.dispose()


@pytest.fixture
def client(app):
    return app.test_client()


def sign_in(client, email, password):
    return client.post("/auth/login", data={"email": email, "password": password})


# ==============================================================================
# 1. ADMIN CAPABILITY & RESTRICTION TESTS
# ==============================================================================

def test_admin_can_view_all_users_and_projects(client):
    sign_in(client, "admin@example.com", "AdminPass123!")

    # Admin can view user list
    users_resp = client.get("/admin/users")
    assert users_resp.status_code == 200
    assert b"admin_user" in users_resp.data
    assert b"pm_alice" in users_resp.data

    # Admin can view all projects
    proj_resp = client.get("/projects")
    assert proj_resp.status_code == 200
    assert b"Project 1 (PM1)" in proj_resp.data
    assert b"Project 2 (PM2)" in proj_resp.data

    # Admin can access audit logs and settings
    assert client.get("/admin/audit-logs").status_code == 200
    assert client.get("/admin/settings").status_code == 200


def test_admin_can_create_and_edit_user_roles(app, client):
    sign_in(client, "admin@example.com", "AdminPass123!")

    # Create new project manager
    create_resp = client.post(
        "/admin/users/new",
        data={
            "username": "new_pm",
            "email": "newpm@example.com",
            "password": "Password123!",
            "role": "project_manager",
            "is_active": "y",
        },
    )
    assert create_resp.status_code == 302

    with app.app_context():
        new_user = User.query.filter_by(username="new_pm").first()
        assert new_user is not None
        assert new_user.role == "project_manager"
        assert new_user.is_active is True

    # Change dev_carol role to project_manager
    with app.app_context():
        carol = User.query.filter_by(username="dev_carol").first()
        carol_id = carol.id

    edit_resp = client.post(
        f"/admin/users/{carol_id}/edit",
        data={
            "username": "dev_carol",
            "email": "dev1@example.com",
            "role": "project_manager",
            "is_active": "y",
        },
    )
    assert edit_resp.status_code == 302

    with app.app_context():
        updated_carol = db.session.get(User, carol_id)
        assert updated_carol.role == "project_manager"


def test_admin_cannot_demote_or_deactivate_last_active_admin(app, client):
    sign_in(client, "admin@example.com", "AdminPass123!")

    with app.app_context():
        admin = User.query.filter_by(username="admin_user").first()
        admin_id = admin.id

    # Attempt to demote the sole administrator
    demote_resp = client.post(
        f"/admin/users/{admin_id}/edit",
        data={
            "username": "admin_user",
            "email": "admin@example.com",
            "role": "team_member",
            "is_active": "y",
        },
    )
    assert b"Cannot demote or deactivate the last active Administrator" in demote_resp.data

    with app.app_context():
        admin_check = db.session.get(User, admin_id)
        assert admin_check.role == "administrator"

    # Attempt to deactivate the sole administrator
    deactivate_resp = client.post(f"/admin/users/{admin_id}/toggle-active")
    assert deactivate_resp.status_code == 302

    with app.app_context():
        admin_check2 = db.session.get(User, admin_id)
        assert admin_check2.is_active is True


def test_admin_can_reset_user_password(app, client):
    sign_in(client, "admin@example.com", "AdminPass123!")

    with app.app_context():
        dev = User.query.filter_by(username="dev_carol").first()
        dev_id = dev.id

    reset_resp = client.post(
        f"/admin/users/{dev_id}/reset-password",
        data={"new_password": "NewSecret123!", "confirm_password": "NewSecret123!"},
    )
    assert reset_resp.status_code == 302

    # Verify user can log in with new password
    client.post("/auth/logout")
    login_resp = sign_in(client, "dev1@example.com", "NewSecret123!")
    assert login_resp.status_code == 302
    assert client.get("/").status_code == 200


# ==============================================================================
# 2. PROJECT MANAGER CAPABILITY & ISOLATION TESTS
# ==============================================================================

def test_pm_can_manage_own_project_and_add_members(app, client):
    sign_in(client, "pm1@example.com", "PmPass123!")

    with app.app_context():
        p1 = Project.query.filter_by(name="Project 1 (PM1)").first()
        p1_id = p1.id
        p2 = Project.query.filter_by(name="Project 2 (PM2)").first()
        p2_id = p2.id

    # PM1 can view and edit Project 1
    assert client.get(f"/projects/{p1_id}").status_code == 200
    assert client.get(f"/projects/{p1_id}/edit").status_code == 200

    # PM1 CANNOT edit PM2's Project 2 (Isolation enforcement)
    assert client.get(f"/projects/{p2_id}/edit").status_code == 403
    assert client.post(f"/projects/{p2_id}/delete").status_code == 403


def test_pm_cannot_access_admin_routes(client):
    sign_in(client, "pm1@example.com", "PmPass123!")

    # Access to admin routes must return 403
    assert client.get("/admin/users").status_code == 403
    assert client.get("/admin/users/new").status_code == 403
    assert client.get("/admin/audit-logs").status_code == 403
    assert client.get("/admin/settings").status_code == 403


# ==============================================================================
# 3. TEAM MEMBER RESTRICTION & SELF-SERVICE TESTS
# ==============================================================================

def test_team_member_project_isolation(app, client):
    sign_in(client, "dev1@example.com", "DevPass123!")

    with app.app_context():
        p1 = Project.query.filter_by(name="Project 1 (PM1)").first()
        p1_id = p1.id
        p2 = Project.query.filter_by(name="Project 2 (PM2)").first()
        p2_id = p2.id

    # Dev1 is member of Project 1 -> CAN view
    assert client.get(f"/projects/{p1_id}").status_code == 200

    # Dev1 is NOT member of Project 2 -> CANNOT view (returns 403)
    assert client.get(f"/projects/{p2_id}").status_code == 403

    # Dev1 CANNOT create projects
    assert client.get("/projects/new").status_code == 403
    assert client.post("/projects/new", data={"name": "Hacked Project"}).status_code == 403

    # Dev1 CANNOT access admin
    assert client.get("/admin/users").status_code == 403


def test_team_member_can_update_skills_and_view_profile(app, client):
    sign_in(client, "dev1@example.com", "DevPass123!")

    profile_resp = client.get("/profile")
    assert profile_resp.status_code == 200
    assert b"My Active Assignments" in profile_resp.data

    # Update skills
    update_resp = client.post(
        "/profile",
        data={
            "action": "update_skills",
            "skills": "Python, Flask, Pytest, Docker",
            "available_hours": "35",
            "daily_capacity": "7",
        },
    )
    assert update_resp.status_code == 302

    with app.app_context():
        dev = User.query.filter_by(username="dev_carol").first()
        assert dev.team_member is not None
        assert "Docker" in dev.team_member.skills
        assert dev.team_member.available_hours == 35.0


# ==============================================================================
# 4. SECURITY & AUTHENTICATION TESTS
# ==============================================================================

def test_inactive_account_cannot_login(client):
    login_resp = sign_in(client, "inactive@example.com", "DevPass123!")
    # Must reject login with deactivation flash message
    assert b"account has been deactivated" in login_resp.data
    # Dashboard redirect must not happen
    assert client.get("/").status_code == 302  # redirects to login


def test_audit_logs_recorded(app, client):
    sign_in(client, "admin@example.com", "AdminPass123!")

    with app.app_context():
        logs = AuditLog.query.order_by(AuditLog.created_at.desc()).all()
        actions = [log.action for log in logs]
        assert "user_login" in actions


# ==============================================================================
# 5. SPRINT PLANNING RBAC TESTS
# ==============================================================================

def test_sprint_planning_rbac(app, client):
    """
    Verify:
    1. Team Member cannot access /sprint-planning (403 Forbidden).
    2. Team Member cannot assign or remove tasks to/from sprints (403 Forbidden).
    3. PM can access sprint planning for owned project, but gets 404 for unowned project.
    4. Admin can access sprint planning globally.
    """
    from datetime import date, timedelta
    today = date.today()
    with app.app_context():
        proj1 = Project.query.filter_by(name="Project 1 (PM1)").first()
        proj2 = Project.query.filter_by(name="Project 2 (PM2)").first()
        sprint1 = Sprint(
            name="P1 Sprint",
            project=proj1,
            start_date=today,
            end_date=today + timedelta(days=14),
            status="active",
        )
        task1 = Task(title="P1 Task", project=proj1, estimated_hours=4)
        db.session.add_all([sprint1, task1])
        db.session.commit()
        sprint1_id = sprint1.id
        task1_id = task1.id
        proj1_id = proj1.id
        proj2_id = proj2.id

    # 1. Team Member access
    client.post("/auth/logout")
    sign_in(client, "dev1@example.com", "DevPass123!")
    res = client.get("/sprint-planning")
    assert res.status_code == 403
    res_proj = client.get(f"/projects/{proj1_id}/sprint-planning")
    assert res_proj.status_code == 403

    # Team Member direct POST
    res_assign = client.post(f"/tasks/{task1_id}/assign-sprint", data={"sprint_id": sprint1_id})
    assert res_assign.status_code == 403
    res_remove = client.post(f"/tasks/{task1_id}/remove-sprint")
    assert res_remove.status_code == 403

    # 2. PM access (PM2 accessing Project 1 -> 404)
    client.post("/auth/logout")
    sign_in(client, "pm2@example.com", "PmPass123!")
    res_pm2_unowned = client.get(f"/projects/{proj1_id}/sprint-planning")
    assert res_pm2_unowned.status_code == 404

    # PM1 accessing Project 1 -> 200
    client.post("/auth/logout")
    sign_in(client, "pm1@example.com", "PmPass123!")
    res_pm1_owned = client.get(f"/projects/{proj1_id}/sprint-planning")
    assert res_pm1_owned.status_code == 200

    # 3. Admin access -> 200
    client.post("/auth/logout")
    sign_in(client, "admin@example.com", "AdminPass123!")
    assert client.get("/sprint-planning").status_code == 200
    assert client.get(f"/projects/{proj1_id}/sprint-planning").status_code == 200


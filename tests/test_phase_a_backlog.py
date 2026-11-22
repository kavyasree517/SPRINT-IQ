from datetime import date
import sqlite3
import pytest

from app import create_app, db, _upgrade_phase_a_schema
from app.models import Project, Sprint, Task, TaskAssignment, TeamMember, User


@pytest.fixture
def app(tmp_path):
    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "phase-a-test-secret",
            "WTF_CSRF_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'phase_a.db'}",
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


def setup_projects_and_sprints(app):
    with app.app_context():
        pm1 = User.query.filter_by(username="pm1").first()
        if not pm1:
            pm1 = User(username="pm1", email="pm1@example.com", role="project_manager")
            pm1.set_password("pass123")
            db.session.add(pm1)
            db.session.commit()

        pm2 = User.query.filter_by(username="pm2").first()
        if not pm2:
            pm2 = User(username="pm2", email="pm2@example.com", role="project_manager")
            pm2.set_password("pass123")
            db.session.add(pm2)
            db.session.commit()

        proj1 = Project(
            name="Alpha Project",
            description="First test project",
            status="active",
            owner_id=pm1.id,
            start_date=date(2026, 1, 1),
            end_date=date(2026, 6, 30),
        )
        proj2 = Project(
            name="Beta Project",
            description="Second test project",
            status="active",
            owner_id=pm2.id,
            start_date=date(2026, 1, 1),
            end_date=date(2026, 6, 30),
        )
        db.session.add_all([proj1, proj2])
        db.session.commit()

        sprint1 = Sprint(
            name="Sprint Alpha 1",
            project_id=proj1.id,
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 14),
            status="active",
        )
        sprint2 = Sprint(
            name="Sprint Beta 1",
            project_id=proj2.id,
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 14),
            status="active",
        )
        db.session.add_all([sprint1, sprint2])
        db.session.commit()
        return proj1.id, proj2.id, sprint1.id, sprint2.id


def test_create_task_without_sprint_db_model(app):
    """Test 1: Backlog task can be created with sprint_id=None and valid project_id."""
    add_user(app, "pm1", "project_manager")
    with app.app_context():
        pm = User.query.filter_by(username="pm1").first()
        proj = Project(name="Project X", owner_id=pm.id, status="active")
        db.session.add(proj)
        db.session.commit()

        task = Task(
            title="Unassigned Backlog Item",
            description="Need to do this later",
            project_id=proj.id,
            sprint_id=None,
            priority="high",
            estimated_hours=6.5,
            status="todo",
        )
        db.session.add(task)
        db.session.commit()

        loaded_task = db.session.get(Task, task.id)
        assert loaded_task is not None
        assert loaded_task.sprint_id is None
        assert loaded_task.project_id == proj.id
        assert loaded_task.parent_project.id == proj.id
        assert loaded_task.estimated_hours == 6.5
        assert loaded_task in proj.tasks


def test_create_backlog_task_via_form(app, client):
    """Test 2: PM can create a backlog task using the web form."""
    add_user(app, "pm1", "project_manager")
    proj1_id, _, _, _ = setup_projects_and_sprints(app)

    sign_in(client, "pm1@example.com")
    resp = client.post(
        f"/projects/{proj1_id}/backlog/new",
        data={
            "project_id": proj1_id,
            "title": "Form Backlog Task",
            "description": "Created via backlog form",
            "required_skills": "Python, SQL",
            "priority": "critical",
            "estimated_hours": 12.0,
            "due_date": "",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"Form Backlog Task" in resp.data
    assert b"created." in resp.data

    with app.app_context():
        t = Task.query.filter_by(title="Form Backlog Task").first()
        assert t is not None
        assert t.project_id == proj1_id
        assert t.sprint_id is None
        assert t.priority == "critical"
        assert t.estimated_hours == 12.0
        assert "Python" in t.required_skills


def test_assign_existing_backlog_task_to_sprint(app, client):
    """Test 3: Assigning a backlog task to a sprint updates sprint_id and persists in SQLite."""
    add_user(app, "pm1", "project_manager")
    proj1_id, _, sprint1_id, _ = setup_projects_and_sprints(app)

    with app.app_context():
        task = Task(
            title="Task for Sprint Planning",
            project_id=proj1_id,
            sprint_id=None,
            priority="medium",
            estimated_hours=5.0,
        )
        db.session.add(task)
        db.session.commit()
        task_id = task.id

    sign_in(client, "pm1@example.com")
    resp = client.post(
        f"/tasks/{task_id}/assign-sprint",
        data={"sprint_id": sprint1_id},
        follow_redirects=True,
    )
    assert resp.status_code == 200

    with app.app_context():
        updated_task = db.session.get(Task, task_id)
        assert updated_task.sprint_id == sprint1_id
        assert updated_task.project_id == proj1_id


def test_reject_cross_project_sprint_assignment(app, client):
    """Test 4: System strictly prevents assigning a task to a sprint in another project."""
    add_user(app, "admin", "administrator")
    proj1_id, proj2_id, sprint1_id, sprint2_id = setup_projects_and_sprints(app)

    with app.app_context():
        task = Task(
            title="Alpha Project Task",
            project_id=proj1_id,
            sprint_id=None,
            priority="low",
            estimated_hours=3.0,
        )
        db.session.add(task)
        db.session.commit()
        task_id = task.id

    # Admin signs in and attempts to assign task from proj1 to sprint2 (in proj2)
    sign_in(client, "admin@example.com")
    resp = client.post(
        f"/tasks/{task_id}/assign-sprint",
        data={"sprint_id": sprint2_id},
        follow_redirects=False,
    )
    assert resp.status_code == 400

    # Verify task was NOT moved to sprint2
    with app.app_context():
        t = db.session.get(Task, task_id)
        assert t.sprint_id is None
        assert t.project_id == proj1_id


def test_remove_task_from_sprint_to_backlog(app, client):
    """Test 5: Removing a task from a sprint returns it to the product backlog."""
    add_user(app, "pm1", "project_manager")
    proj1_id, _, sprint1_id, _ = setup_projects_and_sprints(app)

    with app.app_context():
        task = Task(
            title="Sprint Committed Task",
            project_id=proj1_id,
            sprint_id=sprint1_id,
            priority="medium",
            estimated_hours=4.0,
        )
        db.session.add(task)
        db.session.commit()
        task_id = task.id

    sign_in(client, "pm1@example.com")
    resp = client.post(
        f"/tasks/{task_id}/remove-sprint",
        follow_redirects=True,
    )
    assert resp.status_code == 200

    with app.app_context():
        t = db.session.get(Task, task_id)
        assert t.sprint_id is None
        assert t.project_id == proj1_id


def test_edit_and_delete_backlog_task(app, client):
    """Test 6: Backlog task can be edited and deleted with safe redirect."""
    add_user(app, "pm1", "project_manager")
    proj1_id, _, _, _ = setup_projects_and_sprints(app)

    with app.app_context():
        task = Task(
            title="Task to Edit",
            description="Initial desc",
            project_id=proj1_id,
            sprint_id=None,
            priority="low",
            estimated_hours=2.0,
        )
        db.session.add(task)
        db.session.commit()
        task_id = task.id

    sign_in(client, "pm1@example.com")

    # Edit task
    resp = client.post(
        f"/backlog/{task_id}/edit",
        data={
            "project_id": proj1_id,
            "title": "Edited Title",
            "description": "Updated desc",
            "required_skills": "Go",
            "priority": "high",
            "estimated_hours": 8.0,
            "due_date": "",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200

    with app.app_context():
        t = db.session.get(Task, task_id)
        assert t.title == "Edited Title"
        assert t.priority == "high"
        assert t.estimated_hours == 8.0

    # Delete task
    resp_del = client.post(f"/tasks/{task_id}/delete", follow_redirects=True)
    assert resp_del.status_code == 200

    with app.app_context():
        assert db.session.get(Task, task_id) is None


def test_project_manager_authorization_and_isolation(app, client):
    """Test 7: PM cannot manage or assign tasks for another PM's project."""
    add_user(app, "pm1", "project_manager")
    add_user(app, "pm2", "project_manager")
    proj1_id, proj2_id, sprint1_id, sprint2_id = setup_projects_and_sprints(app)

    with app.app_context():
        task2 = Task(
            title="PM2 Backlog Task",
            project_id=proj2_id,
            sprint_id=None,
            priority="medium",
            estimated_hours=4.0,
        )
        db.session.add(task2)
        db.session.commit()
        task2_id = task2.id

    # PM1 signs in and attempts to access/modify PM2's backlog task
    sign_in(client, "pm1@example.com")

    # Cannot edit task belonging to PM2's project
    resp = client.post(
        f"/backlog/{task2_id}/edit",
        data={"project_id": proj2_id, "title": "Hacked", "priority": "high", "estimated_hours": 1},
    )
    assert resp.status_code == 403

    # Cannot delete task belonging to PM2's project
    resp = client.post(f"/tasks/{task2_id}/delete")
    assert resp.status_code == 403

    # Cannot move task belonging to PM2's project
    resp = client.post(
        f"/tasks/{task2_id}/assign-sprint",
        data={"sprint_id": sprint2_id},
    )
    assert resp.status_code == 403


def test_team_member_access_restrictions(app, client):
    """Test 8: Team member cannot create, edit, delete, or reassign backlog tasks."""
    add_user(app, "member1", "team_member")
    proj1_id, _, sprint1_id, _ = setup_projects_and_sprints(app)

    with app.app_context():
        task = Task(
            title="Protected Backlog Task",
            project_id=proj1_id,
            sprint_id=None,
            priority="medium",
            estimated_hours=4.0,
        )
        db.session.add(task)
        db.session.commit()
        task_id = task.id

    sign_in(client, "member1@example.com")

    # Team member gets 403 on create
    resp = client.post(f"/projects/{proj1_id}/backlog/new", data={"title": "Unauthorized"})
    assert resp.status_code == 403

    # Team member gets 403 on edit
    resp = client.post(f"/backlog/{task_id}/edit", data={"title": "Unauthorized"})
    assert resp.status_code == 403

    # Team member gets 403 on delete
    resp = client.post(f"/tasks/{task_id}/delete")
    assert resp.status_code == 403

    # Team member gets 403 on assign to sprint
    resp = client.post(f"/tasks/{task_id}/assign-sprint", data={"sprint_id": sprint1_id})
    assert resp.status_code == 403


def test_kanban_ajax_status_update(app, client):
    """Test 9: Kanban status update with XMLHttpRequest succeeds and returns JSON."""
    add_user(app, "pm1", "project_manager")
    proj1_id, _, sprint1_id, _ = setup_projects_and_sprints(app)

    with app.app_context():
        task = Task(
            title="Kanban Task",
            project_id=proj1_id,
            sprint_id=sprint1_id,
            status="todo",
            priority="high",
            estimated_hours=5.0,
        )
        db.session.add(task)
        db.session.commit()
        task_id = task.id

    sign_in(client, "pm1@example.com")

    resp = client.post(
        f"/tasks/{task_id}/status",
        data={"status": "in_progress"},
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert resp.status_code == 200
    json_data = resp.get_json()
    assert json_data["status"] == "success"
    assert json_data["new_status"] == "in_progress"

    with app.app_context():
        t = db.session.get(Task, task_id)
        assert t.status == "in_progress"


def test_migration_preserves_existing_tasks(tmp_path):
    """Test 10: Schema migration safely populates project_id for legacy tasks and preserves all data."""
    db_file = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_file))
    cur = conn.cursor()

    # Create legacy schema where sprint_id is NOT NULL and tasks has no project_id
    cur.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT, email TEXT, role TEXT, password_hash TEXT, created_at DATETIME);")
    cur.execute("CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT, description TEXT, status TEXT, start_date DATE, end_date DATE, owner_id INTEGER, created_at DATETIME);")
    cur.execute("CREATE TABLE sprints (id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, name TEXT, sprint_goal TEXT, start_date DATE, end_date DATE, status TEXT, created_at DATETIME);")
    cur.execute("""CREATE TABLE tasks (
        id INTEGER PRIMARY KEY,
        sprint_id INTEGER NOT NULL,
        title TEXT NOT NULL,
        description TEXT,
        required_skills TEXT,
        priority TEXT NOT NULL,
        status TEXT NOT NULL,
        estimated_hours REAL NOT NULL,
        actual_hours REAL NOT NULL,
        due_date DATE,
        created_at DATETIME
    );""")

    # Insert legacy rows
    cur.execute("INSERT INTO projects (id, name, status) VALUES (1, 'Legacy Project', 'active');")
    cur.execute("INSERT INTO sprints (id, project_id, name, status) VALUES (10, 1, 'Legacy Sprint', 'active');")
    cur.execute("""INSERT INTO tasks (id, sprint_id, title, priority, status, estimated_hours, actual_hours)
                   VALUES (100, 10, 'Legacy Task A', 'medium', 'todo', 4.0, 0.0);""")
    cur.execute("""INSERT INTO tasks (id, sprint_id, title, priority, status, estimated_hours, actual_hours)
                   VALUES (101, 10, 'Legacy Task B', 'high', 'in_progress', 8.0, 2.0);""")
    conn.commit()
    conn.close()

    # Now create app with this database, which runs _upgrade_phase_a_schema
    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "migration-test-secret",
            "WTF_CSRF_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{db_file}",
        }
    )

    with app.app_context():
        t100 = db.session.get(Task, 100)
        t101 = db.session.get(Task, 101)
        assert t100 is not None
        assert t100.project_id == 1
        assert t100.sprint_id == 10
        assert t100.title == "Legacy Task A"

        assert t101 is not None
        assert t101.project_id == 1
        assert t101.sprint_id == 10
        assert t101.title == "Legacy Task B"

        # Verify that we can now insert a backlog task with sprint_id=None
        backlog_t = Task(
            title="New Backlog Item",
            project_id=1,
            sprint_id=None,
            priority="low",
            estimated_hours=2.0,
        )
        db.session.add(backlog_t)
        db.session.commit()
        assert backlog_t.id is not None
        assert backlog_t.sprint_id is None

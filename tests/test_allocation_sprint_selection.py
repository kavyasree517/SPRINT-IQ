from datetime import date, timedelta
import pytest
from app import create_app, db
from app.models import Project, Sprint, User

@pytest.fixture
def app(tmp_path):
    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-alloc-secret",
            "WTF_CSRF_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'alloc_test.db'}",
        }
    )
    with app.app_context():
        db.create_all()
        admin = User(username="admin_user", email="admin@example.com", role="administrator")
        admin.set_password("Password123!")
        db.session.add(admin)
        db.session.commit()

        p1 = Project(name="Project Alpha", description="Desc Alpha", owner_id=admin.id)
        p2 = Project(name="Project Beta", description="Desc Beta", owner_id=admin.id)
        db.session.add_all([p1, p2])
        db.session.commit()

        today = date.today()
        s1 = Sprint(name="Sprint 1", project_id=p1.id, start_date=today, end_date=today + timedelta(days=14))
        s2 = Sprint(name="Sprint 2", project_id=p2.id, start_date=today, end_date=today + timedelta(days=14))
        db.session.add_all([s1, s2])
        db.session.commit()

    yield app
    with app.app_context():
        db.session.remove()
        db.engine.dispose()

@pytest.fixture
def client(app):
    return app.test_client()

def test_allocation_sprint_selection_and_session_persistence(client, app):
    """
    Verify:
    1. Visiting /allocations without query params picks default sprint.
    2. Selecting sprint_id=2 explicitly displays sprint 2 and stores it in session.
    3. Subsequent request without query params (simulating page refresh F5) retains sprint_id=2.
    4. Auto-submit attributes exist in HTML template.
    """
    with app.app_context():
        sprints = Sprint.query.order_by(Sprint.id).all()
        sprint1, sprint2 = sprints[0], sprints[1]

    # Login as admin
    client.post("/auth/login", data={"email": "admin@example.com", "password": "Password123!"})

    # 1. Initial visit
    res = client.get("/allocations")
    assert res.status_code == 200
    html = res.data.decode("utf-8")
    assert 'onchange="this.form.submit()"' in html
    assert 'id="sprint_id"' in html

    # 2. Explicit selection of sprint2
    res2 = client.get(f"/allocations?sprint_id={sprint2.id}")
    assert res2.status_code == 200
    html2 = res2.data.decode("utf-8")
    assert f'value="{sprint2.id}" selected' in html2

    # 3. Simulate page refresh (GET /allocations without sprint_id parameter)
    res3 = client.get("/allocations")
    assert res3.status_code == 200
    html3 = res3.data.decode("utf-8")
    # Must remember sprint2 from session!
    assert f'value="{sprint2.id}" selected' in html3

    # 4. Explicit selection back to sprint1
    res4 = client.get(f"/allocations?sprint_id={sprint1.id}")
    assert res4.status_code == 200
    html4 = res4.data.decode("utf-8")
    assert f'value="{sprint1.id}" selected' in html4

    # 5. Simulate refresh again
    res5 = client.get("/allocations")
    assert res5.status_code == 200
    html5 = res5.data.decode("utf-8")
    assert f'value="{sprint1.id}" selected' in html5

import re
from app import create_app, db
from app.models import User, Task

def run_verifications():
    app = create_app()
    with app.app_context():
        client = app.test_client()

        print("=== 1. VERIFY DEMO LOGIN FOR ALL 3 ROLES ===")
        # Get CSRF token from login page
        login_page = client.get("/auth/login").get_data(as_text=True)
        csrf_meta_match = re.search(r'<meta\s+name=["\']csrf-token["\']\s+content=["\']([^"\']+)["\']', login_page)
        assert csrf_meta_match is not None, "CSRF meta tag not found in <head>"
        csrf_token = csrf_meta_match.group(1)
        print(f" [PASS] meta csrf-token tag found with valid token: {csrf_token[:20]}...")

        roles_tested = [
            ("admin@sprintiq.com", "AdminPass123!", "administrator", "/admin/users"),
            ("pm@sprintiq.com", "PmPass123!", "project_manager", "/allocations"),
            ("dev@sprintiq.com", "DevPass123!", "team_member", "/profile")
        ]
        for email, password, role, probe_url in roles_tested:
            # Login with CSRF token
            login_res = client.post("/auth/login", data={"email": email, "password": password, "csrf_token": csrf_token})
            assert login_res.status_code == 302, f"Login failed for {email}: {login_res.status_code}"
            probe_res = client.get(probe_url)
            assert probe_res.status_code == 200, f"Access failed for {email} to {probe_url}: {probe_res.status_code}"
            print(f" [PASS] {role.title()} ({email}) logged in successfully and accessed {probe_url}")
            client.post("/auth/logout", data={"csrf_token": csrf_token})

        print("\n=== 2. VERIFY CSRF META TAG IN BASE.HTML ===")
        login_page = client.get("/auth/login").get_data(as_text=True)
        csrf_meta_match = re.search(r'<meta\s+name=["\']csrf-token["\']\s+content=["\']([^"\']+)["\']', login_page)
        assert csrf_meta_match is not None, "CSRF meta tag not found in <head>"
        csrf_token = csrf_meta_match.group(1)
        print(f" [PASS] meta csrf-token tag found with valid token: {csrf_token[:20]}...")

        print("\n=== 3. VERIFY KANBAN AJAX FETCH AND DB PERSISTENCE ===")
        # Sign in as Admin to test global task status update
        login_res = client.post("/auth/login", data={"email": "admin@sprintiq.com", "password": "AdminPass123!", "csrf_token": csrf_token})
        assert login_res.status_code == 302, f"Admin Login failed: {login_res.status_code}"
        task = Task.query.first()
        original_status = task.status
        target_status = "in_progress" if original_status != "in_progress" else "done"

        # Send AJAX POST to the corrected route (/tasks/<id>/status)
        ajax_res = client.post(
            f"/tasks/{task.id}/status",
            data={"status": target_status, "csrf_token": csrf_token},
            headers={"X-Requested-With": "XMLHttpRequest"}
        )
        assert ajax_res.status_code == 200, f"AJAX status update returned {ajax_res.status_code}"
        json_data = ajax_res.get_json()
        assert json_data.get("status") == "success", f"Expected success status, got {json_data}"
        assert json_data.get("new_status") == target_status

        # Verify Database Persistence
        db.session.expire_all()
        updated_task = db.session.get(Task, task.id)
        assert updated_task.status == target_status, f"Database persistence failed: {updated_task.status}"
        print(f" [PASS] Task {task.id} updated from '{original_status}' to '{target_status}' via AJAX, persisted in SQLite")

        # Revert task status
        revert_res = client.post(
            f"/tasks/{task.id}/status",
            data={"status": original_status, "csrf_token": csrf_token},
            headers={"X-Requested-With": "XMLHttpRequest"}
        )
        assert revert_res.status_code == 200
        db.session.expire_all()
        assert db.session.get(Task, task.id).status == original_status
        print(f" [PASS] Task {task.id} reverted cleanly to '{original_status}'")

        print("\n=== 4. VERIFY CSRF-PROTECTED API REQUEST ===")
        # Attempt API write with valid CSRF header
        api_res_valid = client.patch(
            f"/api/tasks/{task.id}",
            json={"status": target_status},
            headers={"X-CSRFToken": csrf_token}
        )
        assert api_res_valid.status_code == 200, f"API write with CSRF header failed: {api_res_valid.status_code}"
        print(" [PASS] API write request with X-CSRFToken succeeded (HTTP 200)")

        # Attempt API write with MISSING CSRF header -> should be rejected with 400
        api_res_invalid = client.patch(
            f"/api/tasks/{task.id}",
            json={"status": original_status}
        )
        assert api_res_invalid.status_code == 400, f"API write without CSRF should return 400, got {api_res_invalid.status_code}"
        print(" [PASS] API write request without CSRF token properly blocked (HTTP 400)")

        # Revert via API
        client.patch(f"/api/tasks/{task.id}", json={"status": original_status}, headers={"X-CSRFToken": csrf_token})
        print("\nALL TARGETED VERIFICATION CHECKS PASSED SUCCESSFULLY!")

if __name__ == "__main__":
    run_verifications()

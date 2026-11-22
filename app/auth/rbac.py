from functools import wraps
from flask import abort, request
from flask_login import current_user, login_required


def roles_required(*roles):
    """Require user to be authenticated and possess one of the specified global roles."""
    def decorator(view):
        @wraps(view)
        @login_required
        def wrapped(*args, **kwargs):
            if not current_user.is_authenticated or current_user.role not in roles:
                abort(403)
            return view(*args, **kwargs)

        return wrapped

    return decorator


def admin_required(view):
    """Require user to have administrator role."""
    return roles_required("administrator")(view)


def project_manager_required(view):
    """Require user to have project_manager role."""
    return roles_required("project_manager")(view)


def management_required(view):
    """Require user to have administrator or project_manager role."""
    return roles_required("administrator", "project_manager")(view)


def can_manage_project(project, user=None):
    """Check if the user is authorized to edit/manage/delete the project, its sprints and tasks."""
    user = user or current_user
    if not getattr(user, "is_authenticated", False):
        return False
    if user.role == "administrator":
        return True
    if user.role == "project_manager":
        return project.owner_id == user.id
    return False


def can_view_project(project, user=None):
    """Check if the user is authorized to view the project details, sprints and tasks."""
    user = user or current_user
    if not getattr(user, "is_authenticated", False):
        return False
    if user.role == "administrator":
        return True
    if user.role == "project_manager":
        if project.owner_id == user.id or project.owner_id is None:
            return True
        if user.team_member and any(
            m.team_member_id == user.team_member.id for m in project.memberships
        ):
            return True
        return False
    if user.role == "team_member":
        if user.team_member and any(
            m.team_member_id == user.team_member.id for m in project.memberships
        ):
            return True
        # Also allow viewing if user has a task assigned in this project
        if user.team_member and any(
            assignment.team_member_id == user.team_member.id
            for sprint in project.sprints
            for task in sprint.tasks
            for assignment in task.assignments
        ):
            return True
        return False
    return False


def can_change_task_status(task, user=None):
    """Check if the user can transition the task status (Kanban move)."""
    user = user or current_user
    if not getattr(user, "is_authenticated", False):
        return False
    proj = task.project or (task.sprint.project if task.sprint else None)
    if proj and can_manage_project(proj, user):
        return True
    if user.team_member and any(
        assignment.team_member_id == user.team_member.id
        for assignment in task.assignments
    ):
        return True
    return False


def get_client_ip():
    """Extract client IP address safely from request headers."""
    if request.headers.get("X-Forwarded-For"):
        return request.headers.get("X-Forwarded-For").split(",")[0].strip()
    return request.remote_addr

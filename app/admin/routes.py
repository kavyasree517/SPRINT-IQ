from flask import (
    current_app,
    flash,
    redirect,
    render_template,
    request,
    url_for,
    abort,
)
from flask_login import current_user
from sqlalchemy.exc import IntegrityError

from . import admin_bp
from .forms import AdminPasswordResetForm, UserCreateForm, UserEditForm
from .. import db
from ..auth.rbac import admin_required, get_client_ip
from ..models import AuditLog, Project, Sprint, Task, TeamMember, User


@admin_bp.route("/users")
@admin_required
def users():
    search = request.args.get("q", "").strip()
    role_filter = request.args.get("role", "").strip()
    status_filter = request.args.get("status", "").strip()

    query = User.query.order_by(User.created_at.desc())
    if search:
        query = query.filter(
            (User.username.ilike(f"%{search}%")) | (User.email.ilike(f"%{search}%"))
        )
    if role_filter in {"administrator", "project_manager", "team_member"}:
        query = query.filter_by(role=role_filter)
    if status_filter == "active":
        query = query.filter_by(is_active=True)
    elif status_filter == "inactive":
        query = query.filter_by(is_active=False)

    user_list = query.all()
    active_admin_count = User.count_active_admins()

    return render_template(
        "admin/users.html",
        users=user_list,
        search=search,
        role_filter=role_filter,
        status_filter=status_filter,
        active_admin_count=active_admin_count,
    )


@admin_bp.route("/users/new", methods=["GET", "POST"])
@admin_required
def create_user():
    form = UserCreateForm()
    if form.validate_on_submit():
        new_user = User(
            username=form.username.data,
            email=form.email.data,
            role=form.role.data,
            is_active=form.is_active.data,
        )
        new_user.set_password(form.password.data)
        db.session.add(new_user)
        try:
            db.session.commit()
            AuditLog.log(
                action="admin_create_user",
                entity_type="User",
                entity_id=new_user.id,
                user=current_user,
                details=f"Created user {new_user.username} with role {new_user.role}",
                ip_address=get_client_ip(),
            )
            flash(f"User '{new_user.username}' created successfully.", "success")
            return redirect(url_for("admin.users"))
        except IntegrityError:
            db.session.rollback()
            flash("A user with this username or email already exists.", "danger")

    return render_template(
        "admin/user_form.html",
        title="Create New User",
        form=form,
        is_edit=False,
    )


@admin_bp.route("/users/<int:user_id>/edit", methods=["GET", "POST"])
@admin_required
def edit_user(user_id):
    user = db.session.get(User, user_id)
    if not user:
        abort(404)

    form = UserEditForm(original_user=user, obj=user)
    if form.validate_on_submit():
        old_role = user.role
        new_role = form.role.data
        new_active = form.is_active.data

        # SAFETY CHECK: Protect last active administrator from demotion or deactivation
        if user.role == "administrator" and user.is_active:
            active_admins = User.count_active_admins()
            if active_admins <= 1 and (new_role != "administrator" or not new_active):
                flash(
                    "Cannot demote or deactivate the last active Administrator. "
                    "Promote another administrator first.",
                    "danger",
                )
                return render_template(
                    "admin/user_form.html",
                    title=f"Edit User: {user.username}",
                    form=form,
                    user=user,
                    is_edit=True,
                )

        changes = []
        if user.username != form.username.data:
            changes.append(f"username: {user.username} -> {form.username.data}")
            user.username = form.username.data
        if user.email != form.email.data:
            changes.append(f"email: {user.email} -> {form.email.data}")
            user.email = form.email.data
        if user.role != new_role:
            changes.append(f"role: {old_role} -> {new_role}")
            user.role = new_role
        if user.is_active != new_active:
            changes.append(f"active: {user.is_active} -> {new_active}")
            user.is_active = new_active

        try:
            db.session.commit()
            if changes:
                AuditLog.log(
                    action="admin_edit_user",
                    entity_type="User",
                    entity_id=user.id,
                    user=current_user,
                    details="; ".join(changes),
                    ip_address=get_client_ip(),
                )
            flash(f"User '{user.username}' updated successfully.", "success")
            return redirect(url_for("admin.users"))
        except IntegrityError:
            db.session.rollback()
            flash("Username or email already in use.", "danger")

    return render_template(
        "admin/user_form.html",
        title=f"Edit User: {user.username}",
        form=form,
        user=user,
        is_edit=True,
    )


@admin_bp.route("/users/<int:user_id>/toggle-active", methods=["POST"])
@admin_required
def toggle_user_active(user_id):
    user = db.session.get(User, user_id)
    if not user:
        abort(404)

    # SAFETY CHECK: Protect last active administrator from deactivation
    if user.role == "administrator" and user.is_active:
        if User.count_active_admins() <= 1:
            flash("Cannot deactivate the last active Administrator.", "danger")
            return redirect(url_for("admin.users"))

    user.is_active = not user.is_active
    db.session.commit()

    action = "account_activated" if user.is_active else "account_deactivated"
    AuditLog.log(
        action=action,
        entity_type="User",
        entity_id=user.id,
        user=current_user,
        details=f"Account status changed to {'active' if user.is_active else 'inactive'}",
        ip_address=get_client_ip(),
    )

    state_str = "activated" if user.is_active else "deactivated"
    flash(f"User '{user.username}' has been {state_str}.", "info")
    return redirect(url_for("admin.users"))


@admin_bp.route("/users/<int:user_id>/reset-password", methods=["GET", "POST"])
@admin_required
def reset_password(user_id):
    user = db.session.get(User, user_id)
    if not user:
        abort(404)

    form = AdminPasswordResetForm()
    if form.validate_on_submit():
        user.set_password(form.new_password.data)
        db.session.commit()

        AuditLog.log(
            action="admin_reset_password",
            entity_type="User",
            entity_id=user.id,
            user=current_user,
            details=f"Password reset by administrator {current_user.username}",
            ip_address=get_client_ip(),
        )
        flash(f"Password for user '{user.username}' has been reset successfully.", "success")
        return redirect(url_for("admin.users"))

    return render_template(
        "admin/reset_password.html",
        user=user,
        form=form,
    )


@admin_bp.route("/audit-logs")
@admin_required
def audit_logs():
    action_filter = request.args.get("action", "").strip()
    entity_filter = request.args.get("entity", "").strip()

    query = AuditLog.query.order_by(AuditLog.created_at.desc())
    if action_filter:
        query = query.filter_by(action=action_filter)
    if entity_filter:
        query = query.filter_by(entity_type=entity_filter)

    logs = query.limit(100).all()
    actions = [
        row[0]
        for row in db.session.query(AuditLog.action).distinct().order_by(AuditLog.action).all()
    ]
    entities = [
        row[0]
        for row in db.session.query(AuditLog.entity_type).distinct().order_by(AuditLog.entity_type).all()
    ]

    return render_template(
        "admin/audit_logs.html",
        logs=logs,
        actions=actions,
        entities=entities,
        selected_action=action_filter,
        selected_entity=entity_filter,
    )


@admin_bp.route("/settings")
@admin_required
def settings():
    thresholds = {
        "ALLOCATION_OVERLOAD_THRESHOLD": current_app.config.get("ALLOCATION_OVERLOAD_THRESHOLD", 100),
        "ALLOCATION_UNDERUTILIZED_THRESHOLD": current_app.config.get("ALLOCATION_UNDERUTILIZED_THRESHOLD", 50),
        "RISK_DEADLINE_WARNING_DAYS": current_app.config.get("RISK_DEADLINE_WARNING_DAYS", 5),
        "RISK_DEADLINE_HIGH_DAYS": current_app.config.get("RISK_DEADLINE_HIGH_DAYS", 1),
        "RISK_DEADLINE_MEDIUM_DAYS": current_app.config.get("RISK_DEADLINE_MEDIUM_DAYS", 3),
        "RISK_OVERDUE_MEDIUM_DAYS": current_app.config.get("RISK_OVERDUE_MEDIUM_DAYS", 3),
        "RISK_OVERDUE_HIGH_DAYS": current_app.config.get("RISK_OVERDUE_HIGH_DAYS", 8),
        "RISK_OVERLOAD_MEDIUM_PERCENT": current_app.config.get("RISK_OVERLOAD_MEDIUM_PERCENT", 110),
        "RISK_OVERLOAD_HIGH_PERCENT": current_app.config.get("RISK_OVERLOAD_HIGH_PERCENT", 125),
        "RISK_SPRINT_WARNING_DAYS": current_app.config.get("RISK_SPRINT_WARNING_DAYS", 5),
        "RISK_SPRINT_LOW_LOAD_RATIO": current_app.config.get("RISK_SPRINT_LOW_LOAD_RATIO", 0.7),
        "RISK_SPRINT_MEDIUM_LOAD_RATIO": current_app.config.get("RISK_SPRINT_MEDIUM_LOAD_RATIO", 0.85),
        "RISK_SPRINT_HIGH_LOAD_RATIO": current_app.config.get("RISK_SPRINT_HIGH_LOAD_RATIO", 1.0),
    }
    stats = {
        "total_users": User.query.count(),
        "active_users": User.query.filter_by(is_active=True).count(),
        "total_projects": Project.query.count(),
        "total_sprints": Sprint.query.count(),
        "total_tasks": Task.query.count(),
        "total_team_members": TeamMember.query.count(),
        "total_audit_logs": AuditLog.query.count(),
    }
    return render_template(
        "admin/settings.html",
        thresholds=thresholds,
        stats=stats,
        app_env=current_app.config.get("ENV", "development"),
        database_uri=str(current_app.config.get("SQLALCHEMY_DATABASE_URI", "")),
    )

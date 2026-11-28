from datetime import datetime
import json
from functools import wraps

from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from .. import db
from ..auth.rbac import can_view_project, can_manage_project, management_required, get_client_ip
from ..models import (
    AllocationRejection,
    AuditLog,
    Project,
    ProjectMember,
    Sprint,
    Task,
    TaskAssignment,
    TeamMember,
    User,
)
from .allocation import (
    candidate_score,
    member_workload,
    ranked_recommendations,
    skill_match_score,
)
from .analytics import (
    calculate_deadline_adherence,
    calculate_planning_efficiency,
    calculate_task_health,
    calculate_velocity_and_trends,
    calculate_workload_balance,
    generate_csv_report,
    generate_pdf_report,
)
from .forms import (
    AllocationOverrideForm,
    BacklogTaskForm,
    ProjectForm,
    SprintForm,
    TaskForm,
    TeamMemberForm,
)
from .risk_analysis import (
    RISK_CATEGORIES,
    RISK_SEVERITIES,
    build_risk_alerts,
)
from .simulation import (
    run_scenario_1_absence,
    run_scenario_2_scope_creep,
    run_scenario_3_reassignment,
    run_scenario_4_deadline_compression,
    run_scenario_5_skill_bottleneck,
    run_scenario_6_overtime_boost,
)


management_bp = Blueprint("management", __name__)
TASK_STATUSES = (("todo", "To Do"), ("in_progress", "In Progress"), ("done", "Done"))
PRIORITY_ORDER = ["critical", "high", "medium", "low"]




def get_project_or_404(project_id):
    project = db.session.get(Project, project_id)
    if project is None:
        abort(404)
    return project


def get_sprint_or_404(sprint_id):
    sprint = db.session.get(Sprint, sprint_id)
    if sprint is None:
        abort(404)
    return sprint


def get_task_or_404(task_id):
    task = db.session.get(Task, task_id)
    if task is None:
        abort(404)
    return task


def get_task_project(task):
    return task.project or (task.sprint.project if task.sprint else None)


def check_project_permission(project):
    if not can_manage_project(project):
        abort(403)


def populate_task_choices(form, projects, members):
    form.sprint_id.choices = {
        str(sprint.id): f"{sprint.project.name} / {sprint.name}"
        for project in projects
        for sprint in project.sprints
    }
    form.team_member_ids.choices = {
        member.id: f"{member.name} ({member.email})" if member.email else member.name
        for member in members
    }


def reconcile_assignments(task, team_member_ids, assigned_hours):
    assignments = {assignment.team_member_id: assignment for assignment in task.assignments}
    selected_ids = set(team_member_ids)
    for member_id, assignment in assignments.items():
        if member_id not in selected_ids:
            task.assignments.remove(assignment)
            db.session.delete(assignment)

    for member_id in selected_ids:
        assignment = assignments.get(member_id)
        if assignment is None:
            assignment = TaskAssignment(
                team_member_id=member_id,
                assigned_hours=assigned_hours or 0,
            )
            task.assignments.append(assignment)
        else:
            assignment.assigned_hours = assigned_hours or 0


def populate_task(task, form, sprint):
    task.sprint = sprint
    task.title = form.title.data.strip()
    task.description = form.description.data
    task.required_skills = form.required_skills.data or ""
    task.priority = form.priority.data
    task.estimated_hours = form.estimated_hours.data
    task.status = form.status.data
    task.due_date = form.due_date.data


def validate_task_assignments(form, sprint, task_id=None):
    assigned_hours = form.assigned_hours.data or 0
    has_override = form.confirm_allocation_override.data
    for member_id in form.team_member_ids.data or []:
        member = db.session.get(TeamMember, member_id)
        if member is None:
            abort(400)
        workload = member_workload(
            member,
            sprint,
            current_app.config["ALLOCATION_UNDERUTILIZED_THRESHOLD"],
            current_app.config["ALLOCATION_OVERLOAD_THRESHOLD"],
            exclude_task_id=task_id,
        )
        has_skill_match = skill_match_score(
            form.required_skills.data, member.skills
        ) > 0
        has_capacity = (
            workload["capacity"] > 0
            and workload["remaining"] >= assigned_hours
        )
        if (not has_skill_match or not has_capacity) and not has_override:
            reasons = []
            if not has_skill_match:
                reasons.append("no matching required skills")
            if not has_capacity:
                reasons.append("insufficient remaining sprint capacity")
            form.team_member_ids.errors.append(
                f"{member.name}: {', '.join(reasons)}. Confirm the override to continue."
            )
            return False
    return True


def can_change_task_status(task):
    proj = get_task_project(task)
    if proj and can_manage_project(proj):
        return True
    return any(
        assignment.team_member.user_id == current_user.id
        for assignment in task.assignments
        if assignment.team_member
    )


def allocation_workloads(sprint, members):
    underutilized_threshold = current_app.config["ALLOCATION_UNDERUTILIZED_THRESHOLD"]
    overload_threshold = current_app.config["ALLOCATION_OVERLOAD_THRESHOLD"]
    return [
        member_workload(
            member,
            sprint,
            underutilized_threshold,
            overload_threshold,
        )
        for member in members
    ]


def allocation_redirect(task):
    return redirect(
        url_for("management.allocations", sprint_id=task.sprint_id)
    )


@management_bp.route("/projects")
@login_required
def projects():
    all_projects = Project.query.order_by(Project.created_at.desc(), Project.name).all()
    project_list = [p for p in all_projects if can_view_project(p)]
    return render_template(
        "management/projects.html",
        projects=project_list,
        can_create=current_user.role in {"administrator", "project_manager"},
        can_manage=can_manage_project,
    )


@management_bp.route("/sprints")
@login_required
def sprints():
    all_sprints = Sprint.query.join(Project).order_by(
        Project.name, Sprint.start_date
    ).all()
    sprint_list = [s for s in all_sprints if can_view_project(s.project)]
    return render_template("management/sprints.html", sprints=sprint_list)


@management_bp.route("/projects/new", methods=["GET", "POST"])
@management_required
def create_project():
    form = ProjectForm()
    if form.validate_on_submit():
        if form.start_date.data and form.end_date.data and form.end_date.data < form.start_date.data:
            form.end_date.errors.append("End date must be on or after the start date.")
        else:
            project = Project(
                owner_id=current_user.id,
                name=form.name.data.strip(),
                description=form.description.data,
                start_date=form.start_date.data,
                end_date=form.end_date.data,
                status=form.status.data,
            )
            db.session.add(project)
            db.session.flush()
            if current_user.team_member:
                db.session.add(
                    ProjectMember(project=project, team_member=current_user.team_member)
                )
            db.session.commit()
            AuditLog.log(
                action="project_created",
                entity_type="Project",
                entity_id=project.id,
                user=current_user,
                project_id=project.id,
                details=f"Created project '{project.name}'",
                ip_address=get_client_ip(),
            )
            flash("Project created.", "success")
            return redirect(url_for("management.project_detail", project_id=project.id))
    return render_template(
        "management/form.html",
        title="Create project",
        form=form,
        back_url=url_for("management.projects"),
    )


@management_bp.route("/projects/<int:project_id>")
@login_required
def project_detail(project_id):
    project = get_project_or_404(project_id)
    if not can_view_project(project):
        abort(403)
    existing_ids = {m.team_member_id for m in project.memberships}
    available_members = (
        TeamMember.query.filter(~TeamMember.id.in_(existing_ids))
        .order_by(TeamMember.name)
        .all()
        if existing_ids
        else TeamMember.query.order_by(TeamMember.name).all()
    )
    return render_template(
        "management/project_detail.html",
        project=project,
        can_manage=can_manage_project(project),
        available_members=available_members,
    )


@management_bp.route("/projects/<int:project_id>/members/add", methods=["POST"])
@management_required
def add_project_member(project_id):
    project = get_project_or_404(project_id)
    check_project_permission(project)
    member_id = request.form.get("team_member_id", type=int)
    if not member_id:
        flash("Select a team member to add.", "warning")
        return redirect(url_for("management.project_detail", project_id=project.id))
    member = db.session.get(TeamMember, member_id)
    if not member:
        abort(404)
    existing = ProjectMember.query.filter_by(
        project_id=project.id, team_member_id=member.id
    ).first()
    if existing:
        flash(f"{member.name} is already a member of this project.", "info")
    else:
        membership = ProjectMember(project=project, team_member=member)
        db.session.add(membership)
        db.session.commit()
        AuditLog.log(
            action="project_member_added",
            entity_type="ProjectMember",
            entity_id=membership.id,
            user=current_user,
            project_id=project.id,
            details=f"Added {member.name} to {project.name}",
            ip_address=get_client_ip(),
        )
        flash(f"Added {member.name} to project.", "success")
    return redirect(url_for("management.project_detail", project_id=project.id))


@management_bp.route(
    "/projects/<int:project_id>/members/<int:member_id>/remove", methods=["POST"]
)
@management_required
def remove_project_member(project_id, member_id):
    project = get_project_or_404(project_id)
    check_project_permission(project)
    membership = ProjectMember.query.filter_by(
        project_id=project.id, team_member_id=member_id
    ).first()
    if not membership:
        flash("Membership not found.", "warning")
        return redirect(url_for("management.project_detail", project_id=project.id))
    member_name = membership.team_member.name
    db.session.delete(membership)
    db.session.commit()
    AuditLog.log(
        action="project_member_removed",
        entity_type="ProjectMember",
        entity_id=member_id,
        user=current_user,
        project_id=project.id,
        details=f"Removed {member_name} from project {project.name}. Historical assignments preserved.",
        ip_address=get_client_ip(),
    )
    flash(
        f"Removed {member_name} from project. Historical assignments preserved.",
        "info",
    )
    return redirect(url_for("management.project_detail", project_id=project.id))


@management_bp.route("/projects/<int:project_id>/edit", methods=["GET", "POST"])
@management_required
def edit_project(project_id):
    project = get_project_or_404(project_id)
    check_project_permission(project)
    form = ProjectForm(obj=project)
    if form.validate_on_submit():
        if form.start_date.data and form.end_date.data and form.end_date.data < form.start_date.data:
            form.end_date.errors.append("End date must be on or after the start date.")
        elif form.start_date.data and any(
            sprint.start_date < form.start_date.data for sprint in project.sprints
        ):
            form.start_date.errors.append(
                "Project start date cannot be after an existing sprint starts."
            )
        elif form.end_date.data and any(
            sprint.end_date > form.end_date.data for sprint in project.sprints
        ):
            form.end_date.errors.append(
                "Project end date cannot be before an existing sprint ends."
            )
        else:
            project.name = form.name.data.strip()
            project.description = form.description.data
            project.start_date = form.start_date.data
            project.end_date = form.end_date.data
            project.status = form.status.data
            db.session.commit()
            AuditLog.log(
                action="project_updated",
                entity_type="Project",
                entity_id=project.id,
                user=current_user,
                project_id=project.id,
                details=f"Updated project '{project.name}'",
                ip_address=get_client_ip(),
            )
            flash("Project updated.", "success")
            return redirect(url_for("management.project_detail", project_id=project.id))
    return render_template(
        "management/form.html",
        title="Edit project",
        form=form,
        back_url=url_for("management.project_detail", project_id=project.id),
    )


@management_bp.route("/projects/<int:project_id>/delete", methods=["POST"])
@management_required
def delete_project(project_id):
    project = get_project_or_404(project_id)
    check_project_permission(project)
    proj_name = project.name
    proj_id = project.id
    db.session.delete(project)
    db.session.commit()
    AuditLog.log(
        action="project_deleted",
        entity_type="Project",
        entity_id=proj_id,
        user=current_user,
        details=f"Deleted project '{proj_name}'",
        ip_address=get_client_ip(),
    )
    flash("Project and its sprints and tasks were deleted.", "success")
    return redirect(url_for("management.projects"))


@management_bp.route("/projects/<int:project_id>/sprints/new", methods=["GET", "POST"])
@management_required
def create_sprint(project_id):
    project = get_project_or_404(project_id)
    check_project_permission(project)
    form = SprintForm()
    if form.validate_on_submit():
        if form.end_date.data < form.start_date.data:
            form.end_date.errors.append("End date must be on or after the start date.")
        elif project.start_date and form.start_date.data < project.start_date:
            form.start_date.errors.append("Sprint must start within the project dates.")
        elif project.end_date and form.end_date.data > project.end_date:
            form.end_date.errors.append("Sprint must end within the project dates.")
        else:
            sprint = Sprint(
                project=project,
                name=form.name.data.strip(),
                sprint_goal=form.sprint_goal.data,
                start_date=form.start_date.data,
                end_date=form.end_date.data,
                status=form.status.data,
            )
            db.session.add(sprint)
            db.session.commit()
            flash("Sprint created.", "success")
            return redirect(
                url_for("management.project_detail", project_id=project.id)
            )
    return render_template(
        "management/form.html",
        title=f"Create sprint — {project.name}",
        form=form,
        back_url=url_for("management.project_detail", project_id=project.id),
    )


@management_bp.route("/sprints/<int:sprint_id>/edit", methods=["GET", "POST"])
@management_required
def edit_sprint(sprint_id):
    sprint = get_sprint_or_404(sprint_id)
    check_project_permission(sprint.project)
    form = SprintForm(obj=sprint)
    if form.validate_on_submit():
        if form.end_date.data < form.start_date.data:
            form.end_date.errors.append("End date must be on or after the start date.")
        elif sprint.project.start_date and form.start_date.data < sprint.project.start_date:
            form.start_date.errors.append("Sprint must start within the project dates.")
        elif sprint.project.end_date and form.end_date.data > sprint.project.end_date:
            form.end_date.errors.append("Sprint must end within the project dates.")
        else:
            sprint.name = form.name.data.strip()
            sprint.sprint_goal = form.sprint_goal.data
            sprint.start_date = form.start_date.data
            sprint.end_date = form.end_date.data
            sprint.status = form.status.data
            db.session.commit()
            flash("Sprint updated.", "success")
            return redirect(
                url_for("management.project_detail", project_id=sprint.project_id)
            )
    return render_template(
        "management/form.html",
        title=f"Edit sprint — {sprint.project.name}",
        form=form,
        back_url=url_for(
            "management.project_detail", project_id=sprint.project_id
        ),
    )


@management_bp.route("/sprints/<int:sprint_id>/delete", methods=["POST"])
@management_required
def delete_sprint(sprint_id):
    sprint = get_sprint_or_404(sprint_id)
    check_project_permission(sprint.project)
    project_id = sprint.project_id
    db.session.delete(sprint)
    db.session.commit()
    flash("Sprint and its tasks were deleted.", "success")
    return redirect(url_for("management.project_detail", project_id=project_id))


@management_bp.route("/team")
@management_required
def team_members():
    members = TeamMember.query.order_by(TeamMember.name).all()
    return render_template("management/team.html", members=members)


@management_bp.route("/team/new", methods=["GET", "POST"])
@management_required
def create_team_member():
    form = TeamMemberForm()
    if form.validate_on_submit():
        email = form.email.data.strip().lower()
        linked_user = User.query.filter_by(email=email).first()
        if linked_user and linked_user.team_member:
            form.email.errors.append("This account is already linked to a team member.")
        else:
            member = TeamMember(
                name=form.name.data.strip(),
                email=email,
                skills=form.skills.data or "",
                available_hours=form.available_hours.data,
                daily_capacity=form.daily_capacity.data,
                user=linked_user,
            )
            db.session.add(member)
            try:
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
                form.email.errors.append("A team member with this email already exists.")
            else:
                flash("Team member added.", "success")
                return redirect(url_for("management.team_members"))
    return render_template(
        "management/form.html",
        title="Add team member",
        form=form,
        back_url=url_for("management.team_members"),
    )


@management_bp.route("/team/<int:member_id>/edit", methods=["GET", "POST"])
@management_required
def edit_team_member(member_id):
    member = db.get_or_404(TeamMember, member_id)
    form = TeamMemberForm(obj=member)
    if form.validate_on_submit():
        email = form.email.data.strip().lower()
        linked_user = User.query.filter_by(email=email).first()
        if linked_user and linked_user.team_member and linked_user.team_member.id != member.id:
            form.email.errors.append("This account is already linked to another team member.")
        else:
            member.name = form.name.data.strip()
            member.email = email
            member.skills = form.skills.data or ""
            member.available_hours = form.available_hours.data
            member.daily_capacity = form.daily_capacity.data
            member.user = linked_user
            try:
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
                form.email.errors.append("A team member with this email already exists.")
            else:
                flash("Team member updated.", "success")
                return redirect(url_for("management.team_members"))
    return render_template(
        "management/form.html",
        title="Edit team member",
        form=form,
        back_url=url_for("management.team_members"),
    )


@management_bp.route("/team/<int:member_id>/delete", methods=["POST"])
@management_required
def delete_team_member(member_id):
    member = db.get_or_404(TeamMember, member_id)
    db.session.delete(member)
    db.session.commit()
    flash("Team member and their task assignments were removed.", "success")
    return redirect(url_for("management.team_members"))


@management_bp.route("/tasks")
@login_required
def tasks():
    all_tasks = (
        Task.query.join(Sprint)
        .join(Project)
        .options(
            joinedload(Task.sprint).joinedload(Sprint.project),
            joinedload(Task.assignments).joinedload(TaskAssignment.team_member),
        )
        .order_by(Project.name, Sprint.start_date, Task.id)
        .all()
    )
    task_list = [t for t in all_tasks if can_view_project(t.sprint.project)]
    return render_template(
        "management/kanban.html",
        tasks=task_list,
        statuses=TASK_STATUSES,
        can_manage_task=can_manage_project,
        can_change_status=can_change_task_status,
    )


@management_bp.route("/allocations")
@management_required
def allocations():
    sprints = [
        sprint
        for sprint in Sprint.query.join(Project).order_by(
            Project.name, Sprint.start_date
        )
        if can_manage_project(sprint.project)
    ]
    sprint_id = request.args.get("sprint_id", type=int)
    selected_sprint = None
    if sprint_id is not None:
        selected_sprint = db.session.get(Sprint, sprint_id)
        if selected_sprint is None:
            abort(404)
        check_project_permission(selected_sprint.project)
        session["allocation_sprint_id"] = sprint_id
    elif session.get("allocation_sprint_id") is not None:
        stored_id = session.get("allocation_sprint_id")
        candidate = db.session.get(Sprint, stored_id)
        if candidate and can_manage_project(candidate.project):
            selected_sprint = candidate
        elif sprints:
            selected_sprint = sprints[0]
    elif sprints:
        selected_sprint = sprints[0]

    members = TeamMember.query.order_by(TeamMember.name).all()
    workloads = allocation_workloads(selected_sprint, members) if selected_sprint else []
    allocation_tasks = []
    task_choices = []
    recommendations_by_task = {}
    override_forms = {}
    selected_task_id = request.args.get("task_id", type=int)
    if selected_sprint:
        allocation_tasks = (
            Task.query.filter_by(sprint_id=selected_sprint.id)
            .filter(Task.status != "done")
            .order_by(Task.id)
            .all()
        )
        task_choices = [task for task in allocation_tasks if not task.assignments]
        allocation_tasks = task_choices
        if selected_task_id is not None:
            if not any(task.id == selected_task_id for task in allocation_tasks):
                abort(404)
            allocation_tasks = [
                task for task in allocation_tasks if task.id == selected_task_id
            ]
        for task in allocation_tasks:
            rejected_member_ids = {
                rejection.team_member_id
                for rejection in task.allocation_rejections
            }
            recommendations_by_task[task.id] = ranked_recommendations(
                task, workloads, rejected_member_ids
            )
            form = AllocationOverrideForm()
            form.team_member_id.choices = [
                (member.id, member.name) for member in members
            ]
            override_forms[task.id] = form

    total_capacity = round(sum(item["capacity"] for item in workloads), 2)
    total_allocated = round(sum(item["allocated"] for item in workloads), 2)
    return render_template(
        "management/allocations.html",
        sprints=sprints,
        selected_sprint=selected_sprint,
        workloads=workloads,
        allocation_tasks=allocation_tasks,
        task_choices=task_choices,
        selected_task_id=selected_task_id,
        recommendations_by_task=recommendations_by_task,
        override_forms=override_forms,
        total_capacity=total_capacity,
        total_allocated=total_allocated,
        total_remaining=round(total_capacity - total_allocated, 2),
        overload_threshold=current_app.config["ALLOCATION_OVERLOAD_THRESHOLD"],
        underutilized_threshold=current_app.config[
            "ALLOCATION_UNDERUTILIZED_THRESHOLD"
        ],
    )


@management_bp.route(
    "/allocations/<int:task_id>/accept/<int:member_id>", methods=["POST"]
)
@management_required
def accept_allocation(task_id, member_id):
    task = get_task_or_404(task_id)
    check_project_permission(task.sprint.project)
    if task.status == "done" or task.assignments:
        flash("This task is no longer available for allocation.", "warning")
        return allocation_redirect(task)

    members = TeamMember.query.order_by(TeamMember.name).all()
    workloads = allocation_workloads(task.sprint, members)
    rejected_ids = {
        rejection.team_member_id for rejection in task.allocation_rejections
    }
    recommendation = next(
        (
            item
            for item in ranked_recommendations(task, workloads, rejected_ids)
            if item["member_id"] == member_id
        ),
        None,
    )
    if recommendation is None:
        flash(
            "That recommendation is no longer eligible. Review the current allocation.",
            "warning",
        )
        return allocation_redirect(task)

    db.session.add(
        TaskAssignment(
            task=task,
            team_member_id=member_id,
            assigned_hours=task.estimated_hours,
        )
    )
    rejection = AllocationRejection.query.filter_by(
        task_id=task.id, team_member_id=member_id
    ).first()
    if rejection:
        db.session.delete(rejection)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        flash("The assignment changed before it could be saved. Refresh and retry.", "warning")
    else:
        flash("Recommended assignment approved.", "success")
    return allocation_redirect(task)


@management_bp.route(
    "/allocations/<int:task_id>/reject/<int:member_id>", methods=["POST"]
)
@management_required
def reject_allocation(task_id, member_id):
    task = get_task_or_404(task_id)
    check_project_permission(task.sprint.project)
    if task.status == "done" or task.assignments:
        flash("This task is no longer available for recommendation review.", "warning")
        return allocation_redirect(task)

    members = TeamMember.query.order_by(TeamMember.name).all()
    workloads = allocation_workloads(task.sprint, members)
    rejected_ids = {
        rejection.team_member_id for rejection in task.allocation_rejections
    }
    recommendation = next(
        (
            item
            for item in ranked_recommendations(task, workloads, rejected_ids)
            if item["member_id"] == member_id
        ),
        None,
    )
    if recommendation is None:
        flash("Only a current eligible recommendation can be rejected.", "warning")
        return allocation_redirect(task)

    rejection = AllocationRejection.query.filter_by(
        task_id=task.id, team_member_id=member_id
    ).first()
    if rejection is None:
        db.session.add(
            AllocationRejection(task_id=task.id, team_member_id=member_id)
        )
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash("The rejection changed before it could be saved. Refresh and retry.", "warning")
            return allocation_redirect(task)
    flash("Recommendation rejected.", "info")
    return allocation_redirect(task)


@management_bp.route(
    "/allocations/<int:task_id>/override", methods=["POST"]
)
@management_required
def override_allocation(task_id):
    task = get_task_or_404(task_id)
    check_project_permission(task.sprint.project)
    if task.status == "done" or task.assignments:
        flash("Only unassigned, incomplete tasks can be manually allocated.", "warning")
        return allocation_redirect(task)

    form = AllocationOverrideForm()
    members = TeamMember.query.order_by(TeamMember.name).all()
    form.team_member_id.choices = [(member.id, member.name) for member in members]
    if not form.validate_on_submit():
        flash("Select a valid team member for the manual assignment.", "danger")
        return allocation_redirect(task)

    member = db.session.get(TeamMember, form.team_member_id.data)
    if member is None:
        abort(404)
    workload = member_workload(
        member,
        task.sprint,
        current_app.config["ALLOCATION_UNDERUTILIZED_THRESHOLD"],
        current_app.config["ALLOCATION_OVERLOAD_THRESHOLD"],
    )
    assessment = candidate_score(task, workload)
    if not assessment["eligible"] and not form.confirm_override.data:
        flash(
            "This member does not meet the recommendation criteria. Confirm the "
            "skill/capacity override to continue.",
            "danger",
        )
        return allocation_redirect(task)

    db.session.add(
        TaskAssignment(
            task=task,
            team_member=member,
            assigned_hours=task.estimated_hours,
        )
    )
    for rejection in list(task.allocation_rejections):
        db.session.delete(rejection)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        flash("The assignment changed before it could be saved. Refresh and retry.", "warning")
    else:
        flash("Manual assignment saved.", "success")
    return allocation_redirect(task)


@management_bp.route("/tasks/new", methods=["GET", "POST"])
@management_required
def create_task():
    projects = [
        project
        for project in Project.query.order_by(Project.name).all()
        if can_manage_project(project)
    ]
    members = TeamMember.query.order_by(TeamMember.name).all()
    form = TaskForm()
    populate_task_choices(form, projects, members)
    if form.validate_on_submit():
        sprint = db.session.get(Sprint, int(form.sprint_id.data))
        if sprint is None or not can_manage_project(sprint.project):
            abort(403)
        if form.due_date.data and not (
            sprint.start_date <= form.due_date.data <= sprint.end_date
        ):
            form.due_date.errors.append("Deadline must fall within the selected sprint.")
        elif not validate_task_assignments(form, sprint):
            pass
        else:
            task = Task()
            populate_task(task, form, sprint)
            db.session.add(task)
            db.session.flush()
            reconcile_assignments(
                task, form.team_member_ids.data, form.assigned_hours.data
            )
            db.session.commit()
            flash("Task created.", "success")
            return redirect(url_for("management.tasks"))
    return render_template(
        "management/form.html",
        title="Create task",
        form=form,
        back_url=url_for("management.tasks"),
    )


@management_bp.route("/tasks/<int:task_id>/edit", methods=["GET", "POST"])
@management_required
def edit_task(task_id):
    task = get_task_or_404(task_id)
    project = get_task_project(task)
    check_project_permission(project)
    if task.sprint_id is None:
        return redirect(url_for("management.edit_backlog_task", task_id=task.id))
    projects = [
        proj
        for proj in Project.query.order_by(Project.name).all()
        if can_manage_project(proj)
    ]
    members = TeamMember.query.order_by(TeamMember.name).all()
    form = TaskForm(obj=task)
    populate_task_choices(form, projects, members)
    if request.method == "GET":
        form.team_member_ids.data = [
            assignment.team_member_id for assignment in task.assignments
        ]
        if task.assignments:
            form.assigned_hours.data = task.assignments[0].assigned_hours
    if form.validate_on_submit():
        sprint = db.session.get(Sprint, int(form.sprint_id.data))
        if sprint is None or not can_manage_project(sprint.project):
            abort(403)
        if form.due_date.data and not (
            sprint.start_date <= form.due_date.data <= sprint.end_date
        ):
            form.due_date.errors.append("Deadline must fall within the selected sprint.")
        elif not validate_task_assignments(form, sprint, task.id):
            pass
        else:
            populate_task(task, form, sprint)
            reconcile_assignments(
                task, form.team_member_ids.data, form.assigned_hours.data
            )
            for rejection in list(task.allocation_rejections):
                db.session.delete(rejection)
            db.session.commit()
            flash("Task updated.", "success")
            return redirect(url_for("management.tasks"))
    return render_template(
        "management/form.html",
        title="Edit task",
        form=form,
        back_url=url_for("management.tasks"),
    )


@management_bp.route("/tasks/<int:task_id>/delete", methods=["POST"])
@management_required
def delete_task(task_id):
    task = get_task_or_404(task_id)
    project = get_task_project(task)
    check_project_permission(project)
    is_backlog = task.sprint_id is None
    project_id = project.id if project else None
    db.session.delete(task)
    db.session.commit()
    flash("Task deleted.", "success")
    if is_backlog and project_id:
        return redirect(url_for("management.backlog", project_id=project_id))
    return redirect(url_for("management.tasks"))


@management_bp.route("/tasks/<int:task_id>/status", methods=["POST"])
@login_required
def update_task_status(task_id):
    task = get_task_or_404(task_id)
    status = request.form.get("status", "")
    if not status and request.is_json:
        data = request.get_json(silent=True) or {}
        status = data.get("status", "")
    if status not in {value for value, _label in TASK_STATUSES}:
        if request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.is_json:
            return jsonify({"error": "Choose a valid task status."}), 400
        flash("Choose a valid task status.", "danger")
        return redirect(url_for("management.tasks"))

    if not can_change_task_status(task):
        abort(403)

    old_status = task.status
    task.status = status
    db.session.commit()

    proj = task.parent_project
    AuditLog.log(
        action="task_completed" if status == "done" else "task_status_updated",
        entity_type="Task",
        entity_id=task.id,
        user=current_user,
        project_id=proj.id if proj else None,
        details=f"Status changed from {old_status} to {status}",
        ip_address=get_client_ip(),
    )

    if request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.is_json:
        return jsonify({"status": "success", "task_id": task.id, "new_status": status})
    flash("Task status updated.", "success")
    return redirect(url_for("management.tasks"))


# ─────────────────────────────────────────────────────────────
# Product Backlog & Sprint Planning (Phase A - Module 1)
# ─────────────────────────────────────────────────────────────

@management_bp.route("/backlog")
@management_bp.route("/projects/<int:project_id>/backlog")
@login_required
def backlog(project_id=None):
    all_projects = Project.query.order_by(Project.name).all()
    user_projects = [p for p in all_projects if can_view_project(p)]

    if not user_projects:
        return render_template(
            "management/backlog.html",
            projects=[],
            selected_project=None,
            tasks=[],
            sprints=[],
            can_manage=False,
            search_query="",
            selected_priority="",
            total_backlog_hours=0,
        )

    selected_project = None
    if project_id:
        selected_project = db.session.get(Project, project_id)
        if not selected_project or not can_view_project(selected_project):
            abort(404)
    else:
        manageable = [p for p in user_projects if can_manage_project(p)]
        selected_project = manageable[0] if manageable else user_projects[0]

    can_manage = can_manage_project(selected_project)

    search_query = request.args.get("q", "").strip()
    selected_priority = request.args.get("priority", "").strip()

    tasks_query = Task.query.filter_by(project_id=selected_project.id, sprint_id=None)
    if search_query:
        search_pattern = f"%{search_query}%"
        tasks_query = tasks_query.filter(
            db.or_(
                Task.title.ilike(search_pattern),
                Task.description.ilike(search_pattern),
                Task.required_skills.ilike(search_pattern),
            )
        )
    if selected_priority and selected_priority in {"low", "medium", "high", "critical"}:
        tasks_query = tasks_query.filter_by(priority=selected_priority)

    priority_order = db.case(
        (Task.priority == "critical", 1),
        (Task.priority == "high", 2),
        (Task.priority == "medium", 3),
        (Task.priority == "low", 4),
        else_=5,
    )
    backlog_tasks = tasks_query.order_by(priority_order, Task.id.desc()).all()

    sprints = (
        Sprint.query.filter_by(project_id=selected_project.id)
        .filter(Sprint.status != "completed")
        .order_by(Sprint.start_date)
        .all()
    )

    total_backlog_hours = round(sum(t.estimated_hours for t in backlog_tasks), 2)

    return render_template(
        "management/backlog.html",
        projects=user_projects,
        selected_project=selected_project,
        tasks=backlog_tasks,
        sprints=sprints,
        can_manage=can_manage,
        search_query=search_query,
        selected_priority=selected_priority,
        total_backlog_hours=total_backlog_hours,
    )


@management_bp.route("/backlog/new", methods=["GET", "POST"])
@management_bp.route("/projects/<int:project_id>/backlog/new", methods=["GET", "POST"])
@management_required
def create_backlog_task(project_id=None):
    all_projects = Project.query.order_by(Project.name).all()
    manageable_projects = [p for p in all_projects if can_manage_project(p)]

    if not manageable_projects:
        flash("You need at least one manageable project to create a backlog task.", "warning")
        return redirect(url_for("management.projects"))

    form = BacklogTaskForm()
    form.project_id.choices = [(p.id, p.name) for p in manageable_projects]

    if project_id and request.method == "GET":
        project = db.session.get(Project, project_id)
        if project and can_manage_project(project):
            form.project_id.data = project.id

    if form.validate_on_submit():
        project = db.session.get(Project, form.project_id.data)
        if not project or not can_manage_project(project):
            abort(403)

        task = Task(
            project=project,
            sprint=None,
            title=form.title.data.strip(),
            description=form.description.data.strip() if form.description.data else None,
            required_skills=form.required_skills.data.strip() if form.required_skills.data else "",
            priority=form.priority.data,
            estimated_hours=form.estimated_hours.data or 0,
            due_date=form.due_date.data,
            status="todo",
        )
        db.session.add(task)
        db.session.commit()
        flash(f"Backlog task '{task.title}' created.", "success")
        return redirect(url_for("management.backlog", project_id=project.id))

    return render_template(
        "management/form.html",
        title="New backlog task",
        form=form,
        back_url=url_for("management.backlog", project_id=project_id) if project_id else url_for("management.backlog"),
    )


@management_bp.route("/backlog/<int:task_id>/edit", methods=["GET", "POST"])
@management_required
def edit_backlog_task(task_id):
    task = get_task_or_404(task_id)
    project = get_task_project(task)
    check_project_permission(project)

    manageable_projects = [
        p for p in Project.query.order_by(Project.name).all()
        if can_manage_project(p)
    ]
    form = BacklogTaskForm(obj=task)
    form.project_id.choices = [(p.id, p.name) for p in manageable_projects]
    if request.method == "GET":
        form.project_id.data = project.id

    if form.validate_on_submit():
        new_project = db.session.get(Project, form.project_id.data)
        if not new_project or not can_manage_project(new_project):
            abort(403)
        task.project = new_project
        task.title = form.title.data.strip()
        task.description = form.description.data.strip() if form.description.data else None
        task.required_skills = form.required_skills.data.strip() if form.required_skills.data else ""
        task.priority = form.priority.data
        task.estimated_hours = form.estimated_hours.data or 0
        task.due_date = form.due_date.data
        db.session.commit()
        flash("Backlog task updated.", "success")
        return redirect(url_for("management.backlog", project_id=new_project.id))

    return render_template(
        "management/form.html",
        title="Edit backlog task",
        form=form,
        back_url=url_for("management.backlog", project_id=project.id),
    )


@management_bp.route("/sprint-planning")
@management_bp.route("/projects/<int:project_id>/sprint-planning")
@login_required
def sprint_planning(project_id=None):
    all_projects = Project.query.order_by(Project.name).all()
    user_projects = [p for p in all_projects if can_view_project(p)]

    if not user_projects:
        return render_template(
            "management/sprint_planning.html",
            projects=[],
            selected_project=None,
            sprints=[],
            selected_sprint=None,
            backlog_tasks=[],
            sprint_tasks=[],
            can_manage=False,
            sprint_hours=0,
            backlog_hours=0,
        )

    selected_project = None
    if project_id:
        selected_project = db.session.get(Project, project_id)
        if not selected_project or not can_view_project(selected_project):
            abort(404)
    else:
        manageable = [p for p in user_projects if can_manage_project(p)]
        selected_project = manageable[0] if manageable else user_projects[0]

    can_manage = can_manage_project(selected_project)

    sprints = (
        Sprint.query.filter_by(project_id=selected_project.id)
        .order_by(Sprint.start_date)
        .all()
    )

    sprint_id = request.args.get("sprint_id", type=int)
    selected_sprint = None
    if sprint_id:
        selected_sprint = db.session.get(Sprint, sprint_id)
        if selected_sprint and selected_sprint.project_id != selected_project.id:
            selected_sprint = None
    if not selected_sprint and sprints:
        active_or_planned = [s for s in sprints if s.status in ("active", "planned")]
        selected_sprint = active_or_planned[0] if active_or_planned else sprints[0]

    backlog_tasks = (
        Task.query.filter_by(project_id=selected_project.id, sprint_id=None)
        .order_by(Task.id.desc())
        .all()
    )

    sprint_tasks = []
    if selected_sprint:
        sprint_tasks = (
            Task.query.filter_by(sprint_id=selected_sprint.id)
            .order_by(Task.id)
            .all()
        )

    sprint_hours = round(sum(t.estimated_hours for t in sprint_tasks), 2)
    backlog_hours = round(sum(t.estimated_hours for t in backlog_tasks), 2)

    return render_template(
        "management/sprint_planning.html",
        projects=user_projects,
        selected_project=selected_project,
        sprints=sprints,
        selected_sprint=selected_sprint,
        backlog_tasks=backlog_tasks,
        sprint_tasks=sprint_tasks,
        sprint_hours=sprint_hours,
        backlog_hours=backlog_hours,
        can_manage=can_manage,
    )


@management_bp.route("/tasks/<int:task_id>/assign-sprint", methods=["POST"])
@management_required
def assign_task_to_sprint(task_id):
    task = get_task_or_404(task_id)
    project = get_task_project(task)
    check_project_permission(project)

    sprint_id = request.form.get("sprint_id", type=int)
    if not sprint_id and request.is_json:
        data = request.get_json(silent=True) or {}
        sprint_id = data.get("sprint_id")

    if not sprint_id:
        abort(400, description="sprint_id is required.")

    sprint = get_sprint_or_404(sprint_id)

    if sprint.project_id != project.id:
        abort(400, description="Cannot assign task to a sprint in a different project.")

    check_project_permission(sprint.project)

    task.sprint_id = sprint.id
    task.project_id = sprint.project_id
    db.session.commit()

    if request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.is_json:
        return jsonify({"success": True, "task_id": task.id, "sprint_id": sprint.id})

    flash(f"Moved task '{task.title}' to {sprint.name}.", "success")
    return redirect(
        request.referrer
        or url_for("management.sprint_planning", project_id=project.id, sprint_id=sprint.id)
    )


@management_bp.route("/tasks/<int:task_id>/remove-sprint", methods=["POST"])
@management_required
def remove_task_from_sprint(task_id):
    task = get_task_or_404(task_id)
    project = get_task_project(task)
    check_project_permission(project)

    old_sprint_id = task.sprint_id
    task.sprint_id = None
    task.project_id = project.id

    for assignment in list(task.assignments):
        db.session.delete(assignment)
    for rejection in list(task.allocation_rejections):
        db.session.delete(rejection)

    db.session.commit()

    if request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.is_json:
        return jsonify({"success": True, "task_id": task.id, "sprint_id": None})

    flash(f"Moved task '{task.title}' back to Product Backlog.", "success")
    return redirect(
        request.referrer
        or url_for("management.sprint_planning", project_id=project.id, sprint_id=old_sprint_id)
    )


# ─────────────────────────────────────────────────────────────
# What-if Simulation Engine & Approval Workflow (Phase B - Module 2)
# ─────────────────────────────────────────────────────────────

@management_bp.route("/simulation")
@management_bp.route("/projects/<int:project_id>/simulation")
@management_required
def simulation(project_id=None):
    all_projects = Project.query.order_by(Project.name).all()
    user_projects = [p for p in all_projects if can_manage_project(p)]

    if not user_projects:
        return render_template(
            "management/simulation.html",
            projects=[],
            selected_project=None,
            sprints=[],
            selected_sprint=None,
            members=[],
            tasks=[],
            scenario_id=None,
            result=None,
            error=None,
        )

    selected_project = None
    proj_id = project_id or request.args.get("project_id", type=int)
    if proj_id:
        selected_project = db.session.get(Project, proj_id)
        if not selected_project or not can_manage_project(selected_project):
            abort(404)
    else:
        selected_project = user_projects[0]

    sprints = (
        Sprint.query.filter_by(project_id=selected_project.id)
        .order_by(Sprint.start_date)
        .all()
    )

    sprint_id = request.args.get("sprint_id", type=int)
    selected_sprint = None
    if sprint_id:
        selected_sprint = db.session.get(Sprint, sprint_id)
        if selected_sprint and selected_sprint.project_id != selected_project.id:
            selected_sprint = None
    if not selected_sprint and sprints:
        active_or_planned = [s for s in sprints if s.status in ("active", "planned")]
        selected_sprint = active_or_planned[0] if active_or_planned else sprints[0]

    members = TeamMember.query.order_by(TeamMember.name).all()
    sprint_tasks = (
        Task.query.filter_by(sprint_id=selected_sprint.id).order_by(Task.id).all()
        if selected_sprint
        else []
    )

    scenario_id = request.args.get("scenario_id", type=int)
    result = None
    error = None

    if selected_sprint and scenario_id:
        try:
            if scenario_id == 1:
                member_id = request.args.get("member_id", type=int)
                reduction_percent = request.args.get("reduction_percent", default=100.0, type=float)
                if not member_id:
                    error = "Please select a team member for the absence/reduced capacity simulation."
                else:
                    result = run_scenario_1_absence(
                        selected_sprint, sprint_tasks, members, member_id, reduction_percent
                    )

            elif scenario_id == 2:
                inflation_percent = request.args.get("inflation_percent", default=25.0, type=float)
                task_scope = request.args.get("task_scope", default="all", type=str)
                selected_task_id = request.args.get("task_id", type=int)
                result = run_scenario_2_scope_creep(
                    selected_sprint, sprint_tasks, members, inflation_percent, task_scope, selected_task_id
                )

            elif scenario_id == 3:
                task_id = request.args.get("task_id", type=int)
                new_member_id = request.args.get("new_member_id", type=int)
                if not task_id or not new_member_id:
                    error = "Please select both a task and an alternative candidate for reassignment."
                else:
                    result = run_scenario_3_reassignment(
                        selected_sprint, sprint_tasks, members, task_id, new_member_id
                    )

            elif scenario_id == 4:
                task_id = request.args.get("task_id", type=int)
                days_compressed = request.args.get("days_compressed", default=2, type=int)
                if not task_id:
                    error = "Please select a task for deadline compression."
                else:
                    result = run_scenario_4_deadline_compression(
                        selected_sprint, sprint_tasks, members, task_id, days_compressed
                    )

            elif scenario_id == 5:
                member_id = request.args.get("member_id", type=int)
                new_skill = request.args.get("new_skill", default="", type=str).strip()
                if not member_id or not new_skill:
                    error = "Please select a team member and enter a skill to add."
                else:
                    result = run_scenario_5_skill_bottleneck(
                        selected_sprint, sprint_tasks, members, member_id, new_skill
                    )

            elif scenario_id == 6:
                boost_percent = request.args.get("boost_percent", default=15.0, type=float)
                target_member_id = request.args.get("target_member_id", type=int)
                result = run_scenario_6_overtime_boost(
                    selected_sprint, sprint_tasks, members, boost_percent, target_member_id
                )
            else:
                error = "Invalid simulation scenario."

        except Exception as e:
            error = str(e)

    return render_template(
        "management/simulation.html",
        projects=user_projects,
        selected_project=selected_project,
        sprints=sprints,
        selected_sprint=selected_sprint,
        members=members,
        tasks=sprint_tasks,
        scenario_id=scenario_id,
        result=result,
        error=error,
    )


@management_bp.route("/simulation/apply", methods=["POST"])
@management_required
def apply_simulation():
    """
    Decision and Approval Workflow:
    Applies the simulated changes to live database records only upon explicit PM approval.
    """
    sprint_id = request.form.get("sprint_id", type=int)
    scenario_id = request.form.get("scenario_id", type=int)
    action_type = request.form.get("action_type", type=str)

    if not sprint_id or not scenario_id:
        abort(400, description="Sprint ID and Scenario ID are required.")

    sprint = get_sprint_or_404(sprint_id)
    check_project_permission(sprint.project)

    audit_details = f"Approved and applied What-if Simulation Scenario {scenario_id} for sprint '{sprint.name}': "

    if action_type == "update_member_capacity":
        member_id = request.form.get("member_id", type=int)
        new_hours = request.form.get("new_available_hours", type=float)
        member = db.session.get(TeamMember, member_id)
        if not member:
            abort(404, description="Team member not found.")
        old_hours = member.available_hours
        member.available_hours = new_hours
        audit_details += f"Updated {member.name} available hours from {old_hours}h to {new_hours}h."

    elif action_type == "update_task_effort":
        task_updates_json = request.form.get("task_updates_json", type=str)
        if not task_updates_json:
            abort(400, description="Missing task updates data.")
        task_updates = json.loads(task_updates_json)
        updated_titles = []
        for item in task_updates:
            for task_id_str, new_hours in item.items():
                task = db.session.get(Task, int(task_id_str))
                if task and task.sprint_id == sprint.id:
                    task.estimated_hours = float(new_hours)
                    for a in task.assignments:
                        a.assigned_hours = float(new_hours)
                    updated_titles.append(f"{task.title} ({new_hours}h)")
        audit_details += f"Updated effort for {len(updated_titles)} task(s): {', '.join(updated_titles)}."

    elif action_type == "reassign_task":
        task_id = request.form.get("task_id", type=int)
        new_member_id = request.form.get("new_member_id", type=int)
        assigned_hours = request.form.get("assigned_hours", type=float)
        task = db.session.get(Task, task_id)
        new_member = db.session.get(TeamMember, new_member_id)
        if not task or not new_member or task.sprint_id != sprint.id:
            abort(404, description="Task or member not found in this sprint.")
        for a in list(task.assignments):
            db.session.delete(a)
        new_assignment = TaskAssignment(
            task=task,
            team_member=new_member,
            assigned_hours=assigned_hours or task.estimated_hours,
        )
        db.session.add(new_assignment)
        audit_details += f"Reassigned task '{task.title}' to {new_member.name}."

    elif action_type == "update_due_date":
        task_id = request.form.get("task_id", type=int)
        new_due_date_str = request.form.get("new_due_date", type=str)
        task = db.session.get(Task, task_id)
        if not task or task.sprint_id != sprint.id:
            abort(404, description="Task not found in this sprint.")
        old_due = task.due_date
        task.due_date = date.fromisoformat(new_due_date_str)
        audit_details += f"Compressed deadline for '{task.title}' from {old_due} to {task.due_date}."

    elif action_type == "add_member_skill":
        member_id = request.form.get("member_id", type=int)
        new_skills = request.form.get("new_skills", type=str)
        member = db.session.get(TeamMember, member_id)
        if not member:
            abort(404, description="Team member not found.")
        member.skills = new_skills
        audit_details += f"Updated {member.name} skills to '{new_skills}'."

    elif action_type == "boost_member_capacity":
        boost_updates_json = request.form.get("boost_updates_json", type=str)
        if not boost_updates_json:
            abort(400, description="Missing boost updates data.")
        boost_updates = json.loads(boost_updates_json)
        boosted_names = []
        for item in boost_updates:
            for member_id_str, new_hours in item.items():
                member = db.session.get(TeamMember, int(member_id_str))
                if member:
                    member.available_hours = float(new_hours)
                    boosted_names.append(f"{member.name} ({new_hours}h)")
        audit_details += f"Boosted capacity for {len(boosted_names)} member(s): {', '.join(boosted_names)}."

    else:
        abort(400, description=f"Unsupported simulation action: {action_type}")

    db.session.commit()
    AuditLog.log(
        action="simulation_applied",
        entity_type="Sprint",
        entity_id=sprint.id,
        user=current_user,
        project_id=sprint.project_id,
        details=audit_details,
        ip_address=get_client_ip(),
    )

    flash("Simulation approved and changes applied successfully to live records.", "success")
    return redirect(url_for("management.simulation", project_id=sprint.project_id, sprint_id=sprint.id, scenario_id=scenario_id))



def _risk_filter_id(name):
    value = request.args.get(name)
    if value in (None, ""):
        return None
    try:
        filter_id = int(value)
    except ValueError:
        abort(400, description=f"Invalid {name} filter.")
    if filter_id <= 0:
        abort(400, description=f"Invalid {name} filter.")
    return filter_id


@management_bp.route("/risks")
@management_required
def risk_dashboard():
    project_id = _risk_filter_id("project_id")
    sprint_id = _risk_filter_id("sprint_id")
    severity_filter = request.args.get("severity", "").upper()
    category_filter = request.args.get("category", "")
    if severity_filter and severity_filter not in RISK_SEVERITIES:
        abort(400, description="Invalid risk severity filter.")
    if category_filter and category_filter not in RISK_CATEGORIES:
        abort(400, description="Invalid risk category filter.")

    project_query = Project.query.order_by(Project.name)
    if current_user.role != "administrator":
        project_query = project_query.filter_by(owner_id=current_user.id)
    projects = project_query.all()
    project_ids = {project.id for project in projects}

    selected_project = None
    if project_id is not None:
        selected_project = next(
            (project for project in projects if project.id == project_id), None
        )
        if selected_project is None:
            abort(404)

    selected_sprint = None
    if sprint_id is not None:
        selected_sprint = db.session.get(Sprint, sprint_id)
        if selected_sprint is None or selected_sprint.project_id not in project_ids:
            abort(404)
        if selected_project and selected_sprint.project_id != selected_project.id:
            abort(400, description="The selected sprint does not belong to the selected project.")
        if selected_project is None:
            selected_project = next(
                project
                for project in projects
                if project.id == selected_sprint.project_id
            )

    sprint_query = Sprint.query.order_by(Sprint.start_date, Sprint.name)
    if not project_ids:
        sprints = []
    else:
        sprint_query = sprint_query.filter(Sprint.project_id.in_(project_ids))
        if selected_project:
            sprint_query = sprint_query.filter_by(project_id=selected_project.id)
        if selected_sprint:
            sprint_query = sprint_query.filter_by(id=selected_sprint.id)
        sprints = sprint_query.all()

    tasks = (
        Task.query.filter(Task.sprint_id.in_([sprint.id for sprint in sprints]))
        .order_by(Task.id)
        .all()
        if sprints
        else []
    )
    members = TeamMember.query.order_by(TeamMember.name).all()
    alerts = build_risk_alerts(
        sprints,
        tasks,
        members,
        settings=current_app.config,
    )
    if severity_filter:
        alerts = [alert for alert in alerts if alert["severity"] == severity_filter]
    if category_filter:
        alerts = [alert for alert in alerts if alert["category"] == category_filter]

    severity_counts = {
        severity: sum(alert["severity"] == severity for alert in alerts)
        for severity in RISK_SEVERITIES
    }
    category_counts = {
        category: sum(alert["category"] == category for alert in alerts)
        for category in RISK_CATEGORIES
    }
    filter_sprints = (
        Sprint.query.filter_by(project_id=selected_project.id)
        .order_by(Sprint.start_date, Sprint.name)
        .all()
        if selected_project
        else sprints
    )
    return render_template(
        "management/risks.html",
        projects=projects,
        sprints=filter_sprints,
        alerts=alerts,
        total_risks=len(alerts),
        severity_counts=severity_counts,
        category_counts=category_counts,
        category_labels=RISK_CATEGORIES,
        severity_options=RISK_SEVERITIES,
        selected_project_id=selected_project.id if selected_project else None,
        selected_sprint_id=selected_sprint.id if selected_sprint else None,
        selected_severity=severity_filter,
        selected_category=category_filter,
    )


# ── Analytics & Reporting (Phase C - Module 3) ────────────────
def _prepare_analytics_dataset(user, project_id=None, sprint_id=None):
    if user.role == "administrator":
        projects = Project.query.order_by(Project.name).all()
    else:
        projects = Project.query.filter_by(owner_id=user.id).order_by(Project.name).all()

    project_ids = {p.id for p in projects}

    selected_project = None
    if project_id:
        if project_id not in project_ids:
            abort(403)
        selected_project = db.session.get(Project, project_id)
        if not selected_project:
            abort(404)

    sprint_q = Sprint.query.filter(Sprint.project_id.in_(project_ids)).order_by(Sprint.start_date)
    if selected_project:
        sprint_q = sprint_q.filter_by(project_id=selected_project.id)
    selected_sprint = None
    if sprint_id:
        selected_sprint = db.session.get(Sprint, sprint_id)
        if not selected_sprint:
            abort(404)
        if selected_sprint.project_id not in project_ids:
            abort(403)
        sprint_q = sprint_q.filter_by(id=sprint_id)
    sprints = sprint_q.all()

    filter_sprints_q = Sprint.query.filter(Sprint.project_id.in_(project_ids)).order_by(Sprint.start_date)
    filter_sprints = filter_sprints_q.all()

    sprint_ids_set = {s.id for s in sprints}
    tasks = Task.query.filter(Task.sprint_id.in_(sprint_ids_set)).all() if sprint_ids_set else []
    members = TeamMember.query.order_by(TeamMember.name).all()

    # Build sprint rows and chart data
    sprint_rows = []
    sprint_labels = []
    sprint_completion = []
    sprint_remaining = []
    total_hours_allocated = 0.0
    total_tasks_done = 0

    for s in sprints:
        s_tasks = [t for t in tasks if t.sprint_id == s.id]
        s_total = len(s_tasks)
        s_done = sum(1 for t in s_tasks if t.status == "done")
        s_pct = round(s_done / s_total * 100, 1) if s_total > 0 else 0.0
        s_effort = sum(
            a.assigned_hours
            for t in s_tasks
            if t.status != "done"
            for a in t.assignments
        )
        sprint_rows.append({
            "name": s.name,
            "project_name": s.project.name if s.project else "N/A",
            "start_date": str(s.start_date),
            "end_date": str(s.end_date),
            "total_tasks": s_total,
            "done_tasks": s_done,
            "remaining_tasks": s_total - s_done,
            "completion": s_pct,
            "remaining_effort": s_effort,
        })
        label = f"{s.project.name[:8]}/{s.name[:10]}" if s.project else s.name[:10]
        sprint_labels.append(label)
        sprint_completion.append(s_pct)
        sprint_remaining.append(round(100.0 - s_pct, 1))
        total_tasks_done += s_done
        total_hours_allocated += sum(a.assigned_hours for t in s_tasks for a in t.assignments)

    avg_completion = sum(sprint_completion) / len(sprint_completion) if sprint_completion else 0.0

    # Calculate Phase C metrics
    deadline_adherence = calculate_deadline_adherence(tasks)
    workload_balance = calculate_workload_balance(members, sprints, selected_project)
    planning_efficiency = calculate_planning_efficiency(tasks)
    task_health = calculate_task_health(tasks)
    velocity_trends = calculate_velocity_and_trends(sprints, tasks)

    # Priority breakdown
    priority_map = {"critical": 0, "high": 0, "medium": 0, "low": 0}
    for t in tasks:
        pr = (t.priority or "medium").lower()
        if pr in priority_map:
            priority_map[pr] += 1
    priority_labels = [k.title() for k, v in priority_map.items() if v > 0]
    priority_values = [v for v in priority_map.values() if v > 0]

    # Status breakdown
    status_map = {"todo": 0, "in_progress": 0, "done": 0}
    for t in tasks:
        st = (t.status or "todo").lower()
        if st in status_map:
            status_map[st] += 1
    status_labels = ["To Do", "In Progress", "Done"]
    status_values = [status_map["todo"], status_map["in_progress"], status_map["done"]]

    # Member utilization
    member_labels = []
    member_utilization = []
    total_util = 0.0
    util_count = 0
    for m in members:
        allocated = sum(
            a.assigned_hours
            for a in m.assignments
            if a.task and a.task.sprint_id in sprint_ids_set
        )
        if m.available_hours > 0 and sprint_ids_set:
            util = round(allocated / m.available_hours * 100, 1)
        else:
            util = 0.0
        member_labels.append(m.name)
        member_utilization.append(util)
        if util > 0:
            total_util += util
            util_count += 1

    avg_utilization = round(total_util / util_count, 1) if util_count else 0.0

    analytics_data = {
        "completion_rate": round(avg_completion, 1),
        "total_hours_allocated": round(total_hours_allocated, 1),
        "avg_utilization": avg_utilization,
        "total_tasks_done": total_tasks_done,
        "sprint_labels": sprint_labels,
        "sprint_completion": sprint_completion,
        "sprint_remaining": sprint_remaining,
        "priority_labels": priority_labels,
        "priority_values": priority_values,
        "status_labels": status_labels,
        "status_values": status_values,
        "member_labels": member_labels,
        "member_utilization": member_utilization,
        "sprint_rows": sprint_rows,
        # Phase C metrics
        "deadline_adherence_rate": deadline_adherence["rate"],
        "adherent_tasks": deadline_adherence["adherent_count"],
        "late_tasks": deadline_adherence["late_count"],
        "unrecorded_deadline_tasks": deadline_adherence["unrecorded_count"],
        "eligible_deadline_tasks": deadline_adherence["total_eligible"],
        "workload_balance_rate": workload_balance["rate"],
        "balanced_members": workload_balance["balanced_count"],
        "overloaded_members": workload_balance["overloaded_count"],
        "underutilized_members": workload_balance["underutilized_count"],
        "total_active_members": workload_balance["total_active"],
        "planning_efficiency_rate": planning_efficiency["rate"],
        "total_estimated": planning_efficiency["total_estimated"],
        "total_actual": planning_efficiency["total_actual"],
        "variance_hours": planning_efficiency["variance_hours"],
        "total_tasks": task_health["total"],
        "completed_tasks": task_health["completed"],
        "pending_tasks": task_health["pending"],
        "overdue_tasks": task_health["overdue"],
        "avg_velocity_tasks": velocity_trends["avg_velocity_tasks"],
        "avg_velocity_hours": velocity_trends["avg_velocity_hours"],
        "sprint_trends": velocity_trends["sprint_trends"],
    }

    return {
        "projects": projects,
        "filter_sprints": filter_sprints,
        "selected_project": selected_project,
        "selected_sprint": selected_sprint,
        "sprints": sprints,
        "tasks": tasks,
        "members": members,
        "analytics_data": analytics_data,
        "member_records": workload_balance["member_records"],
    }


@management_bp.route("/analytics")
@management_required
def analytics():
    """Analytics page with sprint burndown, utilization, and Capstone Module 3 KPIs."""
    project_id = request.args.get("project_id", type=int)
    sprint_id = request.args.get("sprint_id", type=int)

    dataset = _prepare_analytics_dataset(current_user, project_id=project_id, sprint_id=sprint_id)

    return render_template(
        "management/analytics.html",
        projects=dataset["projects"],
        filter_sprints=dataset["filter_sprints"],
        selected_project_id=dataset["selected_project"].id if dataset["selected_project"] else None,
        selected_sprint_id=sprint_id,
        analytics=dataset["analytics_data"],
    )


@management_bp.route("/analytics/export/csv")
@management_required
def export_analytics_csv():
    """Generates and downloads a CSV performance analytics report."""
    project_id = request.args.get("project_id", type=int)
    sprint_id = request.args.get("sprint_id", type=int)

    dataset = _prepare_analytics_dataset(current_user, project_id=project_id, sprint_id=sprint_id)

    csv_content = generate_csv_report(
        project=dataset["selected_project"],
        sprint=dataset["selected_sprint"],
        metrics_summary=dataset["analytics_data"],
        sprint_rows=dataset["analytics_data"]["sprint_rows"],
        tasks=dataset["tasks"],
        member_records=dataset["member_records"],
    )

    proj_tag = dataset["selected_project"].name.lower().replace(" ", "_") if dataset["selected_project"] else "all_projects"
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"sprintiq_analytics_{proj_tag}_{timestamp}.csv"

    AuditLog.log(
        action="analytics_exported_csv",
        entity_type="Report",
        user=current_user,
        project_id=dataset["selected_project"].id if dataset["selected_project"] else None,
        details=f"Exported CSV report (Project: {dataset['selected_project'].name if dataset['selected_project'] else 'All'}, Sprint: {dataset['selected_sprint'].name if dataset['selected_sprint'] else 'All'})",
        ip_address=get_client_ip(),
    )

    return Response(
        csv_content,
        mimetype="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@management_bp.route("/analytics/export/pdf")
@management_required
def export_analytics_pdf():
    """Generates and downloads a formatted PDF performance analytics report."""
    project_id = request.args.get("project_id", type=int)
    sprint_id = request.args.get("sprint_id", type=int)

    dataset = _prepare_analytics_dataset(current_user, project_id=project_id, sprint_id=sprint_id)

    pdf_content = generate_pdf_report(
        project=dataset["selected_project"],
        sprint=dataset["selected_sprint"],
        metrics_summary=dataset["analytics_data"],
        sprint_rows=dataset["analytics_data"]["sprint_rows"],
        tasks=dataset["tasks"],
        member_records=dataset["member_records"],
    )

    proj_tag = dataset["selected_project"].name.lower().replace(" ", "_") if dataset["selected_project"] else "all_projects"
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"sprintiq_analytics_{proj_tag}_{timestamp}.pdf"

    AuditLog.log(
        action="analytics_exported_pdf",
        entity_type="Report",
        user=current_user,
        project_id=dataset["selected_project"].id if dataset["selected_project"] else None,
        details=f"Exported PDF report (Project: {dataset['selected_project'].name if dataset['selected_project'] else 'All'}, Sprint: {dataset['selected_sprint'].name if dataset['selected_sprint'] else 'All'})",
        ip_address=get_client_ip(),
    )

    return Response(
        pdf_content,
        mimetype="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )

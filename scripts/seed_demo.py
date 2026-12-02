"""
SprintIQ — Idempotent Portfolio Seeder

Populates five realistic Agile projects with dedicated sprints, backlog items,
multi-member assignments, historical completion records, and varied workloads
using the existing Flask application context and SQLAlchemy models.

Projects:
1. SprintIQ Agile Platform
2. E-Commerce Management System
3. Campus Management Portal
4. Healthcare Appointment Platform
5. Inventory and Supply Chain System

Safety guarantees:
- Never deletes, truncates, overwrites, or resets unrelated user data.
- Preserves all existing user accounts, passwords, and unrelated projects.
- Idempotent: repeated runs reuse existing records without duplicates.
- Supports --dry-run to preview all operations before committing.

Usage:
    python scripts/seed_demo.py --dry-run
    python scripts/seed_demo.py --yes
"""

import argparse
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app import create_app, db
from app.management.allocation import (
    candidate_score,
    member_workload,
    ranked_recommendations,
    skill_match_score,
)
from app.models import (
    AuditLog,
    Project,
    ProjectMember,
    Sprint,
    Task,
    TaskAssignment,
    TeamMember,
    User,
)

TEAM_SPECS = [
    {
        "key": "alex",
        "name": "Alex Chen",
        "email": "alex.chen@sprintiq-eng.com",
        "legacy_emails": ["alex.chen@demo.sprintiq.local"],
        "skills": "Python, Flask, REST API, SQL",
        "available_hours": 40.0,
        "daily_capacity": 8.0,
    },
    {
        "key": "priya",
        "name": "Priya Sharma",
        "email": "priya.sharma@sprintiq-eng.com",
        "legacy_emails": ["priya.sharma@demo.sprintiq.local"],
        "skills": "React, JavaScript, UI Development",
        "available_hours": 36.0,
        "daily_capacity": 7.5,
    },
    {
        "key": "rahul",
        "name": "Rahul Verma",
        "email": "rahul.verma@sprintiq-eng.com",
        "legacy_emails": ["rahul.verma@demo.sprintiq.local"],
        "skills": "Testing, Automation, Selenium",
        "available_hours": 32.0,
        "daily_capacity": 6.5,
    },
    {
        "key": "kavya",
        "name": "Kavya Sree",
        "email": "kavya.sree@sprintiq-eng.com",
        "legacy_emails": ["kavya.sree@demo.sprintiq.local"],
        "skills": "Python, Database Design, API Development",
        "available_hours": 30.0,
        "daily_capacity": 6.0,
    },
    {
        "key": "daniel",
        "name": "Daniel Thomas",
        "email": "daniel.thomas@sprintiq-eng.com",
        "legacy_emails": ["daniel.thomas@demo.sprintiq.local"],
        "skills": "DevOps, Docker, CI/CD",
        "available_hours": 24.0,
        "daily_capacity": 5.0,
    },
]


def resolve_project_owner():
    """Select an active Project Manager (preferring pm@sprintiq.com) or Administrator."""
    pm_primary = User.query.filter_by(email="pm@sprintiq.com", is_active=True).first()
    if pm_primary:
        return pm_primary
    any_pm = User.query.filter_by(role="project_manager", is_active=True).order_by(User.id).first()
    if any_pm:
        return any_pm
    admin_primary = User.query.filter_by(email="admin@sprintiq.com", is_active=True).first()
    if admin_primary:
        return admin_primary
    any_admin = User.query.filter_by(role="administrator", is_active=True).order_by(User.id).first()
    if any_admin:
        return any_admin
    raise RuntimeError("No active Project Manager or Administrator account exists to own projects.")


def get_or_create_member(spec, stats):
    existing = TeamMember.query.filter_by(email=spec["email"]).first()
    if existing:
        stats["reused"].append(f"TeamMember: {existing.name} <{existing.email}> (id={existing.id})")
        return existing

    for legacy_email in spec.get("legacy_emails", []):
        legacy = TeamMember.query.filter_by(email=legacy_email).first()
        if legacy:
            legacy.email = spec["email"]
            legacy.name = spec["name"]
            legacy.skills = spec["skills"]
            legacy.available_hours = spec["available_hours"]
            legacy.daily_capacity = spec["daily_capacity"]
            db.session.flush()
            stats["updated"].append(
                f"TeamMember: normalized {legacy.name} <{legacy_email}> -> <{spec['email']}> (id={legacy.id})"
            )
            return legacy

    member = TeamMember(
        name=spec["name"],
        email=spec["email"],
        skills=spec["skills"],
        available_hours=spec["available_hours"],
        daily_capacity=spec["daily_capacity"],
    )
    db.session.add(member)
    db.session.flush()
    stats["created"].append(
        f"TeamMember: {member.name} <{member.email}> "
        f"(skills='{member.skills}', avail={member.available_hours}h, daily={member.daily_capacity}h)"
    )
    return member


def get_or_create_project(name, description, start_date, end_date, status, owner, stats, legacy_names=()):
    existing = Project.query.filter_by(name=name).first()
    if existing:
        stats["reused"].append(f"Project: '{existing.name}' (id={existing.id})")
        return existing

    for legacy_name in legacy_names:
        legacy = Project.query.filter_by(name=legacy_name).first()
        if legacy:
            legacy.name = name
            legacy.description = description
            legacy.start_date = start_date
            legacy.end_date = end_date
            legacy.status = status
            db.session.flush()
            stats["updated"].append(f"Project: '{legacy_name}' -> '{name}' (id={legacy.id})")
            return legacy

    project = Project(
        owner_id=owner.id,
        name=name,
        description=description,
        start_date=start_date,
        end_date=end_date,
        status=status,
    )
    db.session.add(project)
    db.session.flush()
    stats["created"].append(
        f"Project: '{project.name}' (owner={owner.email}, {start_date}..{end_date}, status={status})"
    )
    return project


def ensure_project_membership(project, member, stats):
    existing = ProjectMember.query.filter_by(
        project_id=project.id, team_member_id=member.id
    ).first()
    if existing:
        stats["reused"].append(f"ProjectMember: {member.name} -> '{project.name}'")
        return existing

    pm = ProjectMember(project=project, team_member=member)
    db.session.add(pm)
    db.session.flush()
    stats["created"].append(f"ProjectMember: {member.name} -> '{project.name}'")
    return pm


def get_or_create_sprint(project, name, start_date, end_date, status, sprint_goal, stats, legacy_names=()):
    existing = Sprint.query.filter_by(project_id=project.id, name=name).first()
    if existing:
        stats["reused"].append(f"Sprint: '{existing.name}' in '{project.name}' (id={existing.id})")
        return existing

    for legacy_name in legacy_names:
        legacy = Sprint.query.filter_by(project_id=project.id, name=legacy_name).first()
        if legacy:
            legacy.name = name
            legacy.start_date = start_date
            legacy.end_date = end_date
            legacy.status = status
            legacy.sprint_goal = sprint_goal
            db.session.flush()
            stats["updated"].append(f"Sprint: '{legacy_name}' -> '{name}' in '{project.name}' (id={legacy.id})")
            return legacy

    sprint = Sprint(
        project=project,
        name=name,
        start_date=start_date,
        end_date=end_date,
        status=status,
        sprint_goal=sprint_goal,
    )
    db.session.add(sprint)
    db.session.flush()
    stats["created"].append(
        f"Sprint: '{sprint.name}' in '{project.name}' ({start_date}..{end_date}, status={status})"
    )
    return sprint


def get_or_create_task(project, sprint, spec, stats):
    existing = Task.query.filter_by(project_id=project.id, title=spec["title"]).first()
    if existing:
        stats["reused"].append(f"Task: '{existing.title}' in '{project.name}' (id={existing.id})")
        return existing

    for legacy_title in spec.get("legacy_titles", []):
        legacy = Task.query.filter_by(project_id=project.id, title=legacy_title).first()
        if legacy:
            legacy.sprint = sprint
            legacy.title = spec["title"]
            legacy.description = spec["description"]
            legacy.required_skills = spec["required_skills"]
            legacy.priority = spec["priority"]
            legacy.estimated_hours = spec["estimated_hours"]
            legacy.actual_hours = spec["actual_hours"]
            legacy.status = spec["status"]
            legacy.due_date = spec["due_date"]
            db.session.flush()
            stats["updated"].append(
                f"Task: '{legacy_title}' -> '{spec['title']}' in '{project.name}' (id={legacy.id})"
            )
            return legacy

    task = Task(
        project=project,
        sprint=sprint,
        title=spec["title"],
        description=spec["description"],
        required_skills=spec["required_skills"],
        priority=spec["priority"],
        estimated_hours=spec["estimated_hours"],
        actual_hours=spec["actual_hours"],
        status=spec["status"],
        due_date=spec["due_date"],
    )
    db.session.add(task)
    db.session.flush()
    scope_name = sprint.name if sprint else "Product Backlog"
    stats["created"].append(
        f"Task: '{task.title}' [{project.name} / {scope_name}] "
        f"(status={task.status}, priority={task.priority}, est={task.estimated_hours}h, act={task.actual_hours}h, due={task.due_date})"
    )
    return task


def ensure_task_assignment(task, member, assigned_hours, sprint, stats):
    existing = TaskAssignment.query.filter_by(
        task_id=task.id, team_member_id=member.id
    ).first()
    if existing:
        stats["reused"].append(f"TaskAssignment: '{task.title}' -> {member.name} ({existing.assigned_hours}h)")
        return existing

    skill_score = skill_match_score(task.required_skills, member.skills)
    workload = member_workload(member, sprint) if sprint else None
    score_info = candidate_score(task, workload) if workload else None

    assignment = TaskAssignment(
        task=task,
        team_member=member,
        assigned_hours=assigned_hours,
    )
    db.session.add(assignment)
    db.session.flush()
    score_label = (
        f"score={score_info['score']}, skill_match={skill_score}%"
        if score_info
        else f"skill_match={skill_score}%"
    )
    stats["created"].append(
        f"TaskAssignment: '{task.title}' -> {member.name} ({assigned_hours}h, {score_label})"
    )
    return assignment


def ensure_completion_audit(task, project, completed_on, owner, stats):
    """Record explicit completion date via AuditLog so Deadline Adherence uses real history."""
    if task.status != "done" or not completed_on:
        return None
    existing = AuditLog.query.filter_by(
        entity_type="Task", entity_id=task.id, action="task_completed"
    ).first()
    clean_details = f"Marked '{task.title}' completed on {completed_on.isoformat()}"
    if existing:
        if "demo" in (existing.details or "").lower() or "seeded" in (existing.details or "").lower():
            existing.details = clean_details
            db.session.flush()
            stats["updated"].append(f"AuditLog(task_completed): cleaned details for Task '{task.title}'")
        else:
            stats["reused"].append(f"AuditLog(task_completed): Task '{task.title}' ({existing.created_at.date()})")
        return existing

    completed_dt = datetime.combine(completed_on, time(15, 30), tzinfo=timezone.utc)
    log_entry = AuditLog(
        user_id=owner.id,
        user_username=owner.username,
        action="task_completed",
        entity_type="Task",
        entity_id=task.id,
        project_id=project.id,
        details=clean_details,
        created_at=completed_dt,
    )
    db.session.add(log_entry)
    db.session.flush()
    stats["created"].append(f"AuditLog(task_completed): Task '{task.title}' completed_on={completed_on}")
    return log_entry


def build_portfolio_blueprint(today):
    """Define the 5 realistic Agile projects, their sprints, tasks, and assignments."""
    return [
        # ------------------------------------------------------------------
        # 1. SprintIQ Agile Platform
        # ------------------------------------------------------------------
        {
            "name": "SprintIQ Agile Platform",
            "legacy_names": ["SprintIQ Demonstration Project"],
            "description": (
                "Enterprise Agile sprint planning, multi-factor AI task allocation, "
                "What-if simulation, proactive risk detection, and analytics platform."
            ),
            "start_date": today - timedelta(days=28),
            "end_date": today + timedelta(days=35),
            "status": "active",
            "sprints": [
                {
                    "key": "s1",
                    "name": "Sprint 1 — Foundation and Backlog",
                    "start_date": today - timedelta(days=28),
                    "end_date": today - timedelta(days=15),
                    "status": "completed",
                    "sprint_goal": "Establish RBAC authentication, relational schema, and core task backlog foundation.",
                },
                {
                    "key": "s2",
                    "name": "Sprint 2 — Core Feature Development",
                    "start_date": today - timedelta(days=10),
                    "end_date": today + timedelta(days=3),
                    "status": "active",
                    "sprint_goal": "Deliver user profile APIs, interactive Kanban UI, external integrations, and optimization.",
                },
                {
                    "key": "s3",
                    "name": "Sprint 3 — Testing and Release",
                    "start_date": today + timedelta(days=4),
                    "end_date": today + timedelta(days=17),
                    "status": "planned",
                    "sprint_goal": "Execute automated Selenium test suite, CI/CD release pipeline, and architecture documentation.",
                },
            ],
            "tasks": [
                {
                    "sprint_key": "s1",
                    "title": "Authentication and Role-Based Authorization",
                    "description": "Implement secure Flask-Login authentication, password hashing, and RBAC route guards.",
                    "required_skills": "Python, Flask, REST API",
                    "priority": "critical",
                    "estimated_hours": 16.0,
                    "actual_hours": 15.0,
                    "status": "done",
                    "due_date": today - timedelta(days=22),
                    "completed_on": today - timedelta(days=23),
                    "assignments": [("alex", 16.0)],
                },
                {
                    "sprint_key": "s1",
                    "title": "Database Schema and Relational Migrations",
                    "description": "Design normalized SQLAlchemy models for projects, sprints, tasks, and skill assignments.",
                    "required_skills": "Python, Database Design, SQL",
                    "priority": "high",
                    "estimated_hours": 14.0,
                    "actual_hours": 16.0,
                    "status": "done",
                    "due_date": today - timedelta(days=19),
                    "completed_on": today - timedelta(days=20),
                    "assignments": [("kavya", 14.0)],
                },
                {
                    "sprint_key": "s1",
                    "title": "Core Dashboard UI Shell & Navigation",
                    "description": "Build responsive Bootstrap 5 dashboard shell, navigation sidebar, and theme styling.",
                    "required_skills": "React, JavaScript, UI Development",
                    "priority": "high",
                    "estimated_hours": 14.0,
                    "actual_hours": 17.5,
                    "status": "done",
                    "due_date": today - timedelta(days=18),
                    "completed_on": today - timedelta(days=16),
                    "assignments": [("priya", 14.0)],
                },
                {
                    "sprint_key": "s1",
                    "title": "Task Management Backlog CRUD Workflows",
                    "description": "Deliver backlog task creation, editing, filtering, and sprint commitment endpoints.",
                    "required_skills": "Python, Flask, API Development",
                    "priority": "medium",
                    "estimated_hours": 12.0,
                    "actual_hours": 11.0,
                    "status": "done",
                    "due_date": today - timedelta(days=16),
                    "completed_on": today - timedelta(days=17),
                    "assignments": [("alex", 12.0)],
                },
                {
                    "sprint_key": "s2",
                    "title": "User Profile API & Skill Matrix Endpoints",
                    "description": "Expose REST endpoints for developer skill updates, capacity thresholds, and workload views.",
                    "required_skills": "Python, Flask, REST API",
                    "priority": "critical",
                    "estimated_hours": 24.0,
                    "actual_hours": 16.0,
                    "status": "in_progress",
                    "due_date": today - timedelta(days=4),
                    "assignments": [("alex", 24.0)],
                },
                {
                    "sprint_key": "s2",
                    "title": "External API Integration Gateway",
                    "description": "Build outbound webhook integration and JSON payload validation for project sync.",
                    "required_skills": "Python, API Development, REST API",
                    "priority": "high",
                    "estimated_hours": 22.0,
                    "actual_hours": 4.0,
                    "status": "todo",
                    "due_date": today + timedelta(days=1),
                    "assignments": [("alex", 22.0)],
                },
                {
                    "sprint_key": "s2",
                    "title": "Dashboard UI Interactive Charts & Kanban",
                    "description": "Implement Chart.js analytics widgets and drag-and-drop Kanban task state updates.",
                    "required_skills": "React, JavaScript, UI Development",
                    "priority": "high",
                    "estimated_hours": 18.0,
                    "actual_hours": 11.0,
                    "status": "in_progress",
                    "due_date": today + timedelta(days=2),
                    "assignments": [("priya", 18.0)],
                },
                {
                    "sprint_key": "s2",
                    "title": "Task Management Frontend State Controls",
                    "description": "Add optimistic UI status transitions, priority badges, and sprint picker usability polish.",
                    "required_skills": "React, JavaScript, UI Development",
                    "priority": "medium",
                    "estimated_hours": 12.0,
                    "actual_hours": 6.0,
                    "status": "in_progress",
                    "due_date": today + timedelta(days=3),
                    "assignments": [("priya", 12.0)],
                },
                {
                    "sprint_key": "s2",
                    "title": "Deployment Pipeline & Database Performance Optimization",
                    "description": "Configure Docker build pipeline and optimize relational indexes for sprint reporting queries.",
                    "required_skills": "Database Design, DevOps, Docker",
                    "priority": "high",
                    "estimated_hours": 30.0,
                    "actual_hours": 12.0,
                    "status": "in_progress",
                    "due_date": today - timedelta(days=2),
                    "assignments": [("kavya", 22.0), ("daniel", 8.0)],
                },
                {
                    "sprint_key": "s2",
                    "title": "API Integration Payload Adapter Refactor",
                    "description": "Refactor legacy REST API serializers and Flask response handlers for strict error envelopes.",
                    "required_skills": "Python, Flask, REST API",
                    "priority": "medium",
                    "estimated_hours": 12.0,
                    "actual_hours": 3.0,
                    "status": "in_progress",
                    "due_date": today + timedelta(days=2),
                    "assignments": [("rahul", 12.0)],
                },
                {
                    "sprint_key": "s2",
                    "title": "Automated Testing Regression Harness",
                    "description": "Create end-to-end Selenium browser tests covering login, backlog commits, and analytics.",
                    "required_skills": "Testing, Automation, Selenium",
                    "priority": "high",
                    "estimated_hours": 20.0,
                    "actual_hours": 0.0,
                    "status": "todo",
                    "due_date": today + timedelta(days=2),
                    "assignments": [],
                },
                {
                    "sprint_key": "s2",
                    "title": "High-Availability Cloud Cluster & Performance Scaling",
                    "description": "Provision multi-region container orchestration and distributed cache clustering.",
                    "required_skills": "Kubernetes, Terraform",
                    "priority": "critical",
                    "estimated_hours": 60.0,
                    "actual_hours": 0.0,
                    "status": "todo",
                    "due_date": today + timedelta(days=1),
                    "assignments": [],
                },
                {
                    "sprint_key": "s3",
                    "title": "Automated Selenium Load & Security Verification",
                    "description": "Execute RBAC security penetration checks and UI load test assertions across endpoints.",
                    "required_skills": "Testing, Automation, Selenium",
                    "priority": "high",
                    "estimated_hours": 16.0,
                    "actual_hours": 0.0,
                    "status": "todo",
                    "due_date": today + timedelta(days=10),
                    "assignments": [("rahul", 16.0)],
                },
                {
                    "sprint_key": "s3",
                    "title": "CI/CD Release Pipeline & Deployment Documentation",
                    "description": "Finalize Docker release tags, staging deployment workflow, and operations runbook.",
                    "required_skills": "DevOps, Docker, CI/CD",
                    "priority": "medium",
                    "estimated_hours": 14.0,
                    "actual_hours": 0.0,
                    "status": "todo",
                    "due_date": today + timedelta(days=14),
                    "assignments": [],
                },
                {
                    "sprint_key": None,
                    "title": "REST API & System Architecture Documentation",
                    "description": "Publish OpenAPI endpoint references, RBAC permission matrices, and onboarding guides.",
                    "required_skills": "REST API, API Development",
                    "priority": "medium",
                    "estimated_hours": 10.0,
                    "actual_hours": 0.0,
                    "status": "todo",
                    "due_date": today + timedelta(days=21),
                    "assignments": [],
                },
            ],
        },
        # ------------------------------------------------------------------
        # 2. E-Commerce Management System
        # ------------------------------------------------------------------
        {
            "name": "E-Commerce Management System",
            "legacy_names": ["Agile Product Development Demo"],
            "description": (
                "Multi-vendor online storefront supporting searchable product catalogs, "
                "shopping cart state, payment gateway webhooks, and automated order fulfillment."
            ),
            "start_date": today - timedelta(days=21),
            "end_date": today + timedelta(days=42),
            "status": "active",
            "sprints": [
                {
                    "key": "s1",
                    "name": "Sprint 1 — Storefront and Catalog Core",
                    "legacy_names": ["Sprint 1 — Prototype & Integration"],
                    "start_date": today - timedelta(days=21),
                    "end_date": today - timedelta(days=8),
                    "status": "completed",
                    "sprint_goal": "Launch searchable storefront UI, normalized product catalog schema, and cart session persistence.",
                },
                {
                    "key": "s2",
                    "name": "Sprint 2 — Checkout and Order Fulfillment",
                    "start_date": today - timedelta(days=6),
                    "end_date": today + timedelta(days=4),
                    "status": "active",
                    "sprint_goal": "Complete payment gateway webhooks, checkout UI, fulfillment tracking, and storefront CI/CD.",
                },
            ],
            "tasks": [
                {
                    "sprint_key": "s1",
                    "legacy_titles": ["Demo Portal UI Component Kit"],
                    "title": "Storefront Product Catalog UI",
                    "description": "Build responsive React product grid, facet filters, and SKU variant selector components.",
                    "required_skills": "React, JavaScript, UI Development",
                    "priority": "high",
                    "estimated_hours": 16.0,
                    "actual_hours": 15.0,
                    "status": "done",
                    "due_date": today - timedelta(days=10),
                    "completed_on": today - timedelta(days=11),
                    "assignments": [("priya", 16.0)],
                },
                {
                    "sprint_key": "s1",
                    "legacy_titles": ["Service Telemetry & Docker Health Probe"],
                    "title": "Product Inventory SQL Schema & Indexing",
                    "description": "Design relational SKU, category, pricing tier, and warehouse stock tables with composite indexes.",
                    "required_skills": "Python, Database Design, SQL",
                    "priority": "high",
                    "estimated_hours": 14.0,
                    "actual_hours": 14.0,
                    "status": "done",
                    "due_date": today - timedelta(days=9),
                    "completed_on": today - timedelta(days=10),
                    "assignments": [("kavya", 14.0)],
                },
                {
                    "sprint_key": "s1",
                    "title": "Shopping Cart REST API & Session Store",
                    "description": "Implement persistent cart endpoints supporting promo coupons, tax calculation, and concurrency locks.",
                    "required_skills": "Python, Flask, REST API",
                    "priority": "medium",
                    "estimated_hours": 12.0,
                    "actual_hours": 15.0,
                    "status": "done",
                    "due_date": today - timedelta(days=11),
                    "completed_on": today - timedelta(days=9),  # Late completion
                    "assignments": [("alex", 12.0)],
                },
                {
                    "sprint_key": "s2",
                    "title": "Payment Gateway & Webhook Verification",
                    "description": "Integrate tokenized payment intent processing and idempotent webhook signature validation.",
                    "required_skills": "Python, Flask, REST API, API Development",
                    "priority": "critical",
                    "estimated_hours": 28.0,
                    "actual_hours": 16.0,
                    "status": "in_progress",
                    "due_date": today - timedelta(days=2),  # Overdue
                    "assignments": [("alex", 28.0)],
                },
                {
                    "sprint_key": "s2",
                    "title": "Checkout Flow & Order Summary UI",
                    "description": "Deliver multi-step address entry, shipping calculator, and real-time order confirmation views.",
                    "required_skills": "React, JavaScript, UI Development",
                    "priority": "high",
                    "estimated_hours": 28.0,
                    "actual_hours": 14.0,
                    "status": "in_progress",
                    "due_date": today + timedelta(days=2),  # Upcoming
                    "assignments": [("priya", 28.0)],
                },
                {
                    "sprint_key": "s2",
                    "title": "Order Fulfillment & Shipment Tracking API",
                    "description": "Expose carrier tracking webhooks, invoice generation, and return merchandise authorization APIs.",
                    "required_skills": "Python, API Development, Database Design",
                    "priority": "high",
                    "estimated_hours": 24.0,
                    "actual_hours": 0.0,
                    "status": "todo",
                    "due_date": today + timedelta(days=3),
                    "assignments": [("kavya", 24.0)],
                },
                {
                    "sprint_key": "s2",
                    "title": "Containerized Storefront CI/CD Pipeline",
                    "description": "Automate Docker multi-stage builds, staging smoke checks, and zero-downtime blue/green releases.",
                    "required_skills": "DevOps, Docker, CI/CD",
                    "priority": "medium",
                    "estimated_hours": 26.0,
                    "actual_hours": 0.0,
                    "status": "todo",
                    "due_date": today + timedelta(days=1),
                    "assignments": [("daniel", 26.0)],  # Daniel 26/24 = 108.3% Overloaded in Sprint 2
                },
                {
                    "sprint_key": "s2",
                    "title": "Automated Checkout Selenium Regression Suite",
                    "description": "Author automated browser test cases verifying cart totals, coupon errors, and payment callbacks.",
                    "required_skills": "Testing, Automation, Selenium",
                    "priority": "high",
                    "estimated_hours": 18.0,
                    "actual_hours": 0.0,
                    "status": "todo",
                    "due_date": today + timedelta(days=3),
                    "assignments": [],  # Unassigned with Rahul eligible
                },
                {
                    "sprint_key": None,
                    "legacy_titles": ["Backlog Grooming & Stakeholder Documentation"],
                    "title": "Merchant Onboarding & API Integration Guide",
                    "description": "Document vendor catalog import schemas, rate limits, and webhook retry policies.",
                    "required_skills": "API Development, REST API",
                    "priority": "low",
                    "estimated_hours": 8.0,
                    "actual_hours": 0.0,
                    "status": "todo",
                    "due_date": today + timedelta(days=25),
                    "assignments": [],
                },
            ],
        },
        # ------------------------------------------------------------------
        # 3. Campus Management Portal
        # ------------------------------------------------------------------
        {
            "name": "Campus Management Portal",
            "legacy_names": [],
            "description": (
                "Unified university academic portal handling student enrollment, "
                "faculty course timetables, attendance tracking, gradebooks, and campus notifications."
            ),
            "start_date": today - timedelta(days=25),
            "end_date": today + timedelta(days=38),
            "status": "active",
            "sprints": [
                {
                    "key": "s1",
                    "name": "Sprint 1 — Identity and Course Enrollment",
                    "start_date": today - timedelta(days=25),
                    "end_date": today - timedelta(days=12),
                    "status": "completed",
                    "sprint_goal": "Launch university single sign-on, course prerequisite validation, and enrollment dashboard.",
                },
                {
                    "key": "s2",
                    "name": "Sprint 2 — Attendance, Gradebook and Alerts",
                    "start_date": today - timedelta(days=5),
                    "end_date": today + timedelta(days=9),
                    "status": "active",
                    "sprint_goal": "Build attendance tracking APIs, faculty gradebook UI, and automated QA checks.",
                },
            ],
            "tasks": [
                {
                    "sprint_key": "s1",
                    "title": "Student and Faculty Role Authentication",
                    "description": "Configure federated academic login flows with separate student, faculty, and registrar permissions.",
                    "required_skills": "Python, Flask, REST API",
                    "priority": "critical",
                    "estimated_hours": 16.0,
                    "actual_hours": 15.0,
                    "status": "done",
                    "due_date": today - timedelta(days=16),
                    "completed_on": today - timedelta(days=17),
                    "assignments": [("alex", 16.0)],
                },
                {
                    "sprint_key": "s1",
                    "title": "Academic Semester & Timetable Database Schema",
                    "description": "Model departments, course prerequisites, classroom schedules, and credit hour constraints.",
                    "required_skills": "Python, Database Design, SQL",
                    "priority": "high",
                    "estimated_hours": 18.0,
                    "actual_hours": 17.0,
                    "status": "done",
                    "due_date": today - timedelta(days=14),
                    "completed_on": today - timedelta(days=14),
                    "assignments": [("kavya", 18.0)],
                },
                {
                    "sprint_key": "s1",
                    "title": "Student Course Registration Portal UI",
                    "description": "Develop interactive semester planner, seat availability badges, and waitlist confirmation modals.",
                    "required_skills": "React, JavaScript, UI Development",
                    "priority": "high",
                    "estimated_hours": 16.0,
                    "actual_hours": 16.0,
                    "status": "done",
                    "due_date": today - timedelta(days=13),
                    "completed_on": today - timedelta(days=13),
                    "assignments": [("priya", 16.0)],
                },
                {
                    "sprint_key": "s2",
                    "title": "Attendance Recording & Biometric Sync API",
                    "description": "Build lecture attendance ingestion endpoints and threshold warning notifications.",
                    "required_skills": "Python, Flask, REST API",
                    "priority": "high",
                    "estimated_hours": 30.0,
                    "actual_hours": 18.0,
                    "status": "in_progress",
                    "due_date": today + timedelta(days=4),
                    "assignments": [("alex", 30.0)],  # 75% balanced
                },
                {
                    "sprint_key": "s2",
                    "title": "Faculty Gradebook & GPA Calculation UI",
                    "description": "Implement inline rubric scoring grid, weighted GPA previews, and transcript export actions.",
                    "required_skills": "React, JavaScript, UI Development",
                    "priority": "medium",
                    "estimated_hours": 26.0,
                    "actual_hours": 12.0,
                    "status": "in_progress",
                    "due_date": today + timedelta(days=6),
                    "assignments": [("priya", 26.0)],  # 72.2% balanced
                },
                {
                    "sprint_key": "s2",
                    "title": "Automated Registration & Prerequisite QA Suite",
                    "description": "Verify timetable conflict blocking and concurrent seat allocation through Selenium suites.",
                    "required_skills": "Testing, Automation, Selenium",
                    "priority": "high",
                    "estimated_hours": 24.0,
                    "actual_hours": 10.0,
                    "status": "in_progress",
                    "due_date": today + timedelta(days=5),
                    "assignments": [("rahul", 24.0)],  # 75% balanced
                },
                {
                    "sprint_key": "s2",
                    "title": "Campus Notification Worker Containerization",
                    "description": "Package asynchronous email/SMS alert workers with Docker healthchecks and CI verification.",
                    "required_skills": "DevOps, Docker, CI/CD",
                    "priority": "medium",
                    "estimated_hours": 18.0,
                    "actual_hours": 0.0,
                    "status": "todo",
                    "due_date": today - timedelta(days=1),  # Overdue
                    "assignments": [("daniel", 18.0)],  # 75% balanced
                },
                {
                    "sprint_key": "s2",
                    "title": "Scholarship Eligibility Evaluation Engine",
                    "description": "Automate merit and attendance compliance scoring against semester academic standing.",
                    "required_skills": "Python, API Development, Database Design",
                    "priority": "high",
                    "estimated_hours": 22.0,
                    "actual_hours": 0.0,
                    "status": "todo",
                    "due_date": today + timedelta(days=7),
                    "assignments": [],  # Unassigned with Kavya eligible (30h remaining)
                },
                {
                    "sprint_key": None,
                    "title": "Digital Library Catalog Search Integration",
                    "description": "Connect campus ISBN availability endpoints into the student portal sidebar.",
                    "required_skills": "REST API, SQL",
                    "priority": "medium",
                    "estimated_hours": 12.0,
                    "actual_hours": 0.0,
                    "status": "todo",
                    "due_date": today + timedelta(days=24),
                    "assignments": [],
                },
                {
                    "sprint_key": None,
                    "title": "Exam Hall Seating & Admit Card Documentation",
                    "description": "Specify printable admit card templates and registrar operational procedures.",
                    "required_skills": "UI Development, Testing",
                    "priority": "low",
                    "estimated_hours": 10.0,
                    "actual_hours": 0.0,
                    "status": "todo",
                    "due_date": today + timedelta(days=28),
                    "assignments": [],
                },
            ],
        },
        # ------------------------------------------------------------------
        # 4. Healthcare Appointment Platform
        # ------------------------------------------------------------------
        {
            "name": "Healthcare Appointment Platform",
            "legacy_names": [],
            "description": (
                "Patient scheduling and clinical coordination platform offering physician availability "
                "calendars, teleconsultation workflows, reminder dispatches, and audit compliance."
            ),
            "start_date": today - timedelta(days=20),
            "end_date": today + timedelta(days=40),
            "status": "active",
            "sprints": [
                {
                    "key": "s1",
                    "name": "Sprint 1 — Clinic Scheduling Core",
                    "start_date": today - timedelta(days=20),
                    "end_date": today - timedelta(days=7),
                    "status": "completed",
                    "sprint_goal": "Establish patient consent logging, clinic slot schema, and booking calendar interface.",
                },
                {
                    "key": "s2",
                    "name": "Sprint 2 — Telehealth and Compliance",
                    "start_date": today - timedelta(days=6),
                    "end_date": today + timedelta(days=3),
                    "status": "active",
                    "sprint_goal": "Deliver appointment rescheduling locks, telehealth room UI, and encrypted backup pipelines.",
                },
            ],
            "tasks": [
                {
                    "sprint_key": "s1",
                    "title": "Patient Consent & Clinical Audit Service",
                    "description": "Record immutable consent timestamps and role-scoped access logs for patient records.",
                    "required_skills": "Python, Flask, REST API",
                    "priority": "critical",
                    "estimated_hours": 14.0,
                    "actual_hours": 18.0,
                    "status": "done",
                    "due_date": today - timedelta(days=12),
                    "completed_on": today - timedelta(days=9),  # Late
                    "assignments": [("alex", 14.0)],
                },
                {
                    "sprint_key": "s1",
                    "title": "Physician Availability & Clinic Schema Design",
                    "description": "Model multi-clinic schedules, buffer intervals, and practitioner specialty lookups.",
                    "required_skills": "Python, Database Design, SQL",
                    "priority": "high",
                    "estimated_hours": 16.0,
                    "actual_hours": 15.0,
                    "status": "done",
                    "due_date": today - timedelta(days=10),
                    "completed_on": today - timedelta(days=11),  # On time
                    "assignments": [("kavya", 16.0)],
                },
                {
                    "sprint_key": "s1",
                    "title": "Practitioner Slot Booking Calendar UI",
                    "description": "Create accessible time-slot selector with timezone normalization and instant confirmation.",
                    "required_skills": "React, JavaScript, UI Development",
                    "priority": "high",
                    "estimated_hours": 14.0,
                    "actual_hours": 19.0,
                    "status": "done",
                    "due_date": today - timedelta(days=8),
                    "completed_on": today - timedelta(days=6),  # Late
                    "assignments": [("priya", 14.0)],
                },
                {
                    "sprint_key": "s2",
                    "title": "Appointment Conflict Lock & Rescheduling API",
                    "description": "Enforce atomic slot reservation locking to prevent double bookings during peak hours.",
                    "required_skills": "Python, Flask, API Development",
                    "priority": "critical",
                    "estimated_hours": 32.0,
                    "actual_hours": 20.0,
                    "status": "in_progress",
                    "due_date": today - timedelta(days=3),  # Overdue
                    "assignments": [("kavya", 32.0)],  # 32/30 = 106.7% Overloaded
                },
                {
                    "sprint_key": "s2",
                    "title": "Teleconsultation Waiting Room & Video UI",
                    "description": "Build patient pre-call device verification and clinician queue management screens.",
                    "required_skills": "React, JavaScript, UI Development",
                    "priority": "critical",
                    "estimated_hours": 40.0,
                    "actual_hours": 0.0,
                    "status": "todo",
                    "due_date": today + timedelta(days=1),  # Upcoming HIGH deadline
                    "assignments": [("priya", 40.0)],  # 40/36 = 111.1% Overloaded
                },
                {
                    "sprint_key": "s2",
                    "title": "Encrypted Clinical Backup & CI Compliance Pipeline",
                    "description": "Automate encrypted PostgreSQL snapshot verification and Docker image vulnerability scans.",
                    "required_skills": "DevOps, Docker, CI/CD",
                    "priority": "high",
                    "estimated_hours": 20.0,
                    "actual_hours": 8.0,
                    "status": "in_progress",
                    "due_date": today + timedelta(days=2),
                    "assignments": [("daniel", 20.0)],  # 83.3% balanced
                },
                {
                    "sprint_key": "s2",
                    "title": "Appointment Booking Accessibility & E2E Tests",
                    "description": "Run keyboard navigation audits and end-to-end Selenium cancellation flow verification.",
                    "required_skills": "Testing, Automation, Selenium",
                    "priority": "high",
                    "estimated_hours": 16.0,
                    "actual_hours": 0.0,
                    "status": "todo",
                    "due_date": today + timedelta(days=2),
                    "assignments": [("rahul", 16.0)],  # 50%
                },
                {
                    "sprint_key": "s2",
                    "title": "HL7 FHIR External EHR Connector",
                    "description": "Synchronize patient demographic summaries with hospital HL7 FHIR interoperability endpoints.",
                    "required_skills": "HL7 FHIR, Interoperability, Python",
                    "priority": "high",
                    "estimated_hours": 26.0,
                    "actual_hours": 0.0,
                    "status": "todo",
                    "due_date": today + timedelta(days=3),
                    "assignments": [],  # Unassigned; Alex has partial Python match (26h <= 40h remaining)
                },
                {
                    "sprint_key": None,
                    "title": "Automated SMS & Email Reminder Templates",
                    "description": "Configure multilingual appointment reminders 24 hours prior to scheduled consultations.",
                    "required_skills": "REST API, UI Development",
                    "priority": "medium",
                    "estimated_hours": 8.0,
                    "actual_hours": 0.0,
                    "status": "todo",
                    "due_date": today + timedelta(days=20),
                    "assignments": [],
                },
            ],
        },
        # ------------------------------------------------------------------
        # 5. Inventory and Supply Chain System
        # ------------------------------------------------------------------
        {
            "name": "Inventory and Supply Chain System",
            "legacy_names": [],
            "description": (
                "Real-time warehouse stock ledger, purchase order approvals, supplier SLA tracking, "
                "barcode dispatch UI, and automated reorder forecasting."
            ),
            "start_date": today - timedelta(days=14),
            "end_date": today + timedelta(days=45),
            "status": "active",
            "sprints": [
                {
                    "key": "s1",
                    "name": "Sprint 1 — Warehouse Stock and Supplier Core",
                    "start_date": today - timedelta(days=10),
                    "end_date": today + timedelta(days=4),
                    "status": "active",
                    "sprint_goal": "Deliver real-time stock ledger, purchase order approvals, barcode UI, and supplier webhooks.",
                },
                {
                    "key": "s2",
                    "name": "Sprint 2 — Forecasting and Logistics Automation",
                    "start_date": today + timedelta(days=5),
                    "end_date": today + timedelta(days=18),
                    "status": "planned",
                    "sprint_goal": "Implement low-stock reorder thresholds, SLA scorecards, and warehouse transfer audits.",
                },
            ],
            "tasks": [
                {
                    "sprint_key": "s1",
                    "title": "Warehouse SKU & Stock Ledger Database",
                    "description": "Build double-entry inventory movement schema tracking bin locations, lots, and expirations.",
                    "required_skills": "Python, Database Design, SQL",
                    "priority": "critical",
                    "estimated_hours": 18.0,
                    "actual_hours": 16.0,
                    "status": "done",
                    "due_date": today - timedelta(days=2),
                    "completed_on": today - timedelta(days=3),  # On time
                    "assignments": [("kavya", 18.0)],
                },
                {
                    "sprint_key": "s1",
                    "title": "Purchase Order Approval Workflow API",
                    "description": "Implement multi-tier procurement approvals, budget checks, and supplier dispatch endpoints.",
                    "required_skills": "Python, Flask, REST API",
                    "priority": "high",
                    "estimated_hours": 24.0,
                    "actual_hours": 12.0,
                    "status": "in_progress",
                    "due_date": today + timedelta(days=2),  # Upcoming
                    "assignments": [("alex", 24.0)],
                },
                {
                    "sprint_key": "s1",
                    "title": "Barcode Scanner & Stock Dispatch Dashboard UI",
                    "description": "Create responsive receiving/dispatch scanner interface with instant quantity reconciliation.",
                    "required_skills": "React, JavaScript, UI Development",
                    "priority": "high",
                    "estimated_hours": 22.0,
                    "actual_hours": 10.0,
                    "status": "in_progress",
                    "due_date": today + timedelta(days=3),
                    "assignments": [("priya", 22.0)],
                },
                {
                    "sprint_key": "s1",
                    "title": "Supplier EDI Webhook & ASN Integration",
                    "description": "Parse incoming Advance Ship Notices from tier-1 logistics carriers via Flask webhooks.",
                    "required_skills": "Python, API Development, REST API",
                    "priority": "medium",
                    "estimated_hours": 14.0,
                    "actual_hours": 0.0,
                    "status": "todo",
                    "due_date": today - timedelta(days=1),  # Overdue
                    "assignments": [("alex", 14.0)],  # Alex total = 38/40 = 95% Balanced
                },
                {
                    "sprint_key": "s1",
                    "title": "Automated Stock Movement QA Suite",
                    "description": "Validate concurrent stock deduction locks and purchase order receipt flows in Selenium.",
                    "required_skills": "Testing, Automation, Selenium",
                    "priority": "medium",
                    "estimated_hours": 24.0,
                    "actual_hours": 0.0,
                    "status": "todo",
                    "due_date": today + timedelta(days=4),
                    "assignments": [("rahul", 24.0)],  # 75% balanced
                },
                {
                    "sprint_key": "s1",
                    "title": "Warehouse Microservice Docker & CI Deployment",
                    "description": "Configure containerized queue workers and automated integration test pipelines.",
                    "required_skills": "DevOps, Docker, CI/CD",
                    "priority": "medium",
                    "estimated_hours": 16.0,
                    "actual_hours": 0.0,
                    "status": "todo",
                    "due_date": today + timedelta(days=4),
                    "assignments": [],  # Unassigned with Daniel eligible
                },
                {
                    "sprint_key": "s2",
                    "title": "Low-Stock Reorder Alert Threshold Engine",
                    "description": "Compute lead-time safety stock minimums and trigger automated draft purchase orders.",
                    "required_skills": "Python, SQL, API Development",
                    "priority": "high",
                    "estimated_hours": 16.0,
                    "actual_hours": 0.0,
                    "status": "todo",
                    "due_date": today + timedelta(days=12),
                    "assignments": [],
                },
                {
                    "sprint_key": None,
                    "title": "Supplier SLA Scorecard & Export Utility",
                    "description": "Aggregate on-time delivery ratios and defect rates across quarterly supplier scorecards.",
                    "required_skills": "Python, SQL, REST API",
                    "priority": "medium",
                    "estimated_hours": 12.0,
                    "actual_hours": 0.0,
                    "status": "todo",
                    "due_date": today + timedelta(days=26),
                    "assignments": [],
                },
                {
                    "sprint_key": None,
                    "title": "Inter-Warehouse Transfer Audit Trail",
                    "description": "Track chain-of-custody approvals for stock transfers between regional fulfillment hubs.",
                    "required_skills": "Database Design, Testing",
                    "priority": "low",
                    "estimated_hours": 10.0,
                    "actual_hours": 0.0,
                    "status": "todo",
                    "due_date": today + timedelta(days=30),
                    "assignments": [],
                },
            ],
        },
    ]


def seed_portfolio_environment(dry_run=False):
    today = date.today()
    owner = resolve_project_owner()
    stats = {"created": [], "updated": [], "reused": []}

    # 1. Create / normalize / reuse the 5 engineering team members
    members = {}
    for spec in TEAM_SPECS:
        members[spec["key"]] = get_or_create_member(spec, stats)

    # 2. Seed all 5 Agile projects, memberships, sprints, tasks, and assignments
    blueprint = build_portfolio_blueprint(today)
    seeded_projects = {}

    for proj_spec in blueprint:
        project = get_or_create_project(
            name=proj_spec["name"],
            description=proj_spec["description"],
            start_date=proj_spec["start_date"],
            end_date=proj_spec["end_date"],
            status=proj_spec["status"],
            owner=owner,
            stats=stats,
            legacy_names=proj_spec.get("legacy_names", ()),
        )
        seeded_projects[proj_spec["name"]] = project

        for member in members.values():
            ensure_project_membership(project, member, stats)

        sprint_map = {}
        for s_spec in proj_spec["sprints"]:
            sprint = get_or_create_sprint(
                project=project,
                name=s_spec["name"],
                start_date=s_spec["start_date"],
                end_date=s_spec["end_date"],
                status=s_spec["status"],
                sprint_goal=s_spec["sprint_goal"],
                stats=stats,
                legacy_names=s_spec.get("legacy_names", ()),
            )
            sprint_map[s_spec["key"]] = sprint

        for t_spec in proj_spec["tasks"]:
            sprint = sprint_map.get(t_spec["sprint_key"]) if t_spec["sprint_key"] else None
            task = get_or_create_task(project, sprint, t_spec, stats)
            for member_key, hours in t_spec["assignments"]:
                ensure_task_assignment(task, members[member_key], hours, sprint, stats)
            if t_spec["status"] == "done":
                ensure_completion_audit(task, project, t_spec.get("completed_on"), owner, stats)

    # Validate ranked recommendations via live allocation engine on SprintIQ Agile Platform Sprint 2
    p1 = seeded_projects["SprintIQ Agile Platform"]
    s2 = Sprint.query.filter_by(project_id=p1.id, name="Sprint 2 — Core Feature Development").first()
    unassigned_qa = Task.query.filter_by(
        project_id=p1.id,
        title="Automated Testing Regression Harness",
    ).first()
    all_members = TeamMember.query.order_by(TeamMember.name).all()
    sprint2_workloads = [member_workload(m, s2) for m in all_members] if s2 else []
    recs = ranked_recommendations(unassigned_qa, sprint2_workloads) if (unassigned_qa and sprint2_workloads) else []

    if dry_run:
        db.session.rollback()
    else:
        db.session.commit()

    return {
        "dry_run": dry_run,
        "owner": owner.email,
        "created": stats["created"],
        "updated": stats["updated"],
        "reused": stats["reused"],
        "sample_recommendation": (
            f"{recs[0]['member'].name} (score={recs[0]['score']})"
            if recs
            else "None"
        ),
    }


def main():
    parser = argparse.ArgumentParser(
        description="Idempotently seed 5 realistic Agile projects into SprintIQ without altering unrelated records."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview all created/updated/reused records without modifying the database.",
    )
    parser.add_argument(
        "--yes",
        "-y",
        action="store_true",
        help="Skip interactive confirmation prompt.",
    )
    args = parser.parse_args()

    app = create_app()
    with app.app_context():
        db_uri = app.config.get("SQLALCHEMY_DATABASE_URI", "")
        print(f"Database URI: {db_uri}")
        if args.dry_run:
            print("[MODE] DRY-RUN — All database writes will be rolled back.")
        elif not args.yes:
            reply = input("Proceed with seeding 5 Agile projects into SprintIQ? [y/N]: ").strip().lower()
            if reply not in {"y", "yes"}:
                print("Aborted. No changes were made.")
                return

        summary = seed_portfolio_environment(dry_run=args.dry_run)

        print(f"\nResolved Project Owner: {summary['owner']}")
        print(f"Allocation Engine Check (Sprint 2 QA Task): {summary['sample_recommendation']}")
        print(f"\nCreated records ({len(summary['created'])}):")
        for line in summary["created"]:
            print(f"  + {line}")
        print(f"\nUpdated legacy seeded records ({len(summary['updated'])}):")
        for line in summary["updated"]:
            print(f"  ~ {line}")
        print(f"\nReused existing records ({len(summary['reused'])}):")
        for line in summary["reused"]:
            print(f"  = {line}")

        if args.dry_run:
            print("\n[DRY-RUN COMPLETE] Rolled back cleanly; database was NOT modified.")
        else:
            print("\n[SEED COMPLETE] Five-project Agile portfolio committed successfully.")


if __name__ == "__main__":
    main()

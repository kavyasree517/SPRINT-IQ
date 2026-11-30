# SprintIQ
## Intelligent Agile Sprint Planning, Workload Balancing & Performance Analytics Platform

SprintIQ is a Flask-based Agile project management platform designed to improve sprint planning, optimize team workload distribution, identify project risks, and support data-driven project management decisions.

Unlike conventional task management systems, SprintIQ combines rule-based workload allocation, what-if simulation, sprint risk monitoring, and performance analytics in one integrated application.

---

## 1. Project Overview

Agile teams frequently encounter problems such as:
- Uneven workload distribution among developers.
- Sprint commitments exceeding available team capacity.
- Skill mismatches during task allocation.
- Unexpected developer absence and changing requirements.
- Difficulty identifying sprint risks before deadlines.
- Limited visibility into sprint performance.

SprintIQ addresses these problems through an integrated platform that helps project managers plan, evaluate, monitor, and improve sprint execution.

## 2. Core Modules

### Module 1 — Agile Project & Backlog Management

Provides the foundation for managing Agile projects and sprint activities.

Features:
- Project creation and management.
- Product backlog management.
- Sprint creation and planning.
- Task creation, editing and assignment.
- Kanban task management.
- To Do, In Progress and Done workflows.
- Task priority and estimated effort tracking.
- Project and sprint-level organization.

### Module 2 — Intelligent Sprint Planning & Workload Balancing

Uses explainable rule-based algorithms to recommend suitable developers for tasks.

**Workload allocation scoring**

```text
Allocation Score =
    0.40 × Skill Match
  + 0.30 × Capacity Score
  + 0.20 × Availability Score
  + 0.10 × Priority Suitability
```

The allocation engine considers:
- Required technical skills.
- Available sprint capacity.
- Existing workload.
- Developer availability.
- Task priority.
- Projected utilization.

Managers can review recommendations, approve or reject them, and explicitly perform manual overrides.

**What-if Simulation Engine**

Allows managers to evaluate hypothetical sprint changes before applying them to live project data.

Six supported simulation scenarios:

1. Member Absence — simulate developer unavailability.
2. Scope Creep — increase task effort estimates.
3. Task Reassignment — evaluate alternative task assignments.
4. Deadline Compression — simulate earlier deadlines.
5. Skill Bottleneck / Cross-Skilling — evaluate changes in team skills.
6. Capacity Tuning / Overtime — simulate increased working capacity.

Simulation previews provide before-and-after comparisons of capacity, workload utilization and risk indicators.

Changes are applied to live records only through explicit approval.

### Module 3 — Sprint Performance Analytics & Reporting

Provides project managers with visibility into sprint execution and team performance.

Features:
- Deadline Adherence Rate.
- Workload Balance Percentage.
- Sprint Planning Efficiency.
- Sprint Completion Rate.
- Task execution and health summaries.
- Team workload and utilization visualizations.
- Sprint-wise performance reports.
- CSV report export.
- PDF report export.

### Additional Module — Sprint Risk Monitoring

The Risk Monitor identifies potential sprint problems using configurable rule-based checks.

Risk categories include:
- Deadline risks.
- Workload and capacity risks.
- Sprint completion risks.
- Task assignment and skill suitability risks.

Risk dashboard features:
- Severity classification.
- Project and sprint filtering.
- Category filtering.
- Risk descriptions and recommendations.
- Task allocation and editing navigation.

### Role-Based Access Control (RBAC)

SprintIQ supports three user roles:

| Role | Permissions |
|---|---|
| Administrator | Workspace-wide management and administration |
| Project Manager | Management of owned projects and their sprint workflows |
| Team Member | Personal task and workload access with restricted management permissions |

Backend authorization checks protect management routes and state-changing operations.

---

## 3. Technology Stack

| Component | Technology |
|---|---|
| Backend | Python, Flask |
| Frontend | HTML5, CSS3, JavaScript |
| UI Framework | Bootstrap 5 |
| Database | SQLite |
| ORM | Flask-SQLAlchemy |
| Authentication | Flask session-based authentication |
| Security | Password hashing, CSRF protection, RBAC |
| Visualization | Chart.js |
| API | RESTful JSON API |
| Testing | Pytest |

## 4. System Architecture

SprintIQ follows a modular Flask application architecture.

```text
                 USER INTERFACE
              HTML / CSS / JavaScript
                       |
                       v
                 FLASK APPLICATION
                       |
          +------------+------------+
          |            |            |
          v            v            v
       Main         Management      API
       Module        Module       Module
          |            |            |
          +------------+------------+
                       |
                       v
              BUSINESS LOGIC LAYER
                       |
       +---------------+---------------+
       |               |               |
       v               v               v
   Allocation       Simulation       Risk &
    Engine            Engine        Analytics
       |               |               |
       +---------------+---------------+
                       |
                       v
              SQLALCHEMY ORM
                       |
                       v
                 SQLITE DATABASE
```

## 5. REST API

SprintIQ includes a session-authenticated JSON REST API for interacting with application resources.

Supported API areas include:
- Users.
- Projects and project memberships.
- Team members.
- Sprints.
- Tasks.
- Allocations.
- Workload.
- Risk monitoring.
- Analytics.

Detailed API documentation:

[API_DOCUMENTATION.md](API_DOCUMENTATION.md)

Mutating requests require CSRF protection using the token obtained from `GET /api/csrf-token` and supplied through the `X-CSRFToken` header.

Public registration grants only the Team Member role. Administrative role changes require authorized access.

## 6. Database Design

The application uses SQLite with Flask-SQLAlchemy.

Principal database entities:

- Users
- Projects
- Sprints
- Tasks
- Task Assignments
- Team Members
- Project Memberships
- Allocation Rejections
- Audit Logs

The database supports backlog tasks without sprint assignments and maintains project, sprint and task relationships.

Additive schema upgrades preserve existing records.

## 7. Installation and Setup

### Prerequisites

- Python 3.12 recommended.
- Git.
- Windows, Linux or macOS.

### Clone the repository

```bash
git clone https://github.com/kavyasree517/SPRINT-IQ.git
cd SPRINT-IQ
```

### Create a virtual environment

Windows PowerShell:

```powershell
python -m venv .venv
```

### Activate the environment

```powershell
.\.venv\Scripts\Activate.ps1
```

### Install dependencies

```powershell
pip install -r requirements.txt
```

### Run the application

```powershell
python run.py
```

Open:

http://127.0.0.1:5000

The application creates its required database tables and applies supported additive SQLite upgrades during initialization.

### Run automated tests

```powershell
python -m pytest
```

Latest verified regression result:

**113 passed, 0 failed.**

## 8. Security and Authorization

SprintIQ implements:
- Hashed user passwords.
- Session-based authentication.
- CSRF protection.
- Role-based authorization.
- Project ownership checks.
- Restricted administrative endpoints.
- Authorization checks for task assignment and sprint management.
- Audit logging.

Project Managers are restricted to projects they own, while Team Members cannot access protected management operations.

## 9. Testing and Validation

The project has undergone automated and manual verification.

| Test Area | Result |
|---|---|
| Authentication | Verified |
| Project and backlog management | Verified |
| Sprint planning | Verified |
| Task and Kanban management | Verified |
| Allocation engine | Verified |
| Allocation selection persistence | Verified |
| Six simulation scenarios | Executed |
| Risk monitoring | Verified |
| Analytics dashboard | Verified |
| CSV and PDF exports | Verified |
| Role-based authorization | Verified |
| Database integrity | Passed |

**Automated regression testing: 113/113 passed.**

Database integrity verification:
- SQLite integrity check: `ok`.
- Foreign key violations: 0.
- Orphaned records: 0.
- Duplicate records in audited unique/composite relationships: 0.

## 10. Project Structure

```text
SprintIQ/
│
├── app/
│   ├── __init__.py
│   ├── models.py
│   ├── api/
│   ├── auth/
│   ├── main/
│   ├── management/
│   ├── templates/
│   └── static/
│
├── tests/
├── config.py
├── run.py
├── requirements.txt
├── pytest.ini
├── API_DOCUMENTATION.md
└── README.md
```

## 11. Future Enhancements

Potential future improvements include:
- Machine-learning-assisted sprint forecasting.
- Predictive workload optimization.
- Integration with GitHub and other development platforms.
- Real-time team collaboration.
- Advanced sprint performance forecasting.
- Extended project reporting and visualization.

These are proposed enhancements, not claims about currently implemented functionality.

## 12. License

This project is distributed under the MIT License.

---

**SprintIQ — Plan Smarter. Balance Better. Deliver Predictably.**
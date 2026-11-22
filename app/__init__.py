from flask import Flask, jsonify, render_template, request
from flask_login import LoginManager
from flask_sqlalchemy import SQLAlchemy
from flask_wtf.csrf import CSRFError, CSRFProtect
from werkzeug.exceptions import HTTPException
from sqlalchemy import event, inspect

# Initialize extensions
db = SQLAlchemy()
csrf = CSRFProtect()
login_manager = LoginManager()
login_manager.login_view = "auth.login"
login_manager.login_message = "Please sign in to access this page."
login_manager.login_message_category = "warning"


@login_manager.user_loader
def load_user(user_id):
    from .models import User

    try:
        user = db.session.get(User, int(user_id))
        if user and not getattr(user, "is_active", True):
            return None
        return user
    except (TypeError, ValueError):
        return None


def _enable_sqlite_foreign_keys(connection, _record):
    connection.execute("PRAGMA foreign_keys=ON")


def _upgrade_legacy_users_table():
    inspector = inspect(db.engine)
    if db.engine.dialect.name != "sqlite" or "users" not in inspector.get_table_names():
        return

    columns = {column["name"] for column in inspector.get_columns("users")}
    with db.engine.begin() as connection:
        if "role" not in columns:
            connection.exec_driver_sql(
                "ALTER TABLE users ADD COLUMN role VARCHAR(32) "
                "NOT NULL DEFAULT 'team_member'"
            )
        if "created_at" not in columns:
            connection.exec_driver_sql(
                "ALTER TABLE users ADD COLUMN created_at DATETIME NOT NULL "
                "DEFAULT '1970-01-01 00:00:00'"
            )
        connection.exec_driver_sql(
            "UPDATE users SET role = 'team_member' WHERE role IS NULL"
        )
        connection.exec_driver_sql(
            "UPDATE users SET created_at = CURRENT_TIMESTAMP WHERE created_at IS NULL"
        )


def _upgrade_phase3_schema():
    inspector = inspect(db.engine)
    if db.engine.dialect.name != "sqlite":
        return

    tables = set(inspector.get_table_names())
    with db.engine.begin() as connection:
        if "projects" in tables:
            project_columns = {
                column["name"] for column in inspector.get_columns("projects")
            }
            if "owner_id" not in project_columns:
                connection.exec_driver_sql(
                    "ALTER TABLE projects ADD COLUMN owner_id INTEGER "
                    "REFERENCES users(id) ON DELETE SET NULL"
                )
            if "ix_projects_owner_id" not in {
                index["name"] for index in inspector.get_indexes("projects")
            }:
                connection.exec_driver_sql(
                    "CREATE INDEX ix_projects_owner_id ON projects (owner_id)"
                )

        if "team_members" in tables:
            member_columns = {
                column["name"] for column in inspector.get_columns("team_members")
            }
            if "email" not in member_columns:
                connection.exec_driver_sql(
                    "ALTER TABLE team_members ADD COLUMN email VARCHAR(120)"
                )
            unique_email_exists = any(
                constraint.get("column_names") == ["email"]
                for constraint in inspector.get_unique_constraints("team_members")
            ) or any(
                index.get("unique")
                and index.get("column_names") == ["email"]
                for index in inspector.get_indexes("team_members")
            )
            if not unique_email_exists:
                connection.exec_driver_sql(
                    "CREATE UNIQUE INDEX uq_team_members_email "
                    "ON team_members (email)"
                )


def _upgrade_phase4_schema():
    inspector = inspect(db.engine)
    if db.engine.dialect.name != "sqlite" or "tasks" not in inspector.get_table_names():
        return

    columns = {column["name"] for column in inspector.get_columns("tasks")}
    if "required_skills" not in columns:
        with db.engine.begin() as connection:
            connection.exec_driver_sql(
                "ALTER TABLE tasks ADD COLUMN required_skills TEXT "
                "NOT NULL DEFAULT ''"
            )


def _upgrade_phase7_schema():
    inspector = inspect(db.engine)
    if "tasks" not in inspector.get_table_names():
        return

    columns = {column["name"] for column in inspector.get_columns("tasks")}
    if "actual_hours" not in columns:
        with db.engine.begin() as connection:
            connection.exec_driver_sql(
                "ALTER TABLE tasks ADD COLUMN actual_hours FLOAT NOT NULL DEFAULT 0"
            )


def _upgrade_rbac_schema():
    inspector = inspect(db.engine)
    if "users" not in inspector.get_table_names():
        return

    columns = {column["name"] for column in inspector.get_columns("users")}
    with db.engine.begin() as connection:
        if "is_active" not in columns:
            connection.exec_driver_sql(
                "ALTER TABLE users ADD COLUMN is_active BOOLEAN NOT NULL DEFAULT 1"
            )
        if "last_login_at" not in columns:
            connection.exec_driver_sql(
                "ALTER TABLE users ADD COLUMN last_login_at DATETIME"
            )
        connection.exec_driver_sql(
            "UPDATE users SET is_active = 1 WHERE is_active IS NULL"
        )


def _upgrade_phase_a_schema():
    inspector = inspect(db.engine)
    if "tasks" not in inspector.get_table_names():
        return

    cols = {c["name"]: c for c in inspector.get_columns("tasks")}
    has_project_id = "project_id" in cols
    sprint_is_nullable = cols.get("sprint_id", {}).get("nullable", True)

    if not has_project_id or not sprint_is_nullable:
        if db.engine.dialect.name == "sqlite":
            with db.engine.begin() as connection:
                connection.exec_driver_sql("PRAGMA foreign_keys=OFF;")
                connection.exec_driver_sql("""
                    CREATE TABLE IF NOT EXISTS tasks_new (
                        id INTEGER PRIMARY KEY,
                        project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE,
                        sprint_id INTEGER REFERENCES sprints(id) ON DELETE CASCADE,
                        title VARCHAR(200) NOT NULL,
                        description TEXT,
                        required_skills TEXT NOT NULL DEFAULT '',
                        priority VARCHAR(32) NOT NULL DEFAULT 'medium',
                        estimated_hours FLOAT NOT NULL DEFAULT 0,
                        actual_hours FLOAT NOT NULL DEFAULT 0,
                        status VARCHAR(32) NOT NULL DEFAULT 'todo',
                        due_date DATE,
                        CONSTRAINT ck_tasks_estimated_hours CHECK (estimated_hours >= 0),
                        CONSTRAINT ck_tasks_actual_hours CHECK (actual_hours >= 0)
                    );
                """)
                if has_project_id:
                    connection.exec_driver_sql("""
                        INSERT INTO tasks_new (id, project_id, sprint_id, title, description, required_skills, priority, estimated_hours, actual_hours, status, due_date)
                        SELECT id, project_id, sprint_id, title, description, COALESCE(required_skills, ''), COALESCE(priority, 'medium'), COALESCE(estimated_hours, 0), COALESCE(actual_hours, 0), COALESCE(status, 'todo'), due_date
                        FROM tasks;
                    """)
                else:
                    connection.exec_driver_sql("""
                        INSERT INTO tasks_new (id, project_id, sprint_id, title, description, required_skills, priority, estimated_hours, actual_hours, status, due_date)
                        SELECT id, (SELECT project_id FROM sprints WHERE sprints.id = tasks.sprint_id), sprint_id, title, description, COALESCE(required_skills, ''), COALESCE(priority, 'medium'), COALESCE(estimated_hours, 0), COALESCE(actual_hours, 0), COALESCE(status, 'todo'), due_date
                        FROM tasks;
                    """)
                connection.exec_driver_sql("DROP TABLE tasks;")
                connection.exec_driver_sql("ALTER TABLE tasks_new RENAME TO tasks;")
                connection.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_tasks_project_id ON tasks (project_id);")
                connection.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_tasks_sprint_id ON tasks (sprint_id);")
                connection.exec_driver_sql("PRAGMA foreign_keys=ON;")
        else:
            with db.engine.begin() as connection:
                if not has_project_id:
                    connection.exec_driver_sql("ALTER TABLE tasks ADD COLUMN project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE")
                    connection.exec_driver_sql("UPDATE tasks SET project_id = (SELECT project_id FROM sprints WHERE sprints.id = tasks.sprint_id) WHERE project_id IS NULL AND sprint_id IS NOT NULL")


def create_app(test_config=None):
    """Application factory.

    Returns:
        Flask: Configured Flask app instance.
    """
    app = Flask(__name__, instance_relative_config=False)
    app.config.from_object('config.Config')
    if test_config:
        app.config.update(test_config)

    # Initialise extensions
    db.init_app(app)
    csrf.init_app(app)
    login_manager.init_app(app)

    # Register blueprints
    from .main import main_bp
    from .auth import auth_bp
    from .management import management_bp
    from .api import api_bp
    from .admin import admin_bp
    from . import models

    app.register_blueprint(main_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(management_bp)
    app.register_blueprint(api_bp)
    app.register_blueprint(admin_bp)

    @app.errorhandler(HTTPException)
    def handle_http_error(error):
        if request.path.startswith("/api/"):
            return jsonify(
                {
                    "error": {
                        "code": error.name.lower().replace(" ", "_"),
                        "message": error.description,
                    }
                }
            ), error.code
        template_name = f"errors/{error.code}.html"
        try:
            return render_template(template_name, error=error), error.code
        except Exception:
            return render_template("errors/error.html", error=error), error.code

    @app.errorhandler(CSRFError)
    def handle_csrf_error(error):
        if request.path.startswith("/api/"):
            return jsonify(
                {
                    "error": {
                        "code": "csrf_error",
                        "message": "A valid CSRF token is required.",
                    }
                }
            ), 400
        return (
            render_template(
                "errors/400.html",
                error=error,
                error_message="A valid CSRF token is required.",
            ),
            400,
        )

    @app.errorhandler(Exception)
    def handle_unexpected_error(error):
        if request.path.startswith("/api/"):
            app.logger.exception("Unhandled API error")
            return jsonify(
                {
                    "error": {
                        "code": "internal_server_error",
                        "message": "An unexpected error occurred.",
                    }
                }
            ), 500
        app.logger.exception("Unhandled application error")
        if app.config.get("TESTING") or app.config.get("DEBUG"):
            raise error
        return render_template("errors/500.html", error=error), 500

    with app.app_context():
        if db.engine.dialect.name == "sqlite":
            event.listen(db.engine, "connect", _enable_sqlite_foreign_keys)
        db.create_all()
        _upgrade_legacy_users_table()
        _upgrade_phase3_schema()
        _upgrade_phase4_schema()
        _upgrade_phase7_schema()
        _upgrade_rbac_schema()
        _upgrade_phase_a_schema()

    return app

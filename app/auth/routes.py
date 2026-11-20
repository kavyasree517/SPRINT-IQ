from datetime import datetime, timezone
from functools import wraps

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import login_user, logout_user, login_required, current_user
from .forms import LoginForm, RegistrationForm
from .rbac import roles_required, get_client_ip
from ..models import User, AuditLog, db
from sqlalchemy.exc import IntegrityError

auth_bp = Blueprint('auth', __name__, url_prefix='/auth')

@auth_bp.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('main.dashboard'))
    form = LoginForm()
    if form.validate_on_submit():
        user = User.query.filter_by(email=form.email.data).first()
        if user and user.check_password(form.password.data):
            if not getattr(user, "is_active", True):
                flash("Your account has been deactivated. Please contact an administrator.", "danger")
                AuditLog.log("login_blocked_inactive", "User", user.id, user=user, ip_address=get_client_ip())
                return render_template('auth/login.html', form=form)

            user.last_login_at = datetime.now(timezone.utc)
            db.session.commit()

            login_user(user, remember=form.remember_me.data)
            AuditLog.log("user_login", "User", user.id, user=user, ip_address=get_client_ip())
            flash('Logged in successfully.', 'success')
            next_page = request.args.get('next', '')
            if next_page.startswith('/') and not next_page.startswith('//') and '\\' not in next_page:
                return redirect(next_page)
            return redirect(url_for('main.dashboard'))
        else:
            AuditLog.log("login_failed", "User", details=f"Attempted email: {form.email.data}", ip_address=get_client_ip())
            flash('Invalid email or password.', 'danger')
    return render_template('auth/login.html', form=form)

@auth_bp.route('/register', methods=['GET', 'POST'])
def register():
    if current_user.is_authenticated:
        return redirect(url_for('main.dashboard'))
    form = RegistrationForm()
    if form.validate_on_submit():
        user = User(username=form.username.data, email=form.email.data)
        user.set_password(form.password.data)
        db.session.add(user)
        try:
            db.session.commit()
            AuditLog.log("user_registered", "User", user.id, user=user, ip_address=get_client_ip())
        except IntegrityError:
            db.session.rollback()
            flash('That username or email is already registered.', 'danger')
            return render_template('auth/register.html', form=form)
        flash('Registration successful. Please log in.', 'success')
        return redirect(url_for('auth.login'))
    return render_template('auth/register.html', form=form)

@auth_bp.route('/logout', methods=['POST'])
@login_required
def logout():
    user_id = current_user.id
    username = current_user.username
    AuditLog.log("user_logout", "User", user_id, user=current_user, ip_address=get_client_ip())
    logout_user()
    flash('You have been logged out.', 'info')
    return redirect(url_for('auth.login'))


@auth_bp.route('/admin')
@roles_required('administrator')
def admin_access():
    return render_template('auth/admin.html')

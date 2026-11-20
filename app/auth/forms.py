from flask_wtf import FlaskForm
from wtforms import StringField, PasswordField, BooleanField, SubmitField, SelectField
from wtforms.validators import DataRequired, Email, EqualTo, Length, ValidationError, Optional
from ..models import User

class LoginForm(FlaskForm):
    role = SelectField(
        'Select Role',
        choices=[
            ('', '-- Keep Existing Role / Auto-Detect --'),
            ('administrator', '👑 Administrator (Full System Control)'),
            ('project_manager', '📋 Project Manager (Projects, Sprints, Allocation)'),
            ('team_member', '💻 Team Member (Tasks, Kanban, Personal Workload)'),
        ],
        default='',
        validators=[Optional()],
    )
    email = StringField('Email', filters=[lambda value: value.strip().lower() if value else value], validators=[DataRequired(), Email()])
    password = PasswordField('Password', validators=[DataRequired()])
    remember_me = BooleanField('Remember Me')
    submit = SubmitField('Sign In')

class RegistrationForm(FlaskForm):
    username = StringField('Username', filters=[lambda value: value.strip() if value else value], validators=[DataRequired(), Length(min=2, max=64)])
    email = StringField('Email', filters=[lambda value: value.strip().lower() if value else value], validators=[DataRequired(), Email()])
    password = PasswordField('Password', validators=[DataRequired(), Length(min=6)])
    password2 = PasswordField('Repeat Password', validators=[DataRequired(), EqualTo('password')])
    submit = SubmitField('Register')

    def validate_username(self, username):
        user = User.query.filter_by(username=username.data).first()
        if user:
            raise ValidationError('Please use a different username.')

    def validate_email(self, email):
        user = User.query.filter_by(email=email.data).first()
        if user:
            raise ValidationError('Please use a different email address.')

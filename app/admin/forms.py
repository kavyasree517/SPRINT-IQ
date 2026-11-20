from flask_wtf import FlaskForm
from wtforms import BooleanField, PasswordField, SelectField, StringField, SubmitField
from wtforms.validators import DataRequired, Email, EqualTo, Length, ValidationError
from ..models import User

ROLE_CHOICES = [
    ("administrator", "Administrator"),
    ("project_manager", "Project Manager"),
    ("team_member", "Team Member"),
]


class UserCreateForm(FlaskForm):
    username = StringField(
        "Username",
        filters=[lambda v: v.strip() if v else v],
        validators=[DataRequired(), Length(min=2, max=64)],
    )
    email = StringField(
        "Email",
        filters=[lambda v: v.strip().lower() if v else v],
        validators=[DataRequired(), Email()],
    )
    password = PasswordField(
        "Password", validators=[DataRequired(), Length(min=6)]
    )
    role = SelectField("Global Role", choices=ROLE_CHOICES, default="team_member")
    is_active = BooleanField("Active Account", default=True)
    submit = SubmitField("Create User")

    def validate_username(self, username):
        if User.query.filter_by(username=username.data).first():
            raise ValidationError("This username is already taken.")

    def validate_email(self, email):
        if User.query.filter_by(email=email.data).first():
            raise ValidationError("This email is already registered.")


class UserEditForm(FlaskForm):
    username = StringField(
        "Username",
        filters=[lambda v: v.strip() if v else v],
        validators=[DataRequired(), Length(min=2, max=64)],
    )
    email = StringField(
        "Email",
        filters=[lambda v: v.strip().lower() if v else v],
        validators=[DataRequired(), Email()],
    )
    role = SelectField("Global Role", choices=ROLE_CHOICES)
    is_active = BooleanField("Active Account")
    submit = SubmitField("Save Changes")

    def __init__(self, original_user=None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.original_user = original_user

    def validate_username(self, username):
        if self.original_user and username.data == self.original_user.username:
            return
        if User.query.filter_by(username=username.data).first():
            raise ValidationError("This username is already taken.")

    def validate_email(self, email):
        if self.original_user and email.data == self.original_user.email:
            return
        if User.query.filter_by(email=email.data).first():
            raise ValidationError("This email is already registered.")


class AdminPasswordResetForm(FlaskForm):
    new_password = PasswordField(
        "New Password", validators=[DataRequired(), Length(min=6)]
    )
    confirm_password = PasswordField(
        "Confirm New Password",
        validators=[
            DataRequired(),
            EqualTo("new_password", message="Passwords must match."),
        ],
    )
    submit = SubmitField("Reset Password")

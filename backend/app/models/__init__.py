"""SQLAlchemy persistence models registered for Alembic metadata discovery."""

from app.models.account_action_token import AccountActionToken
from app.models.admin_session import AdminSession
from app.models.enums import RelationStatus, RoleCode
from app.models.homework import Homework, HomeworkAttachment, HomeworkReview, HomeworkSubmission
from app.models.lesson import Lesson, LessonParticipant
from app.models.mfa import MfaBackupCode, MfaChallenge, UserTotp
from app.models.profile import Profile
from app.models.refresh_session import RefreshSession
from app.models.role_profiles import StudentProfile, TeacherProfile
from app.models.teacher_invitation import TeacherInvitation
from app.models.teacher_student_relation import TeacherStudentRelation
from app.models.user import User

__all__ = [
    "AccountActionToken",
    "AdminSession",
    "Lesson",
    "LessonParticipant",
    "Homework",
    "HomeworkAttachment",
    "HomeworkReview",
    "HomeworkSubmission",
    "MfaBackupCode",
    "MfaChallenge",
    "UserTotp",
    "Profile",
    "RefreshSession",
    "RelationStatus",
    "RoleCode",
    "StudentProfile",
    "TeacherInvitation",
    "TeacherStudentRelation",
    "TeacherProfile",
    "User",
]

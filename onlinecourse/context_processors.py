from django.contrib.auth import get_user_model
from django.db.models import Count, Q

from onlinecourse.models import Category, Course, Notification


def get_role(user):
    if not user.is_authenticated:
        return 'student'

    User = get_user_model()
    role = getattr(user, 'role', None)

    if user.is_superuser or role == User.Roles.ADMIN:
        return 'admin'
    if role == User.Roles.TEACHER:
        return 'teacher'
    return 'student'


NAV_PREFIXES = (
    ('courses', ('course_',)),
    ('categories', ('category_',)),
    ('modules', ('module_',)),
    ('lessons', ('lesson_',)),
    ('quizzes', ('quiz_', 'question_', 'attempt_', 'my_attempts')),
    ('assignments', ('assignment_', 'submission_', 'my_assignments')),
    ('enrollments', ('my_enrollments', 'enrollment_')),
    ('progress', ('my_progress',)),
    ('reviews', ('review_', 'my_reviews')),
    ('certificates', ('certificate_', 'my_certificates')),
    ('payments', ('payment_', 'order_', 'my_payments')),
)


def get_nav_active(request):
    match = getattr(request, 'resolver_match', None)
    name = match.url_name if match and match.url_name else ''
    for key, prefixes in NAV_PREFIXES:
        if name.startswith(prefixes):
            return key
    return ''


def sidebar_context(request):
    published = Q(courses__status=Course.Status.PUBLISHED)
    User = get_user_model()

    return {
        'user_role': get_role(request.user),
        'nav_active': get_nav_active(request),

        'sidebar_categories': (
            Category.objects
            .annotate(courses_count=Count('courses', filter=published, distinct=True))
            .order_by('name')
        ),

        'sidebar_authors': (
            User.objects
            .annotate(course_count=Count('courses', filter=published, distinct=True))
            .filter(course_count__gt=0)
            .order_by('first_name', 'last_name')
        ),

        'sidebar_courses': (
            Course.objects
            .filter(status=Course.Status.PUBLISHED)
            .order_by('course_name')
        ),
    }


def notifications_context(request):
    user = getattr(request, 'user', None)
    if user is None or not user.is_authenticated:
        return {}
    return {'unread_notifications': Notification.objects.filter(user=user, is_read=False).count()}

# from django.contrib.auth import get_user_model
# from django.db.models import Count, Q
#
# from onlinecourse.models import Category, Course
#
#
# def get_role(user):
#
#     if not user.is_authenticated:
#         return 'student'
#
#     User = get_user_model()
#     role = getattr(user, 'role', None)
#
#     if user.is_superuser or role == User.Roles.ADMIN:
#         return 'admin'
#     if role == User.Roles.TEACHER:
#         return 'teacher'
#     return 'student'
#
#
# def sidebar_context(request):
#
#     published = Q(courses__status=Course.Status.PUBLISHED)
#     User = get_user_model()
#
#     return {
#         'user_role': get_role(request.user),
#
#         'sidebar_categories': (
#             Category.objects
#             .annotate(courses_count=Count('courses', filter=published, distinct=True))
#             .order_by('name')
#         ),
#
#         'sidebar_authors': (
#             User.objects
#             .annotate(course_count=Count('courses', filter=published, distinct=True))
#             .filter(course_count__gt=0)
#             .order_by('first_name', 'last_name')
#         ),
#
#         'sidebar_courses': (
#             Course.objects
#             .filter(status=Course.Status.PUBLISHED)
#             .order_by('course_name')
#         ),
#     }

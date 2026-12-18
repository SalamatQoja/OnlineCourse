import json
import re

import markdown
from django.core.paginator import Paginator
from django.db import transaction, IntegrityError
from django.db.models import Avg, Sum
from django.http import HttpResponseNotFound, Http404, FileResponse, HttpResponseBadRequest

from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.csrf import csrf_exempt
from pip._internal.utils import logging
from redis.http.http_client import HttpResponse

from onlinecourse.forms import CourseForm, CategoryForm, ModuleForm, LessonForm, LessonContentForm, QuestionForm, \
    AnswerOptionFormSet, GradeForm, SubmissionForm, AssignmentForm, ReviewForm, TeacherReplyForm, CertificateForm, \
    OrderCreateForm, PromoCodeForm, NoticeForm
from onlinecourse.models import *
from django.db.models import Count, Q, Prefetch

from django.contrib.auth.decorators import login_required
from django.shortcuts import render, get_object_or_404, redirect
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from users.decorators import role_required
from django.views.decorators.http import require_http_methods
from users.models import User
from .context_processors import get_role
from .models import Course, Quiz, Question, Assignment
from .notification_services import read_confirm_token, send_manual, unread_count
from .payment_providers import get_provider, ProviderUnavailable, SignatureError, enabled_codes, WebhookEvent
from .payment_services import PurchaseError, course_price, create_order, start_payment, apply_event, \
    complete_free_order, get_pending_order
from .promo_services import too_many_attempts, PromoError, check_promo, calc_discount, find_promo, \
    register_failed_attempt
from .quiz_services import (
    AttemptNotAllowed, attempts_left, attempts_used, close_if_overdue,
    finish_attempt, start_attempt,
)

from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_POST

from onlinecourse.certificate_services import issue_certificate, regenerate_certificate

IN_PROGRESS = QuizAttempt.Status.IN_PROGRESS


def index(request):
    return render(request, "onlinecourse/index.html", {"title": "Главная"})


def render_by_role(request, page, context):
    role = get_role(request.user)
    context = {**context, 'role': role}
    return render(request, [
        f'onlinecourse/{role}/{page}.html',
        f'onlinecourse/includes/{page}.html',

    ], context)


@login_required
@role_required(User.Roles.TEACHER)
def category_create(request):
    category_create = Category.objects

    if request.method == 'POST':
        form = CategoryForm(request.POST)
        if form.is_valid():
            category = form.save()
            messages.success(request, f'Категория «{category.name}» создана')
            return redirect('onlinecourse:category_list')
    else:
        form = CategoryForm()

    return render(request, "onlinecourse/teacher/category_form.html", {
        'form': form,
        'category_create': category_create,
        'title': 'Создание категорий',
        'is_edit': False,
    })


@login_required
@role_required(User.Roles.TEACHER)
def category_update(request, slug):
    category = get_object_or_404(Category, slug=slug, author=request.user)

    if request.method == 'POST':
        form = CategoryForm(request.POST, instance=category)
        if form.is_valid():
            form.save()
            messages.success(request, f'Категория «{category.name}» обновлена')
            return redirect('onlinecourse:category_list')

    else:
        form = CategoryForm(instance=category)

    return render(request, "onlinecourse/teacher/category_form.html", {
        'form': form,
        'title': f'Редактирование: {category.name}',
        'is_edit': True,
        'category': category,
    })


def category_list(request):
    published = Q(courses__status=Course.Status.PUBLISHED)
    children_qs = Category.objects.annotate(
        cc=Count('courses', filter=published, distinct=True)
    )
    categories = (
        Category.objects
        .filter(parent__isnull=True)
        .prefetch_related(Prefetch('children', queryset=children_qs))
        .annotate(courses_count=Count('courses', filter=published, distinct=True))
    )

    return render_by_role(request, 'category_list', {
        'categories': categories,
        'title': 'Категории курсов',
    })


@login_required
def category_detail(request, slug):
    # category = get_object_or_404(Category, slug=slug)
    category = get_object_or_404(
        Category.objects.prefetch_related('children'),
        slug=slug,
    )
    courses = (
        category.courses
        .filter(status=Course.Status.PUBLISHED)
        .order_by('course_name')
    )
    return render_by_role(request, 'category_detail', {
        "category": category,
        "courses": courses,

        # "courses_count": courses_count== bul kerek emes potomushta shablonda
        # {{ category.courses.count }} или {{ courses|length }} bR OTDELNO .count() kerek emes bizde queryset bar ,
        "courses_name": category.name,
    })


@login_required
@role_required(User.Roles.TEACHER)
def category_delete(request, slug):
    category = get_object_or_404(Category, slug=slug, author=request.user)
    if request.method == 'POST':
        category_name = category.name
        category_name.delete()
        messages.success(request, f" Категорий{category_name}: Удален")
        return redirect('onlinecourse:category_list')


@login_required
@role_required(User.Roles.TEACHER)
def course_create(request):
    course = Course.objects.filter(author=request.user)
    if request.method == 'POST':
        form = CourseForm(request.POST, request.FILES)
        if form.is_valid():
            course = form.save(commit=False)
            course.author = request.user
            course.save()
            form.save_m2m()
            messages.success(request, f"Курс{course.course_name} создан")
            return redirect('onlinecourse:course_list')

    else:
        form = CourseForm()

    return render(request, "onlinecourse/teacher/course_form.html", {
        'form': form,
        'course': course,
        'title': 'Создание курса',
        'is_edit': False,
    })


@login_required
def course_detail(request, slug):
    course = get_object_or_404(Course, slug=slug)

    if course.status != Course.Status.PUBLISHED:
        if not request.user.is_authenticated:
            raise Http404
        if request.user != course.author and request.user.role != User.Roles.ADMIN:
            raise Http404

    course = (
        Course.objects
        .prefetch_related('modules', 'categories')
        .select_related('author')
        .get(slug=slug)
    )

    similar_courses = (
        Course.objects
        .filter(categories__in=course.categories.all(),
                status=Course.Status.PUBLISHED
                )
        .exclude(id=course.id)
        .select_related('author')
        .prefetch_related('categories')
        .distinct()
        .order_by('-created')[:5]
    )

    return render_by_role(request, 'course_detail', {
        "course": course,
        "similar_courses": similar_courses,
        "courses_name": course.course_name,
    })


def course_list(request):
    role = get_role(request.user)
    courses = (
        Course.objects
        .select_related('author')
        .prefetch_related('categories')
    )

    if role == 'admin':
        pass  # администратор видит всё
    elif role == 'teacher':
        courses = courses.filter(Q(status=Course.Status.PUBLISHED) | Q(author=request.user))
    else:
        courses = courses.filter(status=Course.Status.PUBLISHED)

    enrolled_ids = set()
    if request.user.is_authenticated and request.user.role == User.Roles.STUDENT:
        enrolled_ids = set(
            Enrollment.objects
            .filter(student=request.user)
            .values_list('course_id', flat=True)
        )

    return render_by_role(request, 'course_list', {
        'courses': courses.order_by('-created'),
        'enrolled_ids': enrolled_ids,
        'title': 'Все курсы',
    })


@login_required
@role_required(User.Roles.TEACHER)
def course_update(request, slug):
    course = get_object_or_404(Course, slug=slug)
    if course.author != request.user:
        raise PermissionDenied('Вы можете редактировать только свои курсы')

    if request.method == 'POST':
        form = CourseForm(request.POST, request.FILES, instance=course)
        if form.is_valid():
            course.save()
            messages.success(request, f'Курс «{course.course_name}» обновлён')
            return redirect('onlinecourse:course_list')
    else:
        form = CourseForm(instance=course)

    return render(request, "onlinecourse/teacher/course_form.html", {
        'form': form,
        'title': f'Редактирование: {course.course_name}',
        'is_edit': True,
        'course': course,
    })


@login_required
@role_required(User.Roles.TEACHER)
def course_delete(request, slug):
    course = get_object_or_404(Course, slug=slug)

    if course.author != request.user:
        raise PermissionDenied('Вы можете удалять только свои курсы')

    if request.method == 'POST':
        name = course.course_name
        course.delete()
        messages.success(request, f"{name} удалён")
        return redirect('onlinecourse:course_list')


@login_required
@role_required(User.Roles.TEACHER)
def module_create(request, course_slug):
    course = get_object_or_404(Course, slug=course_slug, author=request.user)

    if request.method == 'POST':
        form = ModuleForm(request.POST)
        if form.is_valid():
            module = form.save(commit=False)
            module.course = course
            module.save()
            messages.success(request, f"Модуль «{module.name}» добавлен")
            return redirect('onlinecourse:module_list')
    else:
        form = ModuleForm()
    return render(request, "onlinecourse/teacher/module_form.html", {
        'form': form,
        'course': course,
        'title': f"Добавить модуль в{course.course_name}"
    })


@login_required
def module_list(request):
    courses = (
        Course.objects
        .filter(author=request.user)  # ← фильтр по Course, не по Module
        .prefetch_related('modules')
        .order_by('-created')
    )
    return render_by_role(request, 'module_list', {
        'courses': courses,
        'title': 'Модули моих курсов'
    })


@login_required
def module_detail(request, pk):
    module = get_object_or_404(Module.objects.select_related('course__author').prefetch_related('lessons'), pk=pk)
    course = module.course
    is_owner = (request.user == course.author or getattr(request.user, 'role', None) == User.Roles.ADMIN)
    if not is_owner and course.status != Course.Status.PUBLISHED:
        raise Http404

    lessons = module.lessons.all()

    return render_by_role(request, 'module_detail', {
        'module': module,
        'course': course,
        'lessons': lessons,
        'is_owner': is_owner,
        'title': 'Курс модуль'
    })


@login_required
@role_required(User.Roles.TEACHER)
def module_update(request, pk):
    module = get_object_or_404(Module, pk=pk, course__author=request.user)

    if request.method == 'POST':
        form = ModuleForm(request.POST, instance=module)
        if form.is_valid():
            form.save()
            messages.success(request, "Модуль обновлён")
            return redirect('onlinecourse:module_list')
    else:
        form = ModuleForm(instance=module)
    return render(request, "onlinecourse/teacher/module_form.html", {
        'form': form,
        'course': module.course,
        'title': "Редактировать модуль",
    })


@login_required
@role_required(User.Roles.TEACHER)
def module_delete(request, pk):
    module = get_object_or_404(Module, pk=pk, course__author=request.user)

    if request.method == 'POST':
        module.delete()
        messages.success(request, "Модуль удалён")
    return redirect('onlinecourse:module_list')


@login_required
@role_required(User.Roles.TEACHER)
def lesson_create(request, module_pk):
    module = get_object_or_404(Module, pk=module_pk, course__author=request.user)
    if request.method == 'POST':
        form = LessonForm(request.POST)
        if form.is_valid():
            lesson = form.save(commit=False)
            lesson.module = module
            lesson.save()
            messages.success(request, f"Урок «{lesson.name}» добавлен")
            return redirect('onlinecourse:lesson_list')
    else:
        form = LessonForm()
    return render(request, "onlinecourse/teacher/lesson_form.html", {
        'form': form,
        'module': module,
        'course': module.course,
        'title': f"Добавить урок в «{module.name}»",
    })


@login_required
def lesson_list(request):
    courses = Course.objects.filter(author=request.user)
    all_courses = courses.only('id', 'course_name')
    course_id = request.GET.get('course')
    if course_id and course_id.isdigit():
        courses = courses.filter(id=course_id)

    courses = courses.prefetch_related('modules__lessons').order_by('-created')

    return render_by_role(request, 'lesson_list', {
        'courses': courses,
        'all_courses': all_courses,
        'selected_course': course_id or '',
        'title': 'Уроки моих курсов',
    })


@login_required
@role_required(User.Roles.TEACHER)
def lesson_update(request, pk):
    lesson = get_object_or_404(Lesson, pk=pk, module__course__author=request.user)
    if request.method == 'POST':
        form = LessonForm(request.POST, instance=lesson)
        if form.is_valid():
            form.save()
            messages.success(request, f"Урок обновлен")
            return redirect('onlinecourse:lesson_detail', pk=lesson.pk)

    else:
        form = LessonForm(instance=lesson)

    return render_by_role(request, "lesson_form", {  # ← вне if/else
        'form': form,
        'module': lesson.module,  # ← module, а не lesson
        'course': lesson.module.course,
        'title': "Редактировать урок",
        'is_edit': True,
    })


@login_required
def lesson_detail(request, pk):
    lesson = get_object_or_404(Lesson.objects.select_related('module__course__author'), pk=pk, )
    course = lesson.module.course
    is_owner = (request.user == course.author or getattr(request.user, 'role', None) == User.Roles.ADMIN)
    if not is_owner and course.status != Course.Status.PUBLISHED:
        raise Http404

    is_enrolled = Enrollment.objects.filter(
        student=request.user, course=course
    ).exists()
    progress = None
    if is_enrolled:
        progress = LessonProgress.objects.get_or_create(
            student=request.user, lesson=lesson,
            defaults={'status': LessonProgress.Status.IN_PROGRESS},
        )

    content = getattr(lesson, 'content', None)
    if content and content.text_body:
        content.text_html = markdown.markdown(
            content.text_body,
            extensions=['fenced_code', 'tables']
        )

    return render_by_role(request, 'lesson_detail', {
        'lesson': lesson,
        'course': course,
        'module': lesson.module,
        'content': content,
        'progress': progress,
        'is_owner': is_owner,
        'is_enrolled': is_enrolled,
        'prev_lesson': lesson.get_prev_lesson(),
        'next_lesson': lesson.get_next_lesson(),
    })


@login_required
@role_required(User.Roles.TEACHER)
def lesson_delete(request, pk):
    lesson = get_object_or_404(Lesson, pk=pk, module__course__author=request.user)
    course_slug = lesson.module.course.slug
    if request.method == 'POST':
        lesson.delete()
        messages.success(request, 'Урок удален')
    return redirect('onlinecourse:lesson_list')


@login_required
@role_required(User.Roles.TEACHER)
def lesson_content_edit(request, lesson_pk):
    lesson = get_object_or_404(Lesson, pk=lesson_pk, module__course__author=request.user)

    try:
        content = lesson.content
    except LessonContent.DoesNotExist:
        content = None

    if request.method == 'POST':
        form = LessonContentForm(
            request.POST,
            request.FILES,
            instance=content,
        )
        if form.is_valid():
            object = form.save(commit=False)
            if content is None:
                object.lesson = lesson
            object.save()
            messages.success(
                request,
                "Контент сохранён" if content else "Контент добавлен"
            )
            return redirect('onlinecourse:lesson_detail', pk=lesson.pk)
    else:
        form = LessonContentForm(instance=content)

    return render_by_role(request, "content_form", {
        'form': form,
        'lesson': lesson,
        'module': lesson.module,
        'course': lesson.module.course,
        'title': (
            "Редактировать контент" if content
            else "Добавить контент"
        ),
    })


@login_required
@role_required(User.Roles.TEACHER)
def lesson_content_delete(request, lesson_pk):
    lesson = get_object_or_404(
        Lesson, pk=lesson_pk,
        module__course__author=request.user
    )
    content = get_object_or_404(LessonContent, lesson=lesson)

    if request.method == 'POST':
        content.delete()
        messages.success(request, "Контент удалён")
        return redirect('onlinecourse:lesson_detail', pk=lesson.pk)


@login_required
@role_required(User.Roles.STUDENT)
def enrollment_create(request, slug):
    course = get_object_or_404(Course, slug=slug)

    if course.status != Course.Status.PUBLISHED:
        messages.error(request, "Этот курс ещё не опубликован")
        return redirect('onlinecourse:course_list')

    if Enrollment.objects.filter(student=request.user, course=course).exists():
        messages.info(request, "Вы уже записаны на этот курс")
        return redirect('onlinecourse:course_detail', slug=course.slug)

    if course.price > 0:
        source = Enrollment.Source.PURCHASE
        # здесь обычно оплата — пропускаем для MVP
    else:
        source = Enrollment.Source.FREE

    Enrollment.objects.create(
        student=request.user,
        course=course,
        source=source,
        status=Enrollment.Status.ACTIVE,
    )
    messages.success(request, f"Вы записаны на «{course.course_name}»")
    return redirect('onlinecourse:course_detail', slug=course.slug)


@login_required
@role_required(User.Roles.STUDENT)
def my_enrollments(request):
    enrollments = (
        Enrollment.objects
        .filter(student=request.user)
        .select_related('course__author')
        .order_by('-created')
    )
    return render_by_role(request, "enrollment_my_list", {
        'enrollments': enrollments,
        'title': 'Мои курсы',
    })


@login_required
@role_required(User.Roles.TEACHER, User.Roles.ADMIN)
def course_enrollments(request, slug):
    course = get_object_or_404(Course, slug=slug)
    is_author = request.user == course.author
    is_admin = getattr(request.user, 'role', None) == User.Roles.ADMIN

    if not (is_author or is_admin):
        raise Http404  # учитель не может смотреть чужой курс

    enrollments = (
        course.enrollments
        .select_related('student')
        .order_by('-created')
    )
    return render_by_role(request, 'enrollment_list', {
        'course': course,
        'enrollments': enrollments,
        'title': f"Записавшиеся на «{course.course_name}»",
    })


@login_required
@role_required(User.Roles.TEACHER, User.Roles.STUDENT)
def enrollment_detail(request, pk):
    enrollment = get_object_or_404(Enrollment.objects.select_related('student', 'course__author'), pk=pk)
    is_student = request.user == enrollment.student
    is_author = request.user == enrollment.course.author
    is_admin = getattr(request.user, 'role', None) == User.Roles.ADMIN

    if not (is_student or is_author or is_admin):
        raise Http404

    return render_by_role(request, 'enrollment_detail', {
        'enrollment': enrollment,
    })


@login_required
@require_POST
def update_progress(request, pk):
    lesson = get_object_or_404(Lesson, pk=pk)

    try:
        data = json.loads(request.body)
        position = int(data.get('position'), 0)
        watched_delta = int(data.get('watched_delta', 0))
    except(ValueError, TypeError):
        return JsonResponse({'error': 'bad request'}, status=400)

    progress, _ = LessonProgress.objects.get_or_create(
        student=request.user,
        lesson=lesson,
        defaults={'status': LessonProgress.Status.IN_PROGRESS},
    )

    progress.position_seconds = position
    progress.watched_seconds += max(0, watched_delta)
    if progress.status == LessonProgress.Status.NOT_STARTED:
        progress.status = LessonProgress.Status.IN_PROGRESS
    progress.save(update_fields=['position_seconds', 'status'])

    return JsonResponse({
        'status': progress.status,
        'position': progress.position_seconds,
        'percent': progress.progress_percent(),
    })


@login_required
@require_POST
def complete_lesson(request, pk):
    lesson = get_object_or_404(Lesson, pk=pk)
    progress, _ = LessonProgress.objects.get_or_create(
        student=request.user,
        lesson=lesson,
        defaults={'status': LessonProgress.Status.IN_PROGRESS},
    )
    progress.status = LessonProgress.Status.COMPLETED
    progress.completed_at = timezone.now()
    progress.save(update_fields=['status', 'completed_at'])
    messages.success(request, f"Урок «{lesson.name}» завершён")
    return redirect('onlinecourse:lesson_detail', pk=lesson.pk)


@login_required
@role_required(User.Roles.STUDENT)
def my_progress(request):
    progresses = (
        LessonProgress.objects
        .filter(student=request.user)
        .select_related('lesson__module__course')
        .order_by('-created')
    )
    paginator = Paginator(progresses, 10)
    page = request.GET.get('page')
    page_obj = paginator.get_page(page)
    return render_by_role(request, 'progress_my_list', {
        'page_obj': page_obj,
        'title': 'Мой прогресс',
    })


@login_required
def course_progress(request, slug):
    course = get_object_or_404(Course, slug=slug)
    # проверка: студент записан на курс
    if not Enrollment.objects.filter(student=request.user, course=course).exists():
        raise Http404

    progresses = (
        LessonProgress.objects
        .filter(student=request.user, lesson__module__course=course)
        .select_related('lesson__module')
    )

    # считаем общий прогресс
    total_lessons = Lesson.objects.filter(module__course=course).count()
    completed = progresses.filter(status=LessonProgress.Status.COMPLETED).count()

    return render(request, 'progress_course', {
        'course': course,
        'progresses': progresses,
        'total_lessons': total_lessons,
        'completed': completed,
        'percent': int(completed / total_lessons * 100) if total_lessons else 0,
    })


@login_required
@require_POST
def start_lesson(request, pk):
    lesson = get_object_or_404(Lesson, pk=pk)

    if not Enrollment.objects.filter(student=request.user, course=lesson.module.course).exists():
        return JsonResponse({'error': 'not enrolled'}, status=403)

    progress, created = LessonProgress.objects.get_or_create(
        student=request.user,
        lesson=lesson,
        defaults={
            'status': LessonProgress.Status.IN_PROGRESS,
            'started_at': timezone.now(),
        },
    )

    if not progress.started_at:
        progress.started_at = timezone.now()
        if progress.status == LessonProgress.Status.NOT_STARTED:
            progress.status = LessonProgress.Status.IN_PROGRESS
        progress.save(update_fields=['started_at', 'status'])

    return JsonResponse({
        'started_at': progress.started_at.isoformat(),
        'status': progress.status,
        'position_seconds': progress.position_seconds,
        'watched_seconds': progress.watched_seconds,
    })


@login_required
@role_required(User.Roles.TEACHER)
def quiz_question(request, lesson_pk):
    # 1) урок
    lesson = get_object_or_404(
        Lesson, pk=lesson_pk, module__course__author=request.user
    )

    # 2) тип = quiz
    if lesson.type != Lesson.Type.QUIZ:
        messages.error(
            request,
            f"Урок «{lesson.name}» не является квизом "
            f"(тип: {lesson.get_type_display()})"
        )
        return redirect('onlinecourse:lesson_detail', pk=lesson.pk)

    # 3) Quiz — создаём при первом вопросе
    quiz, created = Quiz.objects.get_or_create(
        lesson=lesson,
        defaults={'pass_score': 70, 'max_attempts': 0, 'time_limit_minutes': 0},
    )
    if created:
        messages.info(request, "Квиз создан — добавьте первый вопрос")

    if request.method == 'POST':
        form = QuestionForm(request.POST)
        formset = AnswerOptionFormSet(request.POST)
        if form.is_valid() and formset.is_valid():
            question = form.save(commit=False)
            question.quiz = quiz
            question.save()
            formset.instance = question
            formset.save()
            messages.success(
                request,
                f"Вопрос «{question.text[:50]}» добавлен"
                f"({question.options.count()} вариантов)"
            )
            return redirect('onlinecourse:quiz_detail', lesson_pk=lesson.pk)
    else:
        form = QuestionForm()
        formset = AnswerOptionFormSet()
    return render_by_role(request, "quiz_form", {
        'form': form,
        'formset': formset,
        'quiz': quiz,
        'lesson': lesson,
        'title': 'Создание вопроса',
        'is_edit': False,
    })


@login_required
@role_required(User.Roles.TEACHER)
def quiz_update(request, question_pk):
    # 1) находим ВОПРОС, проверяем авторство через цепочку
    question = get_object_or_404(
        Question, pk=question_pk,
        quiz__lesson__module__course__author=request.user,
    )
    lesson = question.quiz.lesson

    if request.method == 'POST':
        form = QuestionForm(request.POST, instance=question)
        formset = AnswerOptionFormSet(request.POST, instance=question)
        if form.is_valid() and formset.is_valid():
            form.save()
            messages.success(
                request,
                f"Вопрос «{question.text[:50]}» обновлён"
            )
            return redirect('onlinecourse:quiz_detail', lesson_pk=lesson.pk)
    else:
        form = QuestionForm(instance=question)
        formset = AnswerOptionFormSet(instance=question)

        # 3) всегда рендер (и при GET, и при POST с ошибками)
    return render_by_role(request, "quiz_form", {
        'form': form,
        'formset': formset,
        'question': question,
        'quiz': question.quiz,
        'lesson': lesson,
        'title': "Редактировать вопрос",
        'is_edit': True,
    })


@login_required
def quiz_detail(request, lesson_pk):
    lesson = get_object_or_404(Lesson.objects.select_related('module__course'), pk=lesson_pk)
    quiz = get_object_or_404(Quiz, lesson=lesson)
    course = lesson.module.course
    role = get_role(request.user)
    is_owner = (
            role == 'admin'
            or (role == 'teacher' and course.author_id == request.user.pk)
    )
    is_student = (role == 'student')

    # черновики и курсы «на проверке» видят только автор и администратор
    if not is_owner and course.status != Course.Status.PUBLISHED:
        raise Http404

    context = {
        'lesson': lesson,
        'quiz': quiz,
        'is_owner': is_owner,  # ← добавить!
        'is_student': is_student,  # ← добавить!
        'title': f"Квиз: {lesson.name}",
        'total_points': sum(q.points for q in quiz.questions.all()),
        'quantity_quiz': quiz.questions.count(),
    }

    if is_student:
        # студент НЕ видит вопросы до начала
        active = QuizAttempt.objects.filter(
            quiz=quiz, student=request.user,
            status=QuizAttempt.Status.IN_PROGRESS
        ).first()
        if active:
            active = close_if_overdue(active)
            if active.status != QuizAttempt.Status.IN_PROGRESS:
                active = None

        left = attempts_left(quiz, request.user)
        context.update({
            'questions': None,  # ← студент не видит вопросы
            'attempts_used': attempts_used(quiz, request.user),
            'attempts_left': left,
            'active_attempt': active,
            'can_start': active is not None or left != 0,
            'best_attempt': QuizAttempt.objects.filter(
                quiz=quiz, student=request.user,
                status=QuizAttempt.Status.COMPLETED,
            ).order_by('-score').first(),
        })
    else:
        # учитель/админ видят все вопросы + кнопки
        questions = quiz.questions.prefetch_related('options')
        if is_owner:
            for q in questions:
                q.problem = q.options_problem()  # ← если метод существует
        context['questions'] = questions

    return render_by_role(request, 'quiz_detail', context)


@login_required
@role_required(User.Roles.TEACHER, User.Roles.ADMIN)
def quiz_list(request):
    lessons = (
        Lesson.objects
        .filter(module__course__author=request.user)
        .select_related('module__course')
        .order_by('module__course__course_name', 'module__order', 'order')
    )

    for lesson in lessons:
        lesson.has_quiz = hasattr(lesson, 'quiz')
        lesson.questions_count = (
            lesson.quiz.questions.count() if lesson.has_quiz else 0
        )
    paginator = Paginator(lessons, 10)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    return render_by_role(request, 'quiz_list', {
        'page_obj': page_obj,
        'title': 'Мои квизы',
    })


@login_required
@role_required(User.Roles.TEACHER)
def question_delete(request, question_pk):
    question = get_object_or_404(
        Question, pk=question_pk,
        quiz__lesson__module__course__author=request.user
    )
    lesson_pk = question.quiz.lesson.pk

    if request.method == 'POST':
        question.delete()
        messages.success(request, f"Вопрос «{question.text[:50]}» удалён")
        return redirect('onlinecourse:quiz_detail', lesson_pk=lesson_pk)

    # return render(request, 'onlinecourse/quiz/question_confirm_delete.html', {
    #     'question': question,
    #     'title': 'Удалить вопрос?',
    # })


@login_required
@role_required(User.Roles.STUDENT)
@require_http_methods(['GET', 'POST'])
def quiz_attempt(request, quiz_pk):
    """
    POST — начать (или продолжить) попытку. GET — показать вопросы активной попытки.
    GET сам попытку НЕ создаёт: случайное открытие страницы не запускает таймер.
    """
    quiz = get_object_or_404(Quiz.objects.select_related('lesson__module__course'), pk=quiz_pk)
    course = quiz.lesson.module.course

    if not Enrollment.objects.filter(student=request.user, course=course).exists():
        raise Http404

    if request.method == 'POST':
        try:
            start_attempt(quiz, request.user)
        except AttemptNotAllowed as exc:
            messages.error(request, str(exc))
            return redirect('onlinecourse:quiz_detail', lesson_pk=quiz.lesson.pk)
        return redirect('onlinecourse:quiz_attempt', quiz_pk=quiz.pk)

    attempt = QuizAttempt.objects.filter(quiz=quiz, student=request.user, status=IN_PROGRESS).first()
    if attempt is None:
        return redirect('onlinecourse:quiz_detail', lesson_pk=quiz.lesson.pk)

    attempt = close_if_overdue(attempt)
    if attempt.status != IN_PROGRESS:
        messages.error(request, 'Время вышло: ответы не засчитаны.')
        return redirect('onlinecourse:my_attempts')

    # В шаблоне НЕЛЬЗЯ выводить option.is_correct — студент увидит ответы в HTML.
    # Имена полей: name="q_{{ question.pk }}", value="{{ option.pk }}".
    questions = quiz.questions.prefetch_related('options')

    return render_by_role(request, 'quiz_attempt', {
        'quiz': quiz,
        'attempt': attempt,
        'attempt_number': attempts_used(quiz, request.user) + 1,
        'questions': questions,
        'seconds_left': attempt.seconds_left(),  # для таймера; сервер всё равно проверит время сам
        'title': quiz.lesson.name,
    })


@login_required
@role_required(User.Roles.STUDENT)
@require_POST
def quiz_attempt_submit(request, attempt_pk):
    attempt = get_object_or_404(QuizAttempt, pk=attempt_pk, student=request.user)

    if attempt.status != IN_PROGRESS:
        messages.info(request, 'Эта попытка уже завершена.')
        return redirect('onlinecourse:my_attempts')

    attempt = finish_attempt(attempt, request.POST)  # проверка, баллы, оценка, время — на сервере

    if attempt.status == QuizAttempt.Status.EXPIRED:
        messages.error(request, 'Время вышло: ответы не засчитаны.')
    else:
        text = f"Результат: {attempt.score} / {attempt.max_score} ({attempt.percent}%), оценка {attempt.grade}"
        (messages.success if attempt.passed else messages.warning)(request, text)
    return redirect('onlinecourse:my_attempts')


@login_required
@role_required(User.Roles.STUDENT)
def my_attempts(request):
    base_qs = (
        QuizAttempt.objects
        .filter(student=request.user)
        .select_related('quiz__lesson__module__course')
    )
    # 1. все попытки по возрастанию
    attempts = list(base_qs.order_by('started_at'))

    # 2. лениво закрываем просроченные — ДО всего остального
    stale = [a for a in attempts if a.is_overdue]
    if stale:
        for a in stale:
            finish_attempt(a, expire=True)
        attempts = list(base_qs.order_by('started_at'))  # перечитываем

    # 3. нумерация, attempts_left, can_retry, is_latest — по всему списку
    numbers, finished, latest = {}, {}, {}
    for a in attempts:
        numbers[a.quiz_id] = numbers.get(a.quiz_id, 0) + 1
        a.number = numbers[a.quiz_id]
        latest[a.quiz_id] = a
        if a.status != IN_PROGRESS:
            finished[a.quiz_id] = finished.get(a.quiz_id, 0) + 1

    for a in attempts:
        quiz = a.quiz
        used = finished.get(a.quiz_id, 0)
        a.attempts_left = None if not quiz.max_attempts else max(0, quiz.max_attempts - used)
        a.can_retry = quiz.max_attempts == 0 or used < quiz.max_attempts
        a.is_latest = latest[a.quiz_id] is a

    # 4. summary — по завершённым
    done = [a for a in attempts if a.status != IN_PROGRESS]
    summary = {
        'total': len(done),
        'passed': sum(1 for a in done if a.passed),
        'avg_percent': round(sum(a.percent for a in done) / len(done), 1) if done else 0,
    }

    attempts.sort(key=lambda a: a.started_at, reverse=True)
    paginator = Paginator(attempts, 10)
    page_obj = paginator.get_page(request.GET.get('page', 1))

    return render_by_role(request, 'my_attempts', {
        'page_obj': page_obj,
        'summary': summary,
        'title': 'Мои тесты',
    })


@login_required
def quiz_results(request, quiz_pk):
    """Кто и как сдал квиз: список всех попыток студентов."""
    quiz = get_object_or_404(Quiz.objects.select_related('lesson__module__course'), pk=quiz_pk)
    course = quiz.lesson.module.course
    role = get_role(request.user)
    if not (role == 'admin' or (role == 'teacher' and course.author_id == request.user.pk)):
        raise Http404

    for stale in quiz.attempts.filter(status=IN_PROGRESS):
        close_if_overdue(stale)

    attempts = list(quiz.attempts.select_related('student').order_by('-started_at'))

    # номер попытки у каждого студента: 1, 2, 3 ...
    counters = {}
    for a in sorted(attempts, key=lambda x: x.started_at):
        counters[a.student_id] = counters.get(a.student_id, 0) + 1
        a.number = counters[a.student_id]

    done = [a for a in attempts if a.status != IN_PROGRESS]
    stats = {
        'attempts_total': len(attempts),
        'students_total': len({a.student_id for a in attempts}),
        'passed_total': sum(1 for a in done if a.passed),
        'avg_percent': round(sum(a.percent for a in done) / len(done), 1) if done else 0,
    }

    return render_by_role(request, 'quiz_results', {
        'quiz': quiz,
        'course': course,
        'attempts': attempts,
        'stats': stats,
        'title': f"Результаты: {quiz.lesson.name}",
    })


@login_required
def attempt_answer_list(request, attempt_pk):
    attempt = get_object_or_404(
        QuizAttempt.objects.select_related('quiz__lesson__module__course', 'student'),
        pk=attempt_pk,
    )
    quiz = attempt.quiz
    course = quiz.lesson.module.course
    role = get_role(request.user)
    is_student = request.user.pk == attempt.student_id
    is_owner = role == 'admin' or (role == 'teacher' and course.author_id == request.user.pk)
    if not (is_student or is_owner):
        raise Http404

    attempt = close_if_overdue(attempt)
    if is_student and attempt.status == IN_PROGRESS:
        return redirect('onlinecourse:quiz_attempt', quiz_pk=quiz.pk)

    attempt.number = QuizAttempt.objects.filter(
        quiz=quiz, student_id=attempt.student_id, started_at__lte=attempt.started_at,
    ).count()

    answers = (
        attempt.answers
        .select_related('question')
        .prefetch_related('selected_options', 'question__options')
    )

    # Правильные ответы: учителю и администратору — всегда. Студенту — когда попытка
    # завершена и попыток больше не осталось (или лимита нет).
    if is_owner:
        show_correct = True
    else:
        left = attempts_left(quiz, attempt.student)
        show_correct = attempt.status != IN_PROGRESS and (left is None or left == 0)

    return render_by_role(request, 'attempt_answer_list', {
        'attempt': attempt,
        'course': course,
        'quiz': quiz,
        'answers': answers,
        'show_correct': show_correct,
        'is_student': is_student,
        'is_owner': is_owner,
        'title': f"Ответы: {quiz.lesson.name}",
    })


S = Submission.Status


def _can_manage(user, course):
    role = get_role(user)
    return role == 'admin' or (role == 'teacher' and course.author_id == user.pk)


def _student_can_edit(assignment, submission):
    if submission is None:
        return not assignment.is_closed
    if submission.status == S.RETURNED:
        return True
    if submission.status == S.SUBMITTED:
        return not assignment.is_closed
    return False


def _enrolled(user, course):
    return Enrollment.objects.filter(student=user, course=course).exists()


@login_required
@role_required(User.Roles.TEACHER)
def assignment_list(request):
    """Мои задания: сколько сдано и сколько ждёт проверки."""
    assignments = (
        Assignment.objects
        .filter(lesson__module__course__author=request.user)
        .select_related('lesson__module__course')
        .annotate(
            submissions_total=Count('submissions'),
            pending_count=Count('submissions', filter=Q(submissions__status=S.SUBMITTED)),
        )
    )
    paginator = Paginator(assignments, 10)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)
    return render_by_role(request, 'assignment_list', {
        'page_obj': page_obj,
        'title': 'Мои задания',
    })


@login_required
@role_required(User.Roles.TEACHER)
def assignment_create(request, lesson_pk):
    lesson = get_object_or_404(
        Lesson.objects.select_related('module__course'),
        pk=lesson_pk, module__course__author=request.user,  # только свой урок
    )

    if request.method == 'POST':
        form = AssignmentForm(request.POST)
        if form.is_valid():
            assignment = form.save(commit=False)
            assignment.lesson = lesson  # created_at проставится автоматически
            assignment.save()
            messages.success(request, f"Задание «{assignment.title}» создано")
            return redirect('onlinecourse:assignment_list', )
    else:
        form = AssignmentForm()

    return render_by_role(request, 'assignment_form', {
        'form': form, 'lesson': lesson, 'is_edit': False, 'title': 'Новое задание',
    })


@login_required
@role_required(User.Roles.TEACHER)
def assignment_update(request, assignment_pk):
    assignment = get_object_or_404(
        Assignment.objects.select_related('lesson__module__course'),
        pk=assignment_pk, lesson__module__course__author=request.user,
    )

    if request.method == 'POST':
        form = AssignmentForm(request.POST, instance=assignment)
        if form.is_valid():
            form.save()
            messages.success(request, 'Задание обновлено')
            return redirect('onlinecourse:assignment_view', assignment_pk=assignment.pk)
    else:
        form = AssignmentForm(instance=assignment)

    return render_by_role(request, 'assignment_form', {
        'form': form, 'lesson': assignment.lesson, 'assignment': assignment,
        'is_edit': True, 'title': 'Редактирование задания',
    })


@login_required
@role_required(User.Roles.TEACHER)
@require_POST
def assignment_delete(request, assignment_pk):
    assignment = get_object_or_404(
        Assignment, pk=assignment_pk, lesson__module__course__author=request.user,
    )
    title = assignment.title
    assignment.delete()  # ответы студентов удалятся каскадом
    messages.success(request, f"Задание «{title}» удалено")
    return redirect('onlinecourse:assignment_list')


# ----------------------------------------------------------------- страница задания (по ролям)

@login_required
def assignment_view(request, assignment_pk):
    assignment = get_object_or_404(
        Assignment.objects.select_related('lesson__module__course'), pk=assignment_pk,
    )
    lesson = assignment.lesson
    course = lesson.module.course
    role = get_role(request.user)

    # ---- учитель-автор / администратор: задание + кто сдал + кто не сдал ----
    if _can_manage(request.user, course):
        submissions = list(assignment.submissions.select_related('student').order_by('-submitted_at'))
        submitted_ids = {s.student_id for s in submissions}
        enrolled = Enrollment.objects.filter(course=course).select_related('student')
        missing = [e.student for e in enrolled if e.student_id not in submitted_ids]
        graded = [s for s in submissions if s.status == S.GRADED and s.grade is not None]

        stats = {
            'enrolled': enrolled.count(),
            'submitted': len(submissions),
            'pending': sum(1 for s in submissions if s.status == S.SUBMITTED),
            'graded': len(graded),
            'avg_percent': round(sum(s.percent for s in graded) / len(graded), 1) if graded else 0,
        }
        return render_by_role(request, 'assignment_view', {
            'assignment': assignment, 'lesson': lesson, 'course': course,
            'submissions': submissions, 'missing': missing, 'stats': stats,
            'can_edit': role == 'teacher',
            'title': assignment.title,
        })

    # ---- студент: задание + его собственный ответ ----
    if role == 'student':
        if course.status != Course.Status.PUBLISHED or not _enrolled(request.user, course):
            raise Http404
        submission = Submission.objects.filter(assignment=assignment, student=request.user).first()
        return render_by_role(request, 'assignment_view', {
            'assignment': assignment, 'lesson': lesson, 'course': course,
            'submission': submission,
            'can_submit': _student_can_edit(assignment, submission),
            'title': assignment.title,
        })

    raise Http404  # чужой учитель и все остальные


# ----------------------------------------------------------------- студент: сдать / изменить ответ

@login_required
@role_required(User.Roles.STUDENT)
def submission_edit(request, assignment_pk):
    assignment = get_object_or_404(
        Assignment.objects.select_related('lesson__module__course'), pk=assignment_pk,
    )
    course = assignment.lesson.module.course
    if course.status != Course.Status.PUBLISHED or not _enrolled(request.user, course):
        raise Http404

    submission = Submission.objects.filter(assignment=assignment, student=request.user).first()
    if not _student_can_edit(assignment, submission):
        messages.error(request, 'Сдача этого задания сейчас закрыта.')
        return redirect('onlinecourse:assignment_view', assignment_pk=assignment.pk)

    # assignment и student задаём на сервере — из формы их взять нельзя (иначе подмена)
    instance = submission or Submission(assignment=assignment, student=request.user)

    if request.method == 'POST':
        form = SubmissionForm(request.POST, request.FILES, instance=instance, assignment=assignment)
        if form.is_valid():
            answer = form.save(commit=False)
            answer.status = S.SUBMITTED
            answer.submitted_at = timezone.now()  # момент сдачи (и пересдачи)
            answer.grade = None  # при пересдаче прошлая оценка сбрасывается
            answer.graded_at = None
            answer.graded_by = None
            try:
                with transaction.atomic():
                    answer.save()
            except IntegrityError:  # двойной клик: ответ уже создан
                messages.info(request, 'Ответ уже сохранён.')
                return redirect('onlinecourse:assignment_view', assignment_pk=assignment.pk)

            messages.success(request, 'Ответ сохранён')
            return redirect('onlinecourse:assignment_view', assignment_pk=assignment.pk)
    else:
        form = SubmissionForm(instance=instance, assignment=assignment)

    return render_by_role(request, 'submission_form', {
        'form': form, 'assignment': assignment, 'course': course,
        'submission': submission, 'title': assignment.title,
    })


@login_required
def submission_grade(request, submission_pk):
    submission = get_object_or_404(
        Submission.objects.select_related('assignment__lesson__module__course', 'student'),
        pk=submission_pk,
    )
    assignment = submission.assignment
    course = assignment.lesson.module.course
    if not _can_manage(request.user, course):
        raise Http404

    if request.method == 'POST':
        form = GradeForm(request.POST, instance=submission)
        action = request.POST.get('action', 'grade')  # grade — оценить, return — вернуть на доработку

        if form.is_valid():
            grade = form.cleaned_data['grade']
            comment = (form.cleaned_data['commentary'] or '').strip()

            if action == 'return' and not comment:
                form.add_error('commentary', 'Напишите, что нужно исправить.')
            if action != 'return' and grade is None:
                form.add_error('grade', 'Поставьте оценку.')

            if not form.errors:
                graded = form.save(commit=False)
                graded.status = S.RETURNED if action == 'return' else S.GRADED
                if action == 'return':
                    graded.grade = None
                graded.graded_by = request.user
                graded.graded_at = timezone.now()
                graded.save()
                messages.success(request, 'Результат сохранён')
                return redirect('onlinecourse:assignment_view', assignment_pk=assignment.pk)
    else:
        form = GradeForm(instance=submission)

    return render_by_role(request, 'submission_grade', {
        'form': form, 'submission': submission, 'assignment': assignment,
        'course': course, 'title': f"Проверка: {assignment.title}",
    })


# ----------------------------------------------------------------- студент: мои задания

STATE_LABELS = {
    'missing': 'Не сдано',
    'overdue': 'Просрочено',
    S.SUBMITTED: 'Сдано, ждёт проверки',
    S.GRADED: 'Проверено',
    S.RETURNED: 'На доработку',
}


@login_required
@role_required(User.Roles.STUDENT)
def my_assignments(request):
    course_ids = Enrollment.objects.filter(student=request.user).values_list('course_id', flat=True)

    assignments = list(
        Assignment.objects
        .filter(lesson__module__course__in=course_ids, lesson__module__course__status=Course.Status.PUBLISHED)
        .select_related('lesson__module__course')
    )
    mine = {
        s.assignment_id: s
        for s in Submission.objects.filter(student=request.user, assignment__in=assignments)
    }

    graded_percents = []
    for a in assignments:
        a.submission = mine.get(a.pk)
        if a.submission is None:
            a.state = 'overdue' if a.is_closed else 'missing'
        else:
            a.state = a.submission.status
            if a.submission.status == S.GRADED and a.submission.percent is not None:
                graded_percents.append(a.submission.percent)
        a.state_label = STATE_LABELS[a.state]

    summary = {
        'total': len(assignments),
        'submitted': sum(1 for a in assignments if a.submission),
        'graded': len(graded_percents),
        'avg_percent': round(sum(graded_percents) / len(graded_percents), 1) if graded_percents else 0,
    }
    paginator = Paginator(assignments, 10)
    page = request.GET.get('page', 1)
    page_obj = paginator.get_page(page)

    return render_by_role(request, 'my_assignments', {
        'page_obj': page_obj, 'summary': summary, 'title': 'Мои задания',
    })


RS = Review.Status
TEACHER_VISIBLE = (RS.PUBLISHED)


def _visible_reviews(user):
    role = get_role(user)
    qs = Review.objects.select_related('course', 'student', 'moderated_by')
    if role == 'admin':
        return qs.exclude(status=RS.DRAFT)
    if role == 'teacher':
        return qs.filter(course__author=user, status__in=TEACHER_VISIBLE)
    return qs.none()


@login_required
@role_required(User.Roles.TEACHER, User.Roles.ADMIN)
def review_list(request):
    role = get_role(request.user)
    reviews = _visible_reviews(request.user)

    if role == 'admin':
        status_choices = [(v, l) for v, l in RS.choices if v != RS.DRAFT]
        courses = Course.objects.filter(reviews__isnull=False).distinct().order_by('course_name')
        reviews = reviews.order_by('-is_flagged', '-created_at')  # жалобы — наверх
    else:
        status_choices = [(v, l) for v, l in RS.choices if v in TEACHER_VISIBLE]
        courses = Course.objects.filter(author=request.user).order_by('course_name')

    selected = {key: request.GET.get(key, '') for key in ('status', 'course', 'rating', 'flagged')}
    if selected['status'] in dict(status_choices):
        reviews = reviews.filter(status=selected['status'])
    if selected['course'].isdigit():
        reviews = reviews.filter(course_id=selected['course'])
    if selected['rating'] in ('1', '2', '3', '4', '5'):
        reviews = reviews.filter(rating=selected['rating'])
    if role == 'admin' and selected['flagged'] == '1':
        reviews = reviews.filter(is_flagged=True)

    stats = reviews.aggregate(
        total=Count('pk'),
        avg=Avg('rating', filter=Q(status=RS.PUBLISHED)),  # средняя — только по опубликованным
        unanswered=Count('pk', filter=Q(status=RS.PUBLISHED, teacher_reply='')),  # без ответа учителя
        flagged=Count('pk', filter=Q(is_flagged=True)),
    )
    stats['avg'] = round(stats['avg'], 1) if stats['avg'] else 0

    page_obj = Paginator(reviews, 10).get_page(request.GET.get('page'))
    params = request.GET.copy()
    params.pop('page', None)

    return render_by_role(request, 'review_list', {
        'page_obj': page_obj,
        'stats': stats,
        'courses': courses,
        'status_choices': status_choices,
        'selected': selected,
        'querystring': params.urlencode(),
        'role': role,
        'title': 'Отзывы студентов',
    })


@login_required
@role_required(User.Roles.TEACHER, User.Roles.ADMIN)
def review_detail(request, review_pk):
    review = get_object_or_404(_visible_reviews(request.user), pk=review_pk)
    role = get_role(request.user)
    reply_form = TeacherReplyForm(instance=review)

    if request.method == 'POST' and role == 'teacher':
        action = request.POST.get('action')

        if action == 'reply' and review.status == RS.PUBLISHED:
            reply_form = TeacherReplyForm(request.POST, instance=review)
            if reply_form.is_valid():
                answer = reply_form.save(commit=False)
                answer.replied_at = timezone.now()
                answer.save()
                messages.success(request, 'Ответ опубликован')
                return redirect('onlinecourse:review_detail', review_pk=review.pk)

        elif action == 'flag' and review.status == RS.PUBLISHED and not review.is_flagged:
            reason = (request.POST.get('flag_reason') or '').strip()
            if reason:
                review.is_flagged = True
                review.flag_reason = reason[:1000]
                review.save(update_fields=['is_flagged', 'flag_reason', 'updated_at'])
                messages.success(request, 'Жалоба отправлена администратору')
                return redirect('onlinecourse:review_detail', review_pk=review.pk)
            messages.error(request, 'Опишите причину жалобы.')

    return render_by_role(request, 'review_detail', {
        'review': review,
        'reply_form': reply_form,
        'role': role,
        'can_reply': role == 'teacher' and review.status == RS.PUBLISHED,
        'can_flag': role == 'teacher' and review.status == RS.PUBLISHED and not review.is_flagged,
        'title': f"Отзыв: {review.course.course_name}",
    })


@login_required
@role_required(User.Roles.ADMIN)
@require_POST
def review_moderate(request, review_pk):
    review = get_object_or_404(Review.objects.exclude(status=RS.DRAFT), pk=review_pk)
    action = request.POST.get('action')
    note = (request.POST.get('moderation_note') or '').strip()

    if action == 'dismiss_flag':
        review.is_flagged = False
        review.save(update_fields=['is_flagged', 'updated_at'])
        messages.success(request, 'Жалоба снята')
        return redirect('onlinecourse:review_detail', review_pk=review.pk)

    new_status = {'publish': RS.PUBLISHED, 'block': RS.BLOCKED}.get(action)
    if new_status is None:
        messages.error(request, 'Неизвестное действие.')
        return redirect('onlinecourse:review_detail', review_pk=review.pk)
    if new_status == RS.BLOCKED and not note:
        messages.error(request, 'При блокировке укажите причину — её увидит студент.')
        return redirect('onlinecourse:review_detail', review_pk=review.pk)

    review.status = new_status
    review.moderated_by = request.user
    review.moderated_at = timezone.now()
    review.moderation_note = note
    review.is_flagged = False
    review.save()
    messages.success(request, f"Статус изменён: {review.get_status_display()}")
    return redirect('onlinecourse:review_detail', review_pk=review.pk)


@login_required
@role_required(User.Roles.ADMIN)
@require_POST
def review_delete(request, review_pk):
    review = get_object_or_404(Review, pk=review_pk)
    review.delete()
    messages.success(request, 'Отзыв удалён окончательно')
    return redirect('onlinecourse:review_list')


@login_required
@role_required(User.Roles.STUDENT)
def review_edit(request, course_slug):
    course = get_object_or_404(Course, slug=course_slug, status=Course.Status.PUBLISHED)

    if not Enrollment.objects.filter(student=request.user, course=course).exists():
        messages.error(request, 'Оставить отзыв могут только студенты этого курса.')
        return redirect(course.get_absolute_url())

    review = Review.objects.filter(course=course, student=request.user).first()

    if review and review.status == RS.BLOCKED:
        messages.error(request, 'Этот отзыв заблокирован администратором и не может быть изменён.')
        return redirect('onlinecourse:my_reviews')

    allow_draft = review is None or review.status == RS.DRAFT

    if request.method == 'POST':
        form = ReviewForm(request.POST, instance=review)
        if form.is_valid():
            action = request.POST.get('action', 'submit')
            obj = form.save(commit=False)
            obj.course = course
            obj.student = request.user
            obj.status = RS.DRAFT if (action == 'draft' and allow_draft) else RS.PUBLISHED
            try:
                with transaction.atomic():
                    obj.save()
            except IntegrityError:
                messages.info(request, 'Отзыв уже сохранён.')
                return redirect('onlinecourse:my_reviews')

            if obj.status == RS.DRAFT:
                messages.success(request, 'Черновик сохранён')
            else:
                messages.success(request, f"Спасибо! Ваша оценка: {obj.rating_label}")
            return redirect('onlinecourse:my_reviews')
    else:
        form = ReviewForm(instance=review)

    return render_by_role(request, 'review_form', {
        'form': form,
        'course': course,
        'review': review,
        'allow_draft': allow_draft,
        'rating_choices': list(reversed(Review.Rating.choices)),  # 5→1: нужно для CSS-«звёзд»
        'title': f"Отзыв: {course.course_name}",
    })


@login_required
@role_required(User.Roles.STUDENT)
def my_reviews(request):
    reviews = Review.objects.filter(student=request.user).select_related('course')
    to_review = (
        Course.objects
        .filter(enrollments__student=request.user, status=Course.Status.PUBLISHED)
        .exclude(reviews__student=request.user)
        .distinct()
    )
    return render_by_role(request, 'my_reviews', {
        'reviews': reviews,
        'to_review': to_review,
        'title': 'Мои отзывы',
    })


@login_required
@role_required(User.Roles.STUDENT)
@require_POST
def review_archive(request, review_pk):
    review = get_object_or_404(Review, pk=review_pk, student=request.user)
    if review.status == RS.BLOCKED:
        messages.error(request, 'Заблокированный отзыв изменить нельзя.')
    elif review.status != RS.ARCHIVED:
        review.status = RS.ARCHIVED
        review.save(update_fields=['status', 'updated_at'])
        messages.success(request, 'Отзыв перенесён в архив. Вернуть его можно, отредактировав.')
    return redirect('onlinecourse:my_reviews')


CS = Certificate.Status
ELIGIBLE_ENROLLMENT_STATUSES = ('completed',)
NUMBER_RE = re.compile(r'^[A-Z0-9-]{4,32}$')


# ----------------------------------------------------------------- помощники

def _base_url(request):
    return getattr(settings, 'SITE_URL', None) or request.build_absolute_uri('/')


def _accessible(user):
    role = get_role(user)
    qs = Certificate.objects.select_related('student', 'course', 'issued_by')
    if role == 'admin':
        return qs
    if role == 'teacher':
        return qs.filter(course__author=user)
    if role == 'student':
        return qs.filter(student=user)
    return qs.none()


def _manageable(user):
    role = get_role(user)
    if role == 'admin':
        return Certificate.objects.all()
    if role == 'teacher':
        return Certificate.objects.filter(course__author=user)
    return Certificate.objects.none()


def _eligible_enrollments(course):
    return (
        Enrollment.objects
        .filter(course=course, status__in=ELIGIBLE_ENROLLMENT_STATUSES)
        .exclude(student__certificates__course=course)
        .select_related('student')
    )


@login_required
@role_required(User.Roles.TEACHER)
def certificate_create(request, course_slug):
    course = get_object_or_404(
        Course, slug=course_slug, author=request.user)
    enrollments = list(_eligible_enrollments(course))
    students = User.objects.filter(pk__in=[e.student_id for e in enrollments])

    if request.method == 'POST':
        base_url = _base_url(request)

        if request.POST.get('action') == 'all':
            created_count = 0
            for enrollment in enrollments:
                _, created = issue_certificate(
                    student=enrollment.student, course=course, issued_by=request.user, base_url=base_url,
                )
                created_count += int(created)
            messages.success(request, f'Выдано сертификатов: {created_count}. PDF формируются в фоне.')
            return redirect('onlinecourse:certificate_list')

        form = CertificateForm(request.POST, students=students)
        if form.is_valid():
            certificate, created = issue_certificate(
                student=form.cleaned_data['student'], course=course,
                issued_by=request.user, base_url=base_url,
            )
            if created:
                messages.success(request, f'Сертификат {certificate.unique_number} выдан. PDF формируется.')
            else:
                messages.info(request, 'Этот студент уже получил сертификат.')
            return redirect('onlinecourse:certificate_detail',
                            certificate_pk=certificate.pk)  # PRG: после успеха — redirect
    else:
        form = CertificateForm(students=students)

    return render_by_role(request, 'certificate_create', {
        'course': course,
        'form': form,
        'eligible_count': len(enrollments),
        'active_enrollments': Enrollment.objects.filter(
            course=course, status=Enrollment.Status.ACTIVE).select_related('student'),
        'title': f"Выдать сертификат: {course.course_name}",
    })


@login_required
@role_required(User.Roles.TEACHER, User.Roles.ADMIN)
def certificate_list(request):
    role = get_role(request.user)
    certificates = _accessible(request.user)

    if role == 'teacher':
        courses = Course.objects.filter(author=request.user).order_by('course_name')
    else:
        courses = Course.objects.filter(certificates__isnull=False).distinct().order_by('course_name')

    selected = {key: request.GET.get(key, '').strip() for key in ('course', 'status', 'q')}
    if selected['course'].isdigit():
        certificates = certificates.filter(course_id=selected['course'])
    if selected['status'] in dict(CS.choices):
        certificates = certificates.filter(status=selected['status'])
    if selected['q']:
        certificates = certificates.filter(
            Q(student_name__icontains=selected['q']) | Q(unique_number__icontains=selected['q'])
        )

    stats = certificates.aggregate(
        total=Count('pk'),
        ready=Count('pk', filter=Q(status=CS.READY)),
        pending=Count('pk', filter=Q(status=CS.PENDING)),
        failed=Count('pk', filter=Q(status=CS.FAILED)),
    )
    page_obj = Paginator(certificates, 10).get_page(request.GET.get('page'))
    params = request.GET.copy()
    params.pop('page', None)
    return render_by_role(request, 'certificate_list', {
        'page_obj': page_obj,
        'stats': stats,
        'courses': courses,
        'status_choices': CS.choices,
        'selected': selected,
        'querystring': params.urlencode(),
        'role': role,
        'title': 'Сертификаты',
    })


@login_required
def certificate_detail(request, certificate_pk):
    certificate = get_object_or_404(_accessible(request.user), pk=certificate_pk)
    role = get_role(request.user)
    return render_by_role(request, 'certificate_detail', {
        'certificate': certificate,
        'verify_url': request.build_absolute_uri(certificate.verify_path),
        'can_manage': role in ('teacher', 'admin'),
        'role': role,
        'title': f"Сертификат {certificate.unique_number}",
    })


@login_required
def certificate_download(request, certificate_pk):
    certificate = get_object_or_404(_accessible(request.user), pk=certificate_pk)

    if not certificate.is_ready:
        messages.info(request, 'PDF ещё формируется. Попробуйте через несколько секунд.')
        return redirect('onlinecourse:certificate_detail', certificate_pk=certificate.pk)
    try:
        handle = certificate.file.open('rb')
    except (FileNotFoundError, ValueError):
        messages.error(request, 'Файл не найден. Попросите преподавателя создать PDF заново.')
        return redirect('onlinecourse:certificate_detail', certificate_pk=certificate.pk)

    return FileResponse(
        handle, as_attachment=True,
        filename=f'certificate-{certificate.unique_number}.pdf',
        content_type='application/pdf',
    )


@login_required
def certificate_status(request, certificate_pk):
    certificate = get_object_or_404(_accessible(request.user), pk=certificate_pk)
    return JsonResponse({
        'status': certificate.status,
        'label': certificate.get_status_display(),
        'stuck': certificate.is_stuck,
    })


@login_required
@role_required(User.Roles.TEACHER, User.Roles.ADMIN)
@require_POST
def certificate_regenerate(request, certificate_pk):
    certificate = get_object_or_404(_manageable(request.user), pk=certificate_pk)
    if certificate.status == CS.PENDING and not certificate.is_stuck:
        messages.info(request, 'PDF уже формируется.')
    else:
        regenerate_certificate(certificate, _base_url(request))
        messages.success(request, 'PDF создаётся заново.')
    return redirect('onlinecourse:certificate_detail', certificate_pk=certificate.pk)


@login_required
@role_required(User.Roles.TEACHER, User.Roles.ADMIN)
@require_POST
def certificate_delete(request, certificate_pk):
    certificate = get_object_or_404(_manageable(request.user), pk=certificate_pk)
    number = certificate.unique_number
    if certificate.file:
        certificate.file.delete(save=False)
    certificate.delete()
    messages.success(request, f"Сертификат {number} удалён")
    return redirect('onlinecourse:certificate_list')


@login_required
@role_required(User.Roles.TEACHER)
@require_POST
def enrollment_complete(request, course_slug, enrollment_pk):
    enrollment = get_object_or_404(
        Enrollment, pk=enrollment_pk,
        course__slug=course_slug, course__author=request.user,
    )
    enrollment.status = Enrollment.Status.COMPLETED
    enrollment.save(update_fields=['status'])
    messages.success(request,
                     f'{enrollment.student.get_full_name() or enrollment.student.username}: курс отмечен как завершённый.')
    return redirect('onlinecourse:certificate_issue', course_slug=course_slug)


@login_required
@role_required(User.Roles.STUDENT)
def my_certificates(request):
    certificates = Certificate.objects.filter(student=request.user).select_related('course')
    return render_by_role(request, 'my_certificates', {
        'certificates': certificates,
        'has_pending': any(c.status == CS.PENDING and not c.is_stuck for c in certificates),
        'title': 'Мои сертификаты',
    })


def certificate_check(request):
    number = (request.GET.get('number') or '').strip().upper().replace(' ', '')
    error = ''
    if request.GET.get('number') is not None:
        if NUMBER_RE.match(number):
            return redirect('onlinecourse:certificate_verify', number=number)
        error = 'Введите номер в формате 2026-ABCD2345.'
    return render(request, 'onlinecourse/certificate_check.html', {
        'number': number, 'error': error, 'title': 'Проверка сертификата',
    })


def certificate_verify(request, number):
    number = number.strip().upper()
    certificate = None
    if NUMBER_RE.match(number):
        certificate = Certificate.objects.filter(unique_number=number).first()

    return render(request, 'onlinecourse/certificate_verify.html', {
        'certificate': certificate,
        'number': number,
        'title': 'Проверка сертификата',
    }, status=200 if certificate else 404)


log = logging.getLogger(__name__)
PS = Payment.Status


def payments_visible(user):
    role = get_role(user)
    qs = Payment.objects.select_related('order', 'order__student')
    if role == 'admin':
        return qs
    if role == 'teacher':
        return qs.filter(order__course__author=user)
    if role == 'student':
        return qs.filter(order__student=user)


@login_required
@role_required(User.Roles.STUDENT)
def order_create(request, course_slug):
    course = get_object_or_404(Course, slug=course_slug, status=Course.Status.PUBLISHED)
    try:
        price = course_price(course)
    except PurchaseError as exc:
        messages.error(request, str(exc))
        return redirect('onlinecourse:my_payments')

    if Enrollment.objects.filter(student=request.user, course=course,
                                 status__in=[Enrollment.Status.ACTIVE, Enrollment.Status.COMPLETED]).exists():
        messages.info(request, 'Вы уже записаны на этот курс.')
        return redirect('onlinecourse:my_payments')

    # form = OrderCreateForm(request.POST or None,)
    form = OrderCreateForm(request.POST or None, user=request.user, course=course)

    if request.method == 'POST' and form.is_valid():
        promo = form.cleaned_data.get('promo_code')  # объект PromoCode или None
        try:
            # скидку и итоговую сумму считает СЕРВИС, view ничего не вычисляет
            order, _ = create_order(request.user, course, promo=promo)
            if order.amount <= 0:  # скидка 100%: платить нечего
                complete_free_order(order)
                messages.success(request, 'Курс получен по промокоду. Вы записаны.')
                return redirect('onlinecourse:payment_success', order_pk=order.pk)
            payment, pay_url = start_payment(order, form.cleaned_data['provider'], request)
        except PurchaseError as exc:
            messages.error(request, str(exc))
        else:
            return redirect(pay_url)  # на страницу оплаты провайдера

    # if request.method == 'POST' and form.is_valid():
    #     promo = form.cleaned_data.get('promo_code')
    #     final_price = price
    #
    #     if promo:
    #         final_price = promo.apply(price)
    #         discount = price - final_price
    #     else:
    #         discount = Decimal('0.00')
    #
    #     try:
    #         order, _ = create_order(
    #             request.user, course,
    #             price_before_discount=price,
    #             discount_amount=discount,
    #             promo_code=promo,
    #         )
    #         payment, pay_url = start_payment(
    #             order, form.cleaned_data['provider'], request
    #         )
    #     except PurchaseError as exc:
    #         messages.error(request, str(exc))
    #     else:
    #         return redirect(pay_url)

    pending_order = Order.objects.filter(
        student=request.user, course=course,
        status=Order.Status.PENDING,
        created_at__gte=timezone.now() - ORDER_TTL
    ).first()

    return render_by_role(request, 'order_create', {
        'course': course,
        'price': price,
        'form': form,
        'currency': getattr(settings, 'PAYMENT_CURRENCY', 'UZS'),
        'pending_order': pending_order,
        'title': f'Покупка: {course.course_name}',
    })


@login_required
@role_required(User.Roles.STUDENT)
def payment_success(request, order_pk):
    order = get_object_or_404(Order.objects.select_related('course'), id=order_pk, student=request.user)
    payment = order.payments.first()
    enrollment = (
        Enrollment.objects.filter(student=request.user, course=order.course, ).first() if order.course.id else None)
    return render_by_role(request, 'payment_success', {
        'order': order,
        'payment': payment,
        'enrollment': enrollment,
        'result': 'success',
        'title': 'Оплата',
    })


@login_required
@role_required(User.Roles.STUDENT)
def payment_cancel(request, order_pk):
    order = get_object_or_404(Order.objects.select_related('course'), pk=order_pk, student=request.user)
    return render_by_role(request, 'payment_cancel', {
        'order': order, 'payment': order.payments.first(), 'result': 'cancel', 'title': 'Оплата отменена',
    })


@login_required
@role_required(User.Roles.STUDENT)
def payment_status(request, order_pk):
    """JSON для опроса со страницы success: ждём, пока придёт webhook."""
    order = get_object_or_404(Order, pk=order_pk, student=request.user)
    return JsonResponse({'status': order.status})


@login_required
@role_required(User.Roles.STUDENT)
def my_payments(request):
    orders = Order.objects.filter(student=request.user).select_related('course').prefetch_related('payments')
    page_obj = Paginator(orders, 10).get_page(request.GET.get('page', 1))
    return render_by_role(request, 'my_payments', {
        'page_obj': page_obj,
        'title': 'Мои оплаты'})


@login_required
@role_required(User.Roles.TEACHER, User.Roles.ADMIN)
def payment_list(request):
    role = get_role(request.user)
    payments = _ = payments_visible(request.user)

    if role == 'teacher':
        course = Course.objects.filter(author=request.user).order_by('course_name')
    else:
        courses = Course.objects.filter(orders__isnull=False).distinct().order_by('course_name')
    selected = {k: request.GET.get(k, '').strip().strip() for k in ('course', 'status', 'provider', 'q')}
    if selected['course'].isdigit():
        payments = payments.filter(order__course_id=selected['course'])
    if selected['status'] in dict(Payment.Status.choices):
        payments = payments.filter(status=selected['status'])
    if selected['provider'] in dict(Payment.Provider.choices):
        payments = payments.filter(provider=selected['provider'])
        if selected['q']:
            q = selected['q']
            payments = payments.filter(Q(order__student__username__icontains=q) |
                                       Q(order_student__first_name__icontains=q) |
                                       Q(order_student__last_name__icontains=q) |
                                       Q(order_student__title__icontains=q) |
                                       Q(external_id__icontains=q))
    status = payments.aggregate(
        total=Count('pk'),
        paid=Count('pk', filter=Q(status=Payment.Status.PAID)),
        pending=Count('pk', filter=Q(status=Payment.Status.PENDING)),
        revenue=Sum('amount', filter=Q(status=PS.PAID))
    )
    page_obj = Paginator(payments, 10).get_page(request.GET.get('page', 1))
    params = request.GET.copy()
    params.pop('page', None)
    return render_by_role(request, 'payment_list', {
        'page_obj': page_obj,
        'status': status,
        'courses': course,
        'selected': selected,
        'status_choices': Payment.Status.choices,
        'provider_choices': Payment.Provider.choices,
        'querystring': params.urlencode(),
        'role': role,
        'title': 'Оплаты',
    })


@login_required
def payment_detail(request, payment_pk):
    payment = get_object_or_404(payments_visible(request.user), pk=payment_pk)
    order = payment.order
    enrollment = (
        Enrollment.objects.filter(student=order.student, course=order.course).first()
        if order.course_id else None)
    return render_by_role(request, 'payment_detail', {
        'payment': payment,
        'order': order,
        'enrollment': enrollment,
        'role': get_role(request.user),
        'title': f'Платёж №{payment.pk}',
    })


@csrf_exempt  # провайдер — не браузер и CSRF-токена у него нет; защита — ПОДПИСЬ
@require_POST
def payment_webhook(request, provider_code):
    try:
        provider = get_provider(provider_code)
    except ProviderUnavailable:
        raise Http404
    try:
        event = provider.parse_webhook(request)  # 1) проверка подписи
    except SignatureError:
        log.warning('Webhook %s: bad signature', provider_code)
        return HttpResponseBadRequest('invalid signature')
    if event.type == 'ignore':
        return HttpResponse('ignored')
    result = apply_event(provider.code, event)  # 2) идемпотентная обработка
    # Ошибка внутри apply_event → 500 → провайдер повторит доставку. Дубликат → 200.
    return JsonResponse({'result': result})


@login_required
@role_required(User.Roles.STUDENT)
def payment_stub_checkout(request, payment_pk):
    """Страница «банка» для разработки. В продакшене (stub выключен) — 404."""
    if 'stub' not in enabled_codes():
        raise Http404
    payment = get_object_or_404(Payment.objects.select_related('order'),
                                pk=payment_pk, order__student=request.user, provider='stub')
    if payment.status != PS.PENDING:
        return redirect('onlinecourse:payment_success', order_pk=payment.order_id)

    if request.method == 'POST':
        action = request.POST.get('action')
        if action in ('pay', 'fail'):
            # то же самое, что сделал бы настоящий webhook
            apply_event('stub', WebhookEvent(
                event_id=f'stub_evt_{payment.external_id}_{action}',
                type='paid' if action == 'pay' else 'failed',
                external_id=payment.external_id,
                amount=payment.amount if action == 'pay' else None,
            ))
        if action == 'pay':
            return redirect('onlinecourse:payment_success', order_pk=payment.order_id)
        return redirect('onlinecourse:payment_cancel', order_pk=payment.order_id)
    return render_by_role(request, 'payment_stub_checkout', {
        'payment': payment, 'order': payment.order, 'title': 'Тестовая оплата',
    })


def _promos_manageable(user):
    """админ — все промокоды; учитель — только СВОИ (чужой = 404)."""
    if get_role(user) == 'admin':
        return PromoCode.objects.all()
    return PromoCode.objects.filter(owner=user)


@login_required
@role_required(User.Roles.TEACHER, User.Roles.ADMIN)
def promo_list(request):
    promos = (
        _promos_manageable(request.user)
        .select_related('course')
        .annotate(used=Count('usages'))
        .order_by('-created_at')
    )
    page_obj = Paginator(promos, 10).get_page(request.GET.get('page', 1))
    return render_by_role(request, 'promo_list', {
        'page_obj': page_obj,
        'current_page': getattr(settings, 'PAYMENT_CURRENCY', 'UZS'),
        'title': 'Промокоды',
    })


@login_required
@role_required(User.Roles.TEACHER, User.Roles.ADMIN)
def promo_create(request):
    form = PromoCodeForm(request.POST or None, user=request.user)
    if request.method == 'POST' and form.is_valid():
        promo = form.save(commit=False)
        promo.owner = request.user
        promo.save()
        messages.success(request, f'Промокод «{promo.code}» создан.')
        return redirect('onlinecourse:promo_list')
    return render_by_role(request, 'promo_form', {'form': form, 'title': 'Создать промокод', 'is_edit': False})


@login_required
@role_required(User.Roles.TEACHER, User.Roles.ADMIN)
def promo_update(request, promo_code_pk):
    promo = get_object_or_404(_promos_manageable(request.user), pk=promo_code_pk)
    form = PromoCodeForm(request.POST or None, instance=promo, user=request.user)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Промокод обновлён.')
        return redirect('onlinecourse:promo_list')  # ← return и без лишних аргументов
    return render_by_role(request, 'promo_form', {
        'form': form, 'promo_code': promo, 'title': 'Редактировать промокод', 'is_edit': True,
    })


@login_required
@role_required(User.Roles.TEACHER, User.Roles.ADMIN)
@require_POST  # удаление — только POST
def promo_delete(request, promo_code_pk):
    promo = get_object_or_404(_promos_manageable(request.user), pk=promo_code_pk)
    if promo.usages.exists():
        # использованный код стирать нельзя: это история скидок в заказах. Просто выключаем.
        promo.is_active = False
        promo.save(update_fields=['is_active'])
        messages.info(request, f'Промокод «{promo.code}» уже использовался — он отключён, а не удалён.')
    else:
        code = promo.code
        promo.delete()
        messages.success(request, f'Промокод «{code}» удалён.')
    return redirect('onlinecourse:promo_list')


@login_required
@role_required(User.Roles.STUDENT)
@require_POST
def promo_check(request):
    """AJAX из формы покупки: показывает скидку. Только подсказка — итог всё равно считает create_order."""
    if too_many_attempts(request.user):
        return JsonResponse({'ok': False, 'error': 'Слишком много попыток. Подождите несколько минут.'}, status=429)
    course = get_object_or_404(Course, slug=request.POST.get('course_slug', ''), status=Course.Status.PUBLISHED)
    try:
        promo = find_promo(request.POST.get('code'))
        if promo is None:
            raise PromoError('Промокод не найден.')
        check_promo(promo, request.user, course, ignore_order=get_pending_order(request.user, course))
        discount, final = calc_discount(promo, course_price(course))
    except (PromoError, PurchaseError) as exc:
        if isinstance(exc, PromoError):
            register_failed_attempt(request.user)
        return JsonResponse({'ok': False, 'error': str(exc)})
    return JsonResponse({'ok': True, 'discount': str(discount), 'final': str(final)})


def _own(user):
    """Свои уведомления. Чужое уведомление нельзя открыть даже по прямой ссылке (404)."""
    return Notification.objects.filter(user=user)


def _safe_redirect(request, target, fallback='onlinecourse:notification_list'):
    """Редирект только на свой сайт (защита от open redirect)."""
    if target and url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()},
                                                  require_https=request.is_secure()):
        return redirect(target)
    return redirect(fallback)


@login_required
def notification_list(request):
    """Одна страница для всех трёх ролей: каждый видит ТОЛЬКО свои уведомления."""
    notifications = _own(request.user)
    flt = request.GET.get('filter', 'all')
    kind = request.GET.get('kind', '')
    if flt == 'unread':
        notifications = notifications.filter(is_read=False)
    if kind in dict(Notification.Kind.choices):
        notifications = notifications.filter(kind=kind)

    page_obj = Paginator(notifications, 10).get_page(request.GET.get('page'))
    params = request.GET.copy()
    params.pop('page', None)
    return render_by_role(request, 'notification_list', {
        'page_obj': page_obj, 'flt': flt, 'kind': kind,
        'kind_choices': Notification.Kind.choices,
        'unread_total': unread_count(request.user),
        'querystring': params.urlencode(), 'role': get_role(request.user), 'title': 'Уведомления',
    })


@login_required
def notification_open(request, notification_pk):
    """Клик по уведомлению: отмечаем прочитанным и ведём на связанную страницу."""
    notification = get_object_or_404(_own(request.user), pk=notification_pk)
    notification.mark_read()
    return _safe_redirect(request, notification.url)


@login_required
@require_POST
def notification_mark_read(request, notification_pk):
    get_object_or_404(_own(request.user), pk=notification_pk).mark_read()
    return _safe_redirect(request, request.POST.get('next'))


@login_required
@require_POST
def notification_mark_all_read(request):
    _own(request.user).filter(is_read=False).update(is_read=True, read_at=timezone.now())
    messages.success(request, 'Все уведомления отмечены прочитанными.')
    return _safe_redirect(request, request.POST.get('next'))


@login_required
@require_POST
def notification_delete(request, notification_pk):
    get_object_or_404(_own(request.user), pk=notification_pk).delete()
    return _safe_redirect(request, request.POST.get('next'))


@login_required
def notification_unread_count(request):
    """Лёгкий JSON для колокольчика (опрос раз в 30 секунд). Один COUNT по индексу (user, is_read)."""
    return JsonResponse({'count': unread_count(request.user)})


@login_required
@role_required(User.Roles.TEACHER, User.Roles.ADMIN)
def notification_send(request):
    form = NoticeForm(request.POST or None, user=request.user)
    if request.method == 'POST' and form.is_valid():
        created = send_manual(
            sender=request.user,
            recipients=form.recipients(),
            title=form.cleaned_data['title'],
            text=form.cleaned_data['text'],
            send_email=form.cleaned_data['send_email'],
        )
        messages.success(request, f'Отправлено уведомлений: {created}.')
        return redirect('onlinecourse:notification_sent')
    return render_by_role(request, 'notification_form', {'form': form, 'title': 'Отправить уведомление'})


@login_required
@role_required(User.Roles.TEACHER, User.Roles.ADMIN)
def notification_sent(request):
    """Журнал ручных сообщений: учитель видит свои, админ — все. Видно, дошло ли письмо."""
    sent = Notification.objects.filter(kind=Notification.Kind.MESSAGE).select_related('user', 'sender')
    if get_role(request.user) != 'admin':
        sent = sent.filter(sender=request.user)
    status = request.GET.get('email', '')
    if status in dict(Notification.EmailStatus.choices):
        sent = sent.filter(email_status=status)
    page_obj = Paginator(sent, 10).get_page(request.GET.get('page'))
    params = request.GET.copy()
    params.pop('page', None)
    return render_by_role(request, 'notification_sent', {
        'page_obj': page_obj, 'email_status': status, 'email_choices': Notification.EmailStatus.choices,
        'querystring': params.urlencode(), 'title': 'Отправленные уведомления',
    })


def email_confirm(request, token):
    """Ссылка из письма. Вход не нужен: человек может открыть письмо на другом устройстве."""
    user = read_confirm_token(token)
    if user is None:
        messages.error(request, 'Ссылка недействительна или устарела.')
    else:
        if hasattr(user, 'email_verified') and not user.email_verified:
            user.email_verified = True
            user.save(update_fields=['email_verified'])
        Notification.objects.filter(user=user, kind=Notification.Kind.REGISTRATION, is_read=False).update(
            is_read=True, read_at=timezone.now())
        messages.success(request, 'E-mail подтверждён. Спасибо!')
    return redirect('/')


def page_not_found(request, exception):
    return HttpResponseNotFound("<h1>Страница не найдено</h1>")

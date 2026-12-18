import os
import secrets
from datetime import timedelta
from decimal import Decimal
from tkinter.constants import CASCADE

import django
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator, FileExtensionValidator, MaxLengthValidator
from django.db import models
from django.db.models import PositiveIntegerField, PositiveSmallIntegerField, Q
from django.urls import reverse
from django.utils import timezone

from sitestudy import settings
from sitestudy.settings import AUTH_USER_MODEL
from users.models import User


# from onlinecourse.quiz_services import check_options


class Category(models.Model):
    name = models.CharField(max_length=100)
    slug = models.SlugField(max_length=100, unique=True, db_index=True)
    description = models.TextField(blank=True)
    image = models.ImageField(upload_to='categories/%Y/%m', null=True, blank=True, verbose_name='Изображение', )
    parent = models.ForeignKey(
        'self',
        on_delete=models.CASCADE,
        null=True, blank=True,
        related_name='children',
        verbose_name='Родительская категория',
    )
    created = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse('onlinecourse:category_detail', kwargs={'slug': self.slug})

    def get_course_count(self):
        return self.courses.count()

    def clean(self):
        depth = 1
        parent = self.parent
        while parent is not None:
            depth += 1
            if depth > 3:
                raise ValidationError('Максимальная вложенность — 3 уровня')
            parent = parent.parent

    class Meta:
        ordering = ['name']
        verbose_name = 'Категория'
        verbose_name_plural = 'Категорий'


class Course(models.Model):
    class Status(models.TextChoices):
        DRAFT = 'draft', 'Черновик'
        REVIEW = 'review', 'На проверке'
        PUBLISHED = 'published', 'Опубликован'
        ARCHIVED = 'archived', 'В архиве'

    course_name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=200, unique=True, db_index=True)
    description = models.TextField()
    cover = models.ImageField(upload_to='courses/%Y/%m')
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='courses')
    categories = models.ManyToManyField(Category, verbose_name="Категоры", related_name="courses", blank=True)
    level = models.IntegerField(default=0)
    language = models.CharField(max_length=100)
    price = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'), blank=True, )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    tags = models.TextField(blank=True)
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.course_name}"

    def get_absolute_url(self):
        return reverse('onlinecourse:course_detail', kwargs={'slug': self.slug})

    def get_tags_list(self):
        return [t.strip() for t in self.tags.split(',') if t.strip()]

    class Meta:
        ordering = ['-created']


class Module(models.Model):
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name='modules', verbose_name='Курс')
    name = models.CharField(max_length=250, verbose_name='Название модуля')
    order = models.IntegerField(default=0, verbose_name='Порядок')

    class Meta:
        ordering = ['order']
        verbose_name = 'Модуль'
        verbose_name_plural = 'Модули'

    def __str__(self):
        return f"{self.course.course_name} — {self.name}"

    def get_absolute_url(self):
        return reverse('onlinecourse:course_detail',
                       kwargs={'slug': self.course.slug})


class Lesson(models.Model):
    class Type(models.TextChoices):
        VIDEO = 'video', 'Видео'
        TEXT = 'text', 'Текст'
        File = 'file', 'Файл'
        QUIZ = 'quiz', 'Вопрос'
        ASSIGNMENT = 'assignment' 'Ответ'

    module = models.ForeignKey(Module, on_delete=models.CASCADE, related_name='lessons', verbose_name='Модуль')
    name = models.CharField(max_length=250, verbose_name='Название')
    type = models.CharField(max_length=15, choices=Type.choices, default=Type.VIDEO, verbose_name='Тип')
    order = models.IntegerField(default=0, verbose_name='Порядок')
    duration = models.IntegerField(default=0, verbose_name='Длительность (мин)')
    is_free_preview = models.BooleanField(default=False, verbose_name='Бесплатный предпросмотр')

    class Meta:
        ordering = ['order']
        verbose_name = 'Урок'
        verbose_name_plural = 'Уроки'

    def __str__(self):
        return self.name

    def get_next_lesson(self):
        return (
            Lesson.objects
            .filter(module=self.module, order__gt=self.order)
            .order_by('order')
            .first()
        )

    def get_prev_lesson(self):
        return (
            Lesson.objects
            .filter(module=self.module, order__lt=self.order)
            .order_by('-order')
            .first()
        )


class LessonContent(models.Model):
    lesson = models.OneToOneField(Lesson, on_delete=models.CASCADE, related_name='content', verbose_name='Урок')
    video_url = models.URLField(blank=True, verbose_name='Ссылка на видео')
    text_body = models.TextField(blank=True, verbose_name='Текст урока')
    file = models.FileField(upload_to='lessons/content/%Y/%m', blank=True, null=True, verbose_name='Вложение')

    class Meta:
        verbose_name = 'Контент урока'
        verbose_name_plural = 'Контент уроков'

    def __str__(self):
        return f"Контент: {self.lesson.name}"


class Enrollment(models.Model):
    class Status(models.TextChoices):
        ACTIVE = 'active', 'Актив'
        COMPLETED = 'completed', 'Выполнено'
        CANCELLED = 'cancelled', 'Отменено'

    class Source(models.TextChoices):
        PURCHASE = 'purchase', 'Покупка'
        PROMO = 'promo', 'Промокод'
        FREE = 'free', 'Бесплатно'

    student = models.ForeignKey(
        User, on_delete=models.CASCADE,
        related_name='enrollments', verbose_name='Студент'
    )
    course = models.ForeignKey(
        Course, on_delete=models.CASCADE,
        related_name='enrollments', verbose_name='Курс'
    )
    created = models.DateTimeField(
        auto_now_add=True, verbose_name='Дата записи'
    )
    status = models.CharField(
        max_length=24, choices=Status.choices,
        default=Status.ACTIVE, verbose_name='Статус'
    )
    source = models.CharField(
        max_length=20, choices=Source.choices,
        default=Source.PURCHASE, verbose_name='Источник'
    )

    class Meta:
        ordering = ['-created']
        verbose_name = 'Запись на курс'
        verbose_name_plural = 'Записи на курсы'
        unique_together = ('student', 'course')

    def __str__(self):
        return f"{self.student.username} → {self.course.course_name}"


class LessonProgress(models.Model):
    class Status(models.TextChoices):
        NOT_STARTED = 'not_started', 'Не начат'
        IN_PROGRESS = 'in_progress', 'В процессе'
        COMPLETED = 'completed', 'Завершён'

    student = models.ForeignKey(
        User, on_delete=models.CASCADE,
        related_name='lesson_progress', verbose_name='Студент'
    )
    lesson = models.ForeignKey(
        Lesson, on_delete=models.CASCADE,
        related_name='lesson_progress', verbose_name='урок'
    )
    status = models.CharField(
        max_length=24, choices=Status.choices,
        default=Status.NOT_STARTED, verbose_name='Статус'
    )
    started_at = models.DateTimeField(
        null=True, blank=True, verbose_name='Начало просмотра'
    )
    completed_at = models.DateTimeField(
        null=True, blank=True, verbose_name='Дата завершения'
    )

    position_seconds = models.PositiveIntegerField(
        default=0, verbose_name='Последняя позиция (сек)'
    )
    watched_seconds = models.PositiveIntegerField(
        default=0, verbose_name='Всего просмотрено (сек)'
    )
    created = models.DateTimeField(auto_now_add=True, verbose_name='Создано')

    class Meta:
        ordering = ['-created']
        unique_together = ('student', 'lesson')  # одна запись на пару
        verbose_name = 'Прогресс урока'
        verbose_name_plural = 'Прогрессы уроков'

    def __str__(self):
        return f"{self.student.username} {self.lesson.name}"

    def is_completed(self):
        return self.status == self.Status.COMPLETED

    @property
    def watched_minutes(self):
        return self.watched_seconds // 60

    @property
    def duration_seconds(self):
        return self.lesson.duration * 60

    @property
    def progress_percent(self):
        if not self.duration_seconds:
            return 0
        return min(100, int(self.position_seconds / self.duration_seconds * 100))

    @property
    def watched_hms(self):
        s = self.watched_seconds or 0
        h, m, sec = s // 3600, (s % 3600) // 60, s % 60
        if h:
            return f"{h} ч {m:02d} мин"
        if m:
            return f"{m} мин {sec:02d} сек"
        return f"{sec} сек"

    @property
    def position_hms(self):
        return self.watched_hms

    @property
    def watch_percent(self):
        if not self.duration_seconds:
            return 0
        return min(100, int(self.watched_seconds / self.duration_seconds * 100))


TIME_GRACE_SECONDS = 15


class Quiz(models.Model):
    lesson = models.OneToOneField(Lesson, on_delete=models.CASCADE, related_name='quiz', verbose_name='Урок')
    description = models.TextField(blank=True, verbose_name='Описание')
    pass_score = models.PositiveSmallIntegerField(
        default=50, validators=[MaxValueValidator(100)],
        verbose_name='Оценка «3» от (%) — проходной балл',
    )
    grade4_min = models.PositiveSmallIntegerField(
        default=70, validators=[MaxValueValidator(100)], verbose_name='Оценка «4» от (%)',
    )
    grade5_min = models.PositiveSmallIntegerField(
        default=100, validators=[MaxValueValidator(100)], verbose_name='Оценка «5» от (%)',
    )
    max_attempts = models.PositiveSmallIntegerField(default=0, verbose_name='Максимум попыток (0 = без ограничений)')
    time_limit_minutes = PositiveSmallIntegerField(default=0, verbose_name='Лимит времени (мин, 0 = без ограничений)')

    class Meta:
        verbose_name = 'Квиз'
        verbose_name_plural = 'Квизы'

    def __str__(self):
        return f"Квиз: {self.lesson.name}"

    def clean(self):
        super().clean()
        values = (self.grade5_min, self.grade4_min, self.pass_score)
        if None in values:
            return
        if not (self.grade5_min >= self.grade4_min >= self.pass_score):
            raise ValidationError('Пороги должны убывать: «5» ≥ «4» ≥ «3» (проходной балл).')

    @property
    def total_points(self):
        return sum(q.points for q in self.questions.all())

    def grade_for(self, score, max_score):
        if not max_score:
            return 2
        if score * 100 >= self.grade5_min * max_score:
            return 5
        if score * 100 >= self.grade4_min * max_score:
            return 4
        if score * 100 >= self.pass_score * max_score:
            return 3
        return 2


class Question(models.Model):
    class Type(models.TextChoices):
        SINGLE = 'single', 'Один правильный'
        MULTIPLE = 'multiple', 'Несколько правильных'
        TEXT = 'text', 'Текстовый ответ'

    quiz = models.ForeignKey(Quiz, on_delete=models.CASCADE, related_name='questions', verbose_name='Квиз')
    text = models.TextField(verbose_name='Текст вопроса')
    type = models.CharField(max_length=15, choices=Type.choices, default=Type.SINGLE, verbose_name='Тип')
    points = models.PositiveSmallIntegerField(default=1, validators=[MinValueValidator(1)], verbose_name='Баллы')
    order = models.PositiveSmallIntegerField(default=0, verbose_name='Порядок')
    explanation = models.TextField(blank=True, verbose_name='Пояснение')

    class Meta:
        ordering = ['order', 'pk']

    def __str__(self):
        return self.text[:60]

    def options_problem(self):
        if self.type == self.Type.SINGLE:
            count = self.options.count()
            correct = self.options.filter(is_correct=True).count()
            if count < 2:
                return f'Вариантов: {count} (надо ≥ 2)'
            if correct != 1:
                return f'Правильных: {correct} (надо ровно 1)'
        elif self.type == self.Type.MULTIPLE:
            count = self.options.count()
            correct = self.options.filter(is_correct=True).count()
            if count < 2:
                return f'Вариантов: {count} (надо ≥ 2)'
            if correct == 0:
                return 'Нет правильных вариантов'
        elif self.type == self.Type.TEXT:
            if not self.correct_text:
                return 'Не задан правильный текст'
        return None


class AnswerOption(models.Model):
    question = models.ForeignKey(Question, on_delete=models.CASCADE, related_name='options', verbose_name='Вопрос')
    text = models.CharField(blank=False, max_length=255, verbose_name='Текст варианта')
    is_correct = models.BooleanField(default=False, verbose_name='Правильный')
    order = models.PositiveSmallIntegerField(default=0, verbose_name='Порядок')

    class Meta:
        ordering = ['order', 'pk']
        verbose_name = 'Вариант ответа'
        verbose_name_plural = 'Варианты ответов'

    def __str__(self):
        return self.text


class QuizAttempt(models.Model):
    class Status(models.TextChoices):
        IN_PROGRESS = 'in_progress', 'В процессе'
        COMPLETED = 'completed', 'Завершён'
        EXPIRED = 'expired', 'Время вышло'

    quiz = models.ForeignKey(
        Quiz, on_delete=models.CASCADE,
        related_name='attempts', verbose_name='Квиз'
    )
    student = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        related_name='quiz_attempts', verbose_name='Студент'
    )
    status = models.CharField(
        max_length=20, choices=Status.choices,
        default=Status.IN_PROGRESS, verbose_name='Статус'
    )
    score = models.IntegerField(default=0, verbose_name='Баллы')
    max_score = models.IntegerField(default=0, verbose_name='Максимум')
    grade = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name='Оценка')
    passed = models.BooleanField(default=False, verbose_name='Пройден')
    started_at = models.DateTimeField(
        default=timezone.now, verbose_name='Начало'
    )
    completed_at = models.DateTimeField(
        null=True, blank=True, verbose_name='Окончание'
    )

    class Meta:
        ordering = ['-started_at']
        verbose_name = 'Попытка'
        verbose_name_plural = 'Попытки'

    def __str__(self):
        return f"{self.student.username} → {self.quiz.lesson.name} ({self.started_at:%d.%m.%Y})"

    @property
    def deadline(self):
        minutes = self.quiz.time_limit_minutes
        return self.started_at + timedelta(minutes=minutes) if minutes else None

    @property
    def is_overdue(self):
        deadline = self.deadline
        return (
                self.status == self.Status.IN_PROGRESS
                and deadline is not None
                and timezone.now() > deadline + timedelta(seconds=TIME_GRACE_SECONDS)
        )

    def seconds_left(self):
        deadline = self.deadline
        if deadline is None:
            return None
        return max(0, int((deadline - timezone.now()).total_seconds()))

    @property
    def duration(self):
        if not self.completed_at:
            return None
        return self.completed_at - self.started_at

    @property
    def duration_display(self):
        delta = self.duration
        if delta is None:
            return '—'
        minutes, seconds = divmod(int(delta.total_seconds()), 60)
        return f'{minutes} мин {seconds:02d} с'

    @property
    def percent(self):
        if not self.max_score:
            return 0
        return round(self.score * 100 / self.max_score, 1)
        return round(self.score / self.max_score * 100, 1)


class AttemptAnswer(models.Model):
    attempt = models.ForeignKey(
        QuizAttempt, on_delete=models.CASCADE,
        related_name='answers', verbose_name='Попытка'
    )
    question = models.ForeignKey(
        Question, on_delete=models.CASCADE,
        related_name='attempt_answers', verbose_name='Вопрос'
    )
    selected_options = models.ManyToManyField(
        AnswerOption, blank=True, related_name='+', verbose_name='Выбранные варианты',
    )
    text_answer = models.TextField(blank=True, verbose_name='Текстовый ответ')
    is_correct = models.BooleanField(default=False, verbose_name='Правильно')
    points_awarded = models.IntegerField(default=0, verbose_name='Начислено баллов')
    answered_at = models.DateTimeField(auto_now_add=True, verbose_name='Когда ответил')

    class Meta:
        ordering = ['question__order', 'question_id']
        unique_together = ('attempt', 'question')  # один ответ на вопрос в попытке
        verbose_name = 'Ответ'
        verbose_name_plural = 'Ответы'

    def __str__(self):
        return f"{self.attempt.student.username}: Q{self.question_id}"


MAX_UPLOAD_MB = 10
ALLOWED_EXTENSIONS = {'txt', 'doc', 'zip', 'rar', 'xlsx', 'pptx', 'pdf', 'png', 'jpg', 'jpeg', 'gif'}


def validate_file_size(file):
    if file.size > MAX_UPLOAD_MB * 1024 * 1024:
        raise ValidationError(f'Файл больше {MAX_UPLOAD_MB} МБ.')


class Assignment(models.Model):
    class SubmissionType(models.TextChoices):
        TEXT = 'text', 'Только текст'
        FILE = 'file', 'Только файл'
        BOTH = 'both', 'Текст или файл'

    lesson = models.ForeignKey(
        'Lesson', on_delete=models.CASCADE, related_name='assignments', verbose_name='Урок',
    )
    title = models.CharField(max_length=200, verbose_name='Название')
    description = models.TextField(blank=True, null=True, verbose_name='Описание задания')
    submission_type = models.CharField(max_length=10, choices=SubmissionType.choices, default=SubmissionType.BOTH,
                                       verbose_name='Формат ответа', )
    max_score = models.PositiveSmallIntegerField(default=100, validators=[MinValueValidator(1)],
                                                 verbose_name='Максимальный балл', )
    due_at = models.DateTimeField(null=True, blank=True, verbose_name='Срок сдачи')
    allow_late = models.BooleanField(default=False, verbose_name='Разрешить сдачу после срока')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Назначено')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='Изменено')

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Задание'
        verbose_name_plural = 'Задания'

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse('onlinecourse:assignment_view', kwargs={'assignment_pk': self.pk})

    @property
    def is_closed(self):
        return bool(self.due_at) and not self.allow_late and timezone.now() > self.due_at


class Submission(models.Model):
    class Status(models.TextChoices):
        SUBMITTED = 'submitted', 'Сдано, ждёт проверки'
        GRADED = 'graded', 'Проверено'
        RETURNED = 'returned', 'Возвращено на доработку'

    assignment = models.ForeignKey(
        Assignment, on_delete=models.CASCADE, related_name='submissions', verbose_name='Задание',
    )
    student = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        related_name='submissions', verbose_name='Студент',
    )
    text_answer = models.TextField(blank=True, verbose_name='Текст ответа')
    file = models.FileField(
        upload_to='submissions/%Y/%m', blank=True, verbose_name='Файл',
        validators=[FileExtensionValidator(ALLOWED_EXTENSIONS), validate_file_size],
    )
    submitted_at = models.DateTimeField(default=timezone.now, verbose_name='Сдано')
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.SUBMITTED, verbose_name='Статус',
    )
    grade = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name='Оценка')
    commentary = models.TextField(blank=True, verbose_name='Комментарий учителя')  # blank=True: до проверки его нет
    graded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='graded_submissions', verbose_name='Проверил',
    )
    graded_at = models.DateTimeField(null=True, blank=True, verbose_name='Проверено')

    class Meta:
        ordering = ['-submitted_at']
        verbose_name = 'Ответ студента'
        verbose_name_plural = 'Ответы студентов'
        constraints = [
            models.UniqueConstraint(fields=['assignment', 'student'], name='one_submission_per_student'),
        ]

    def __str__(self):
        return f"{self.student} → {self.assignment}"

    @property
    def file_name(self):
        return os.path.basename(self.file.name) if self.file else ''

    @property
    def is_late(self):
        due = self.assignment.due_at
        return bool(due) and self.submitted_at > due

    @property
    def percent(self):
        if self.grade is None or not self.assignment.max_score:
            return None
        return round(self.grade * 100 / self.assignment.max_score, 1)


CHECK_KW = 'condition' if django.VERSION >= (5, 1) else 'check'

RATING_SCALE = {
    1: ('awful', 'Ужасно'),
    2: ('bad', 'Плохо'),
    3: ('ok', 'Нормально'),
    4: ('good', 'Хорошо'),
    5: ('great', 'Отлично'),
}


class ReviewQuerySet(models.QuerySet):
    def published(self):
        return self.filter(status=Review.Status.PUBLISHED)


class Review(models.Model):
    class Rating(models.IntegerChoices):
        ONE = 1, '1 — ужасно'
        TWO = 2, '2 — плохо'
        THREE = 3, '3 — нормально'
        FOUR = 4, '4 — хорошо'
        FIVE = 5, '5 — отлично'

    class Status(models.TextChoices):
        DRAFT = 'draft', 'Черновик'
        PUBLISHED = 'published', 'Опубликован'
        BLOCKED = 'blocked', 'Заблокирован'
        ARCHIVED = 'archived', 'В архиве'

    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name='reviews', verbose_name='Курс')
    student = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='reviews', verbose_name='Студент',
    )
    rating = models.PositiveSmallIntegerField(
        choices=Rating.choices, validators=[MinValueValidator(1), MaxValueValidator(5)],
        verbose_name='Оценка',
    )
    text = models.TextField(blank=True, validators=[MaxLengthValidator(2000)], verbose_name='Текст отзыва')

    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PUBLISHED, db_index=True, verbose_name='Статус',
    )
    moderated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='moderated_reviews', verbose_name='Проверил',
    )
    moderated_at = models.DateTimeField(null=True, blank=True, verbose_name='Проверено')
    moderation_note = models.TextField(blank=True, verbose_name='Комментарий модератора')  # причина блокировки
    teacher_reply = models.TextField(blank=True, validators=[MaxLengthValidator(1000)], verbose_name='Ответ учителя')
    replied_at = models.DateTimeField(null=True, blank=True, verbose_name='Ответ дан')
    is_flagged = models.BooleanField(default=False, verbose_name='Есть жалоба')
    flag_reason = models.TextField(blank=True, verbose_name='Причина жалобы')

    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Создан')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='Изменён')

    objects = ReviewQuerySet.as_manager()

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Отзыв'
        verbose_name_plural = 'Отзывы'
        constraints = [
            models.UniqueConstraint(fields=['course', 'student'], name='one_review_per_student_course'),
            models.CheckConstraint(**{CHECK_KW: Q(rating__gte=1, rating__lte=5)}, name='review_rating_1_5'),
        ]
        indexes = [models.Index(fields=['course', 'status'])]

    def __str__(self):
        return f"{self.student} → {self.course} ({self.rating}/5)"

    # ----- звёзды -----
    @property
    def stars_on(self):
        return '★' * self.rating

    @property
    def stars_off(self):
        return '★' * (5 - self.rating)

    @property
    def rating_key(self):
        return RATING_SCALE.get(self.rating, ('ok', ''))[0]

    @property
    def rating_label(self):
        return RATING_SCALE.get(self.rating, ('', ''))[1]

    @property
    def status_key(self):
        return self.rating_key if self.status == self.Status.PUBLISHED else self.status

    @property
    def status_label(self):
        return self.rating_label if self.status == self.Status.PUBLISHED else self.get_status_display()


NUMBER_ALPHABET = '23456789ABCDEFGHJKLMNPQRSTUVWXYZ'
STUCK_AFTER = timedelta(minutes=5)


class Certificate(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending', 'Формируется'
        READY = 'ready', 'Готов'
        FAILED = 'failed', 'Ошибка'

    student = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        related_name='certificates', verbose_name='Студент',
    )
    course = models.ForeignKey(
        'Course', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='certificates', verbose_name='Курс',
    )
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='issued_certificates', verbose_name='Выдал',
    )
    student_name = models.CharField(max_length=255, verbose_name='ФИО студента')
    course_title = models.CharField(max_length=255, verbose_name='Название курса')
    unique_number = models.CharField(max_length=32, unique=True, editable=False, verbose_name='Номер')
    issued_at = models.DateField(default=timezone.localdate, verbose_name='Дата выдачи')

    file = models.FileField(upload_to='certificates/%Y/%m', blank=True, verbose_name='PDF')
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True, verbose_name='Статус',
    )
    error = models.TextField(blank=True, verbose_name='Ошибка генерации')
    created_at = models.DateTimeField(auto_now_add=True)
    generated_at = models.DateTimeField(null=True, blank=True, verbose_name='PDF сформирован')

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Сертификат'
        verbose_name_plural = 'Сертификаты'
        constraints = [
            # один сертификат студенту за один курс
            models.UniqueConstraint(fields=['student', 'course'], name='one_certificate_per_student_course'),
        ]

    def __str__(self):
        return f"{self.unique_number} — {self.student_name}"

    def save(self, *args, **kwargs):
        if not self.unique_number:
            self.unique_number = self.generate_number()
        super().save(*args, **kwargs)

    @staticmethod
    def generate_number():
        for _ in range(10):
            number = f"{timezone.now():%Y}-" + ''.join(secrets.choice(NUMBER_ALPHABET) for _ in range(8))
            if not Certificate.objects.filter(unique_number=number).exists():
                return number
        raise RuntimeError('Не удалось создать уникальный номер сертификата.')

    def get_absolute_url(self):
        return reverse('onlinecourse:certificate_detail', kwargs={'certificate_pk': self.pk})

    @property
    def verify_path(self):
        return reverse('onlinecourse:certificate_verify', kwargs={'number': self.unique_number})

    @property
    def is_ready(self):
        return self.status == self.Status.READY and bool(self.file)

    @property
    def is_stuck(self):
        return self.status == self.Status.PENDING and self.created_at < timezone.now() - STUCK_AFTER

    @property
    def file_name(self):
        return os.path.basename(self.file.name) if self.file else ''


ORDER_TTL = timedelta(minutes=30)


class Order(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending', 'Ожидает оплаты'
        PAID = 'paid', 'Оплачен'
        FAILED = 'failed', 'Оплата не прошла'
        REFUNDED = 'refunded', 'Возврат'
        CANCELLED = 'cancelled', 'Отменён'

    student = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                related_name='orders', verbose_name='Студент')
    course = models.ForeignKey('Course', on_delete=models.SET_NULL, null=True, blank=True,
                               related_name='orders', verbose_name='Курс')
    course_title = models.CharField(max_length=250, verbose_name='Название курса')
    amount = models.DecimalField(max_digits=12, decimal_places=2,
                                 validators=[MinValueValidator(Decimal('0.01'))], verbose_name='Сумма')
    currency = models.CharField(max_length=3, default='UZS', verbose_name='Валюта')
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING,
                              db_index=True, verbose_name='Статус')
    price_before_discount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'),
                                                verbose_name='Цена до скидки')
    discount_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'),
                                          verbose_name='Скидка')
    promo_code = models.ForeignKey('PromoCode', on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='orders', verbose_name='Промокод')
    promo_code_text = models.CharField(max_length=50, blank=True, verbose_name='Промокод (снимок)')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Создан')
    paid_at = models.DateTimeField(null=True, blank=True, verbose_name='Оплачен')

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Заказ'
        verbose_name_plural = 'Заказы'
        indexes = [models.Index(fields=['status', 'created_at'])]  # для автоотмены

    def __str__(self):
        return f'Заказ №{self.pk} — {self.course_title}'

    @property
    def expires_at(self):
        return self.created_at + ORDER_TTL

    @property
    def is_expired(self):
        return self.status == self.Status.PENDING and timezone.now() >= self.expires_at

    def save(self, *args, **kwargs):
        if self.promo_code_id:
            self.amount = self.price_before_discount - self.discount_amount
        else:
            self.amount = self.price_before_discount
        super().save(*args, **kwargs)


class Payment(models.Model):
    class Provider(models.TextChoices):
        STUB = 'stub', 'Тестовая оплата'
        STRIPE = 'stripe', 'Банковская карта (Stripe)'
        PAYME = 'payme', 'Payme'
        CLICK = 'click', 'Click'
        UZUM = 'uzum', 'Uzum'

    class Status(models.TextChoices):
        PENDING = 'pending', 'Ожидает оплаты'
        PAID = 'paid', 'Оплачен'
        FAILED = 'failed', 'Не прошёл'
        REFUNDED = 'refunded', 'Возврат'
        CANCELLED = 'cancelled', 'Отменён'

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='payments', verbose_name='Заказ')
    provider = models.CharField(max_length=10, choices=Provider.choices, verbose_name='Провайдер')
    external_id = models.CharField(max_length=120, null=True, blank=True, verbose_name='Внешний ID')
    provider_ref = models.CharField(max_length=120, blank=True, db_index=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2, verbose_name='Сумма')
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING,
                              db_index=True, verbose_name='Статус')
    note = models.CharField(max_length=255, blank=True, verbose_name='Примечание')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    paid_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Платёж'
        verbose_name_plural = 'Платежи'
        constraints = [
            models.UniqueConstraint(fields=['provider', 'external_id'], name='uniq_payment_provider_external'),
        ]

    def __str__(self):
        return f'Платёж №{self.pk} ({self.get_provider_display()}, {self.get_status_display()})'


class PaymentEvent(models.Model):
    provider = models.CharField(max_length=10)
    event_id = models.CharField(max_length=120)
    event_type = models.CharField(max_length=60, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['provider', 'event_id'], name='uniq_payment_event'),
        ]

    def __str__(self):
        return f'{self.provider}:{self.event_id}'


class PromoCode(models.Model):
    class DiscountType(models.TextChoices):
        PERCENT = 'percent', 'Процент (%)'
        FIXED = 'fixed', 'Фиксированная сумма'

    code = models.CharField(max_length=100, unique=True, db_index=True, verbose_name='Код')
    discount_type = models.CharField(max_length=10, choices=DiscountType.choices, default=DiscountType.PERCENT,
                                     verbose_name='Скидка')
    discount_value = models.DecimalField(max_digits=10, decimal_places=2,
                                         validators=[MinValueValidator(Decimal('0.01'))],
                                         verbose_name='Размер скидки')
    limit = models.PositiveIntegerField(
        default=0,
        verbose_name='Лимит использований (0 = без ограничений)',
    )
    valid_to = models.DateTimeField(verbose_name='Действует до', )
    is_active = models.BooleanField(default=True, verbose_name='Активен', )
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                              related_name='promo_codes', verbose_name='Автор')
    course = models.ForeignKey('Course', on_delete=models.CASCADE, null=True, blank=True,
                               related_name='promo_codes', verbose_name='Курс (пусто = все курсы)')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Промокод'
        verbose_name_plural = 'Промокоды'

    def __str__(self):
        value = f'{self.discount_value}%' if self.discount_type == self.DiscountType.PERCENT else f'{self.discount_value}'
        return f'{self.code} ({value})'


class PromoCodeUsage(models.Model):
    promo_code = models.ForeignKey(PromoCode, on_delete=models.PROTECT, related_name='usages')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='promo_usages')
    order = models.ForeignKey(
        Order, on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='promo_usages', verbose_name='Заказ',
    )
    used_at = models.DateTimeField(auto_now_add=True, verbose_name='Когда использован')

    class Meta:
        ordering = ['-used_at']
        verbose_name = 'Использование промокода'
        verbose_name_plural = 'Использования промокодов'
        constraints = [
            models.UniqueConstraint(fields=['promo_code', 'user'], name='uniq_promo_user'), ]

    def __str__(self):
        return f"{self.promo_code.code} → {self.user.username}"


class Notification(models.Model):
    class Kind(models.TextChoices):
        REGISTRATION = 'registration', 'Подтверждение регистрации'
        PAYMENT = 'payment', 'Оплата'
        SUBMISSION = 'submission', 'Проверка задания'
        CERTIFICATE = 'certificate', 'Сертификат'
        MODERATION = 'moderation', 'Решение модератора'
        REMINDER = 'reminder', 'Напоминание'
        MESSAGE = 'message', 'Сообщение от преподавателя'

    class EmailStatus(models.TextChoices):
        NONE = 'none', 'Только на сайте'
        PENDING = 'pending', 'Ожидает отправки'
        SENT = 'sent', 'Отправлено'
        FAILED = 'failed', 'Ошибка отправки'

    ICONS = {
        'registration': '👋', 'payment': '💳', 'submission': '📝', 'certificate': '🏅',
        'moderation': '🛡️', 'reminder': '⏰', 'message': '✉️',
    }
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name='notifications', verbose_name='Получатель')
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                               related_name='sent_notifications', verbose_name='Отправитель')
    kind = models.CharField(max_length=20, choices=Kind.choices, default=Kind.MESSAGE, db_index=True,
                            verbose_name='Тип')
    title = models.CharField(max_length=200, verbose_name='Заголовок')
    text = models.TextField(blank=True, verbose_name='Текст')
    url = models.CharField(max_length=300, blank=True, verbose_name='Ссылка')

    is_read = models.BooleanField(default=False, verbose_name='Прочитано')
    read_at = models.DateTimeField(null=True, blank=True)
    email_status = models.CharField(max_length=10, choices=EmailStatus.choices, default=EmailStatus.NONE,
                                    verbose_name='Письмо')
    email_error = models.CharField(max_length=255, blank=True)
    dedupe_key = models.CharField(max_length=120, null=True, blank=True, unique=True)

    created_at = models.DateTimeField(auto_now_add=True, verbose_name='Создано')

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Уведомление'
        verbose_name_plural = 'Уведомления'
        indexes = [models.Index(fields=['user', 'is_read'])]

    def __str__(self):
        return f'{self.get_kind_display()} → {self.user}: {self.title}'

    @property
    def icon(self):
        return self.ICONS.get(self.kind, '🔔')

    def mark_read(self):
        if not self.is_read:
            self.is_read = True
            self.read_at = timezone.now()
            self.save(update_fields=['is_read', 'read_at'])


class AuditLog(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, verbose_name='Кто')
    change_course = models.ForeignKey(Course, on_delete=models.SET_NULL, null=True, related_name='change_log',
                                      verbose_name='Курс')
    change_order = models.ForeignKey(Order, on_delete=models.SET_NULL, null=True, related_name='change_log',
                                     verbose_name='Заказы')

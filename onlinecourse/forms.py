import re

from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.forms.models import inlineformset_factory
from django.utils import timezone

from .context_processors import get_role
from .models import Course, Category, Module, Lesson, LessonContent, Quiz, Question, AnswerOption, Submission, \
    Assignment, Review, Certificate, PromoCode, Notification, Enrollment
from .notification_services import MAX_RECIPIENTS
from .payment_providers import provider_choices
from .payment_services import get_pending_order
from .promo_services import normalize_code, too_many_attempts, find_promo, check_promo, PromoError, \
    register_failed_attempt


class CategoryForm(forms.ModelForm):
    class Meta:
        model = Category
        fields = (
            'name', 'slug', 'image', 'description',
        )
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-input-category-name'}),
            'slug': forms.TextInput(attrs={'class': 'form-input-category-slug'}),
            'description': forms.Textarea(attrs={'class': 'form-input-category-description'}),
        }
        labels = {
            'name': 'имя',
            'slug': 'URL-идентификатор',
            'image': 'изображение',
            'description': 'Описание',
        }
        error_messages = {
            'slug': {
                'unique': 'Категория с таким URL-идентификатором уже существует',
            },
        }

    def clean_parent(self):
        parent = self.cleaned_data.get('parent')
        if parent and self.instance.pk:
            # нельзя сделать родителем самого себя
            if parent.pk == self.instance.pk:
                raise forms.ValidationError('Категория не может быть родителем самой себе')
            # нельзя сделать родителем своего потомка
            node = parent
            while node is not None:
                if node.pk == self.instance.pk:
                    raise forms.ValidationError('Нельзя выбрать потомка как родителя')
                node = node.parent
        return parent


class CourseForm(forms.ModelForm):
    class Meta:
        model = Course
        fields = (
            'course_name', 'slug', 'description', 'cover',
            'categories', 'language', 'price',
            'status', 'tags',
        )
        widgets = {
            'course_name': forms.TextInput(attrs={'class': 'form-input-course-name'}),
            'slug': forms.TextInput(attrs={'class': 'form-input-course-slug'}),
            'description': forms.Textarea(attrs={'class': 'form-input-course-description', 'rows': 6}),
            'language': forms.TextInput(attrs={'class': 'form-input-course-language'}),
            'price': forms.NumberInput(attrs={'class': 'form-input-course-price', 'step': '0.01'}),
            'tags': forms.Textarea(attrs={'class': 'form-input-course-tags', 'rows': 2}),
        }
        labels = {
            'course_name': 'Название курса',
            'slug': 'URL-идентификатор',
            'description': 'Описание',
            'cover': 'Обложка',
            'categories': 'Категории',
            'language': 'Язык',
            'price': 'Цена (0 = бесплатно)',
            'status': 'Статус',
            'tags': 'Теги (через запятую)',
        }

    def __init__(self, *args, **kwargs):
        self.author = kwargs.pop('author', None)
        super().__init__(*args, **kwargs)
        for field_name in ('categories',):
            self.fields[field_name].widget.attrs['class'] = 'form-input-course-categories'

    def clean_price(self):
        price = self.cleaned_data['price']
        if price < 0:
            raise forms.ValidationError('Цена не может быть отрицательной')
        return price

    def clean_slug(self):
        slug = self.cleaned_data['slug']
        qs = Course.objects.filter(slug=slug)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError('Курс с таким slug уже существует')
        return slug


class ModuleForm(forms.ModelForm):
    class Meta:
        model = Module
        fields = ['name', 'order']
        widgets = {
            'name': forms.TextInput(attrs={
                'class': 'form-input-module-name',
                'placeholder': 'Например: Введение в Python',
            }),
            'order ': forms.NumberInput(attrs={
                'class': 'form-input-module-order',
                'min': 0,
            }),
        }
        labels = {
            'name': 'Имя',
            'order': 'Порядок',
        }


class LessonForm(forms.ModelForm):
    class Meta:
        model = Lesson
        fields = ('name', 'type', 'order', 'duration', 'is_free_preview')
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-input-lesson-name'}),
            'type': forms.Select(attrs={'class': 'form-input-lesson-type'}),
            'order': forms.NumberInput(attrs={'class': 'form-input-lesson-order'}),
            'duration': forms.NumberInput(attrs={'class': 'form-input-lesson-duration'}),
            'is_free_preview': forms.CheckboxInput(
                attrs={'class': 'form-input-lesson-free'}
            ),
        }
        labels = {
            'name': 'Имя',
            'type': 'Тип',
            'order': 'Порядок',
            'duration': 'Длительность',
            'is_free_preview': 'Бесплатный предпросмотр',
        }


class LessonContentForm(forms.ModelForm):
    class Meta:
        model = LessonContent
        fields = ['video_url', 'text_body', 'file']
        widgets = {
            'video_url': forms.URLInput(attrs={
                'class': 'form-input-content-video',
                'placeholder': 'https://youtube.com/watch?v=...',
            }),
            'text_body': forms.Textarea(attrs={
                'class': 'form-input-content-text',
                'rows': 12,
                'placeholder': 'Текст урока в markdown',
            }),
            'file': forms.ClearableFileInput(attrs={
                'class': 'form-input-content-file',
            }),
        }
        labels = {
            'video_url': 'Ссылка на видео',
            'text_body': 'Текст урока',
            'file': 'Вложение',
        }


class QuizForm(forms.ModelForm):
    class Meta:
        model = Quiz
        fields = ('description', 'pass_score', 'max_attempts', 'time_limit_minutes')
        widgets = {
            'description': forms.Textarea(attrs={'rows': 3, 'class': 'form-control'}),
            'pass_score': forms.NumberInput(attrs={'class': 'form-control', 'min': 0, 'max': 100}),
            'max_attempts': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
            'time_limit_minutes': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
        }
        labels = {
            'description': 'Описание',
            'pass_score': 'Проходной балл (%)',
            'max_attempts': 'Максимум попыток (0 = без ограничений)',
            'time_limit_minutes': 'Лимит времени (мин, 0 = без ограничений)',
        }


class QuestionForm(forms.ModelForm):
    class Meta:
        model = Question
        fields = ('text', 'type', 'points', 'order', 'explanation')
        widgets = {
            'text': forms.Textarea(attrs={'rows': 3, 'class': 'form-control-question'}),
            'type': forms.Select(attrs={'class': 'form-control-question-type'}),
            'points': forms.NumberInput(attrs={'class': 'form-control-question-points', 'min': 1}),
            'order': forms.NumberInput(attrs={'class': 'form-control-question-order', 'min': 0}),
            'explanation': forms.Textarea(attrs={'rows': 2, 'class': 'form-control-question-explanation'}),
        }
        labels = {
            'text': 'Текст вопроса',
            'type': 'Тип',
            'points': 'Баллы',
            'order': 'Порядок',
            'explanation': 'Пояснение',
        }


class AnswerOptionForm(forms.ModelForm):
    class Meta:
        model = AnswerOption
        fields = ('text', 'is_correct', 'order')
        widgets = {
            'text': forms.TextInput(attrs={'class': 'form-input-answer-option', 'placeholder': 'Вариант'}),
            'is_correct': forms.CheckboxInput(attrs={'class': 'form-input-answer-option'}),
            'order': forms.NumberInput(attrs={'class': 'form-input-answer-option', 'min': 0}),
        }


AnswerOptionFormSet = inlineformset_factory(
    Question, AnswerOption,
    form=AnswerOptionForm,
    fields=['text', 'is_correct', 'order'],
    extra=3,
    can_delete=True,
    min_num=0,
    validate_min=False,
)


class AssignmentForm(forms.ModelForm):
    class Meta:
        model = Assignment
        fields = ('title', 'description', 'submission_type', 'max_score', 'due_at', 'allow_late')
        widgets = {
            'description': forms.Textarea(attrs={'rows': 6, 'class': 'form-input-assignment'}),
            'due_at': forms.DateTimeInput(attrs={'type': 'datetime-local'}, format='%Y-%m-%dT%H:%M'),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['due_at'].input_formats = ['%Y-%m-%dT%H:%M']
        self.fields['due_at'].help_text = "Можно оставить пустым — тогда срока нет."


class SubmissionForm(forms.ModelForm):
    class Meta:
        model = Submission
        fields = ('text_answer', 'file')
        widgets = {'text_answer': forms.Textarea(attrs={'rows': 8})}

    def __init__(self, *args, assignment, **kwargs):
        super().__init__(*args, **kwargs)
        self.assignment = assignment
        kind = assignment.submission_type
        if kind == Assignment.SubmissionType.TEXT:
            del self.fields['file']
        elif kind == Assignment.SubmissionType.FILE:
            del self.fields['text_answer']

    def clean(self):
        cleaned = super().clean()
        kind = self.assignment.submission_type
        text = (cleaned.get('text_answer') or '').strip()
        has_file = bool(cleaned.get('file'))

        if kind == Assignment.SubmissionType.TEXT and not text:
            raise ValidationError('Напишите ответ.')
        if kind == Assignment.SubmissionType.FILE and not has_file:
            raise ValidationError('Прикрепите файл.')
        if kind == Assignment.SubmissionType.BOTH and not (text or has_file):
            raise ValidationError('Напишите ответ или прикрепите файл.')
        return cleaned


class GradeForm(forms.ModelForm):
    class Meta:
        model = Submission
        fields = ('grade', 'commentary')
        widgets = {'commentary': forms.Textarea(attrs={'rows': 4})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        max_score = self.instance.assignment.max_score
        self.fields['grade'].widget.attrs.update({'min': 0, 'max': max_score})

    def clean_grade(self):
        grade = self.cleaned_data.get('grade')
        max_score = self.instance.assignment.max_score
        if grade is not None and grade > max_score:
            raise ValidationError(f'Оценка не может быть больше {max_score}.')
        return grade


class ReviewForm(forms.ModelForm):
    class Meta:
        model = Review
        fields = ('rating', 'text')
        widgets = {
            'text': forms.Textarea(attrs={
                'rows': 6, 'maxlength': 2000,
                'placeholder': 'Что понравилось, что можно улучшить?',
            }),
        }

    def clean_text(self):
        return (self.cleaned_data.get('text') or '').strip()


class TeacherReplyForm(forms.ModelForm):
    class Meta:
        model = Review
        fields = ('teacher_reply',)
        widgets = {'teacher_reply': forms.Textarea(attrs={'rows': 4, 'maxlength': 1000})}
        labels = {'teacher_reply': 'Ваш ответ'}

    def clean_teacher_reply(self):
        text = (self.cleaned_data.get('teacher_reply') or '').strip()
        if not text:
            raise ValidationError('Напишите ответ.')
        return text


class CertificateForm(forms.Form):
    student = forms.ModelChoiceField(
        queryset=None, label='Студент', empty_label='— выберите студента —',
    )

    def __init__(self, *args, students, **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields['student']
        field.queryset = students
        field.label_from_instance = lambda user: f"{user.get_full_name() or user.username} ({user.username})"


class OrderCreateForm(forms.Form):
    provider = forms.ChoiceField(label='Способ оплаты', widget=forms.RadioSelect, choices=())
    promo_code = forms.CharField(
        label='Промокод', required=False, max_length=50,
        widget=forms.TextInput(attrs={'placeholder': 'Например, SALE2026', 'autocomplete': 'off',
                                      'style': 'text-transform:uppercase'}),
    )

    def __init__(self, *args, user=None, course=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user, self.course = user, course
        choices = provider_choices()
        self.fields['provider'].choices = choices
        if choices:
            self.initial.setdefault('provider', choices[0][0])

    def clean_promo_code(self):
        raw = normalize_code(self.cleaned_data.get('promo_code'))
        if not raw:
            return None
        if too_many_attempts(self.user):
            raise forms.ValidationError('Слишком много неверных попыток. Попробуйте через несколько минут.')
        promo = find_promo(raw)
        try:
            if promo is None:
                raise PromoError('Промокод не найден.')
            check_promo(promo, self.user, self.course,
                        ignore_order=get_pending_order(self.user, self.course))
        except PromoError as exc:
            register_failed_attempt(self.user)
            raise forms.ValidationError(str(exc))
        return promo

    # def __init__(self, *args, **kwargs):
    #     super().__init__(*args, **kwargs)
    #     choices = provider_choices()
    #     self.fields['provider'].choices = choices
    #     if choices:
    #         self.initial.setdefault('provider', choices[0][0])


DT_FORMATS = ['%Y-%m-%dT%H:%M', '%Y-%m-%d %H:%M', '%Y-%m-%dT%H:%M:%S']


class PromoCodeForm(forms.ModelForm):
    class Meta:
        model = PromoCode
        fields = ('code', 'discount_type', 'discount_value', 'limit', 'valid_to', 'is_active', 'course')
        widgets = {  # ← без запятой в конце: с ней это кортеж, а не словарь
            'code': forms.TextInput(attrs={'class': 'form-control', 'style': 'text-transform:uppercase'}),
            'discount_type': forms.RadioSelect(),
            'discount_value': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01', 'min': '0'}),
            'limit': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
            'valid_to': forms.DateTimeInput(attrs={'class': 'form-control', 'type': 'datetime-local'},
                                            format='%Y-%m-%dT%H:%M'),
            'is_active': forms.CheckboxInput(),
            'course': forms.Select(attrs={'class': 'form-control'}),
        }
        labels = {
            'code': 'Код', 'discount_type': 'Тип скидки', 'discount_value': 'Размер скидки',
            'limit': 'Лимит использований (0 = без лимита)', 'valid_to': 'Действует до',
            'is_active': 'Активен', 'course': 'Курс',
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        is_admin = get_role(user) == 'admin'
        self.fields['course'].queryset = (Course.objects.all() if is_admin
                                          else Course.objects.filter(author=user))
        self.fields['course'].required = not is_admin
        self.fields['course'].empty_label = 'Все курсы' if is_admin else '— выберите курс —'
        self.fields['valid_to'].input_formats = DT_FORMATS

    def clean_code(self):
        code = (self.cleaned_data.get('code') or '').strip().upper()
        if not re.fullmatch(r'[A-Z0-9_-]{3,32}', code):
            raise forms.ValidationError('3–32 символа: латинские буквы, цифры, «-» и «_».')
        if PromoCode.objects.filter(code__iexact=code).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError('Такой код уже существует.')
        return code

    def clean_valid_to(self):
        value = self.cleaned_data['valid_to']
        if not self.instance.pk and value <= timezone.now():
            raise forms.ValidationError('Дата окончания должна быть в будущем.')
        return value

    def clean(self):
        cleaned = super().clean()
        kind, value = cleaned.get('discount_type'), cleaned.get('discount_value')
        if value is not None:
            if value <= 0:
                self.add_error('discount_value', 'Размер скидки должен быть больше 0.')
            elif kind == PromoCode.DiscountType.PERCENT and value > 100:
                self.add_error('discount_value', 'Процент не может быть больше 100.')
        return cleaned


class NoticeForm(forms.Form):

    AUDIENCE_ONE, AUDIENCE_COURSE, AUDIENCE_ALL = 'one', 'course', 'all'

    audience = forms.ChoiceField(label='Кому', widget=forms.RadioSelect, choices=())
    student = forms.ModelChoiceField(label='Студент', queryset=None, required=False)
    course = forms.ModelChoiceField(label='Курс', queryset=None, required=False)
    title = forms.CharField(label='Заголовок', max_length=200)
    text = forms.CharField(label='Текст', max_length=2000, widget=forms.Textarea(attrs={'rows': 6}))
    send_email = forms.BooleanField(label='Продублировать письмом', required=False, initial=True)

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        User = get_user_model()
        self.is_admin = get_role(user) == 'admin'
        students = User.objects.filter(role=User.Roles.STUDENT, is_active=True)
        if self.is_admin:
            courses = Course.objects.all()
            choices = [(self.AUDIENCE_ONE, 'Одному студенту'), (self.AUDIENCE_COURSE, 'Всем студентам курса'),
                       (self.AUDIENCE_ALL, 'Всем студентам платформы')]
        else:  # учитель — только своим студентам и своим курсам
            courses = Course.objects.filter(author=user)
            students = students.filter(enrollments__course__author=user).distinct()
            choices = [(self.AUDIENCE_ONE, 'Одному студенту'), (self.AUDIENCE_COURSE, 'Всем студентам курса')]
        self.fields['audience'].choices = choices
        self.fields['audience'].initial = self.AUDIENCE_ONE
        self.fields['student'].queryset = students.order_by('last_name', 'username')
        self.fields['course'].queryset = courses.order_by('course_name')
        self._students = students

    def clean(self):
        cleaned = super().clean()
        audience = cleaned.get('audience')
        if audience == self.AUDIENCE_ONE and not cleaned.get('student') and 'student' not in self.errors:
            self.add_error('student', 'Выберите студента.')
        if audience == self.AUDIENCE_COURSE and not cleaned.get('course') and 'course' not in self.errors:
            self.add_error('course', 'Выберите курс.')
        if audience and not self.errors and self.recipients().count() == 0:
            raise forms.ValidationError('Нет получателей: на выбранном курсе нет студентов.')
        if audience and not self.errors and self.recipients().count() > MAX_RECIPIENTS:
            raise forms.ValidationError(f'Слишком много получателей (максимум {MAX_RECIPIENTS}).')
        return cleaned

    def recipients(self):
        audience = self.cleaned_data.get('audience')
        if audience == self.AUDIENCE_ONE:
            return self._students.filter(pk=self.cleaned_data['student'].pk)
        if audience == self.AUDIENCE_COURSE:
            return self._students.filter(
                enrollments__course=self.cleaned_data['course'],
                enrollments__status__in=[Enrollment.Status.ACTIVE, Enrollment.Status.COMPLETED],
            ).distinct()
        return self._students if self.is_admin else self._students.none()

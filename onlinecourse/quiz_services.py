import unicodedata
from django.db import transaction
from django.http import QueryDict
from django.utils import timezone
from onlinecourse.models import AttemptAnswer, Question, Quiz, QuizAttempt

FINISHED = (QuizAttempt.Status.COMPLETED, QuizAttempt.Status.EXPIRED)


class AttemptNotAllowed(Exception):
    ""



def check_options(question_type, items):

    items = [(t, c) for t, c in items if t and str(t).strip()]
    correct = sum(1 for _, c in items if c)

    if question_type == Question.Type.TEXT:
        return None if items else 'Укажите хотя бы один правильный ответ.'

    if len(items) < 2:
        return 'Нужно минимум два варианта ответа.'
    if question_type == Question.Type.SINGLE and correct != 1:
        return 'Для типа «Один правильный» отметьте ровно один правильный вариант.'
    if question_type == Question.Type.MULTIPLE and correct < 1:
        return 'Отметьте хотя бы один правильный вариант.'
    return None


def validate_options(question_type, rows):
    items = [(r.get('text'), r.get('is_correct')) for r in rows if not r.get('DELETE')]
    return check_options(question_type, items)



def attempts_used(quiz, student):
    return QuizAttempt.objects.filter(quiz=quiz, student=student, status__in=FINISHED).count()


def attempts_left(quiz, student):
    if not quiz.max_attempts:
        return None
    return max(0, quiz.max_attempts - attempts_used(quiz, student))


def normalize(text):
    return ' '.join(unicodedata.normalize('NFKC', text or '').casefold().split())


def grade_question(question, post):

    key = f'q_{question.pk}'
    options = list(question.options.all())

    if question.type == Question.Type.TEXT:
        given = (post.get(key) or '').strip()[:500]
        accepted = {normalize(o.text) for o in options}
        return [], given, bool(given) and normalize(given) in accepted

    valid_ids = {o.pk for o in options}
    chosen = {int(x) for x in post.getlist(key) if x.isdigit()} & valid_ids  # чужие id отбрасываем
    correct = {o.pk for o in options if o.is_correct}

    if question.type == Question.Type.SINGLE:
        ok = len(chosen) == 1 and chosen == correct
    else:
        ok = bool(chosen) and chosen == correct
    return sorted(chosen), '', ok


def finish_attempt(attempt, post=None, *, expire=False):

    post = post if post is not None else QueryDict()

    with transaction.atomic():
        attempt = QuizAttempt.objects.select_for_update().get(pk=attempt.pk)
        if attempt.status != QuizAttempt.Status.IN_PROGRESS:
            return attempt

        quiz = attempt.quiz
        questions = list(quiz.questions.prefetch_related('options'))
        max_score = sum(q.points for q in questions)
        overdue = expire or attempt.is_overdue
        score = 0

        if not overdue:
            for question in questions:
                selected_ids, text, ok = grade_question(question, post)
                answer = AttemptAnswer.objects.create(
                    attempt=attempt, question=question, text_answer=text,
                    is_correct=ok, points_awarded=question.points if ok else 0,
                )
                if selected_ids:
                    answer.selected_options.set(selected_ids)
                if ok:
                    score += question.points

        attempt.score = score
        attempt.max_score = max_score
        attempt.grade = 2 if overdue else quiz.grade_for(score, max_score)
        attempt.passed = (not overdue) and attempt.grade >= 3
        attempt.status = QuizAttempt.Status.EXPIRED if overdue else QuizAttempt.Status.COMPLETED
        # для просроченной попытки «окончанием» считаем момент, когда время истекло
        attempt.completed_at = (attempt.deadline if overdue and attempt.deadline else timezone.now())
        attempt.save()
        return attempt


def close_if_overdue(attempt):
    if attempt.is_overdue:
        return finish_attempt(attempt, expire=True)
    return attempt


def start_attempt(quiz, student):
    with transaction.atomic():
        Quiz.objects.select_for_update().get(pk=quiz.pk)

        active = QuizAttempt.objects.filter(
            quiz=quiz, student=student, status=QuizAttempt.Status.IN_PROGRESS,
        ).first()
        if active:
            if not active.is_overdue:
                return active
            finish_attempt(active, expire=True)

        if not quiz.questions.exists():
            raise AttemptNotAllowed('В этом квизе пока нет вопросов.')
        if attempts_left(quiz, student) == 0:
            raise AttemptNotAllowed('Попытки закончились.')

        return QuizAttempt.objects.create(quiz=quiz, student=student)

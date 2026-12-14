from functools import wraps
from urllib.parse import quote

from django.contrib import messages
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Max
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.text import slugify

from .forms import (
    AdminCategoryForm,
    AdminCourseForm,
    AdminLessonForm,
    AdminModuleForm,
    AdminQuizQuestionForm,
    AdminTagForm,
    AdminTaskForm,
)
from .models import (
    Category,
    Course,
    Lesson,
    Module,
    QuizOption,
    QuizQuestion,
    Submission,
    Tag,
    Task,
    TestCase,
)

_RU_TO_LAT = {
    'а': 'a', 'б': 'b', 'в': 'v', 'г': 'g', 'д': 'd', 'е': 'e', 'ё': 'yo',
    'ж': 'zh', 'з': 'z', 'и': 'i', 'й': 'y', 'к': 'k', 'л': 'l', 'м': 'm',
    'н': 'n', 'о': 'o', 'п': 'p', 'р': 'r', 'с': 's', 'т': 't', 'у': 'u',
    'ф': 'f', 'х': 'kh', 'ц': 'ts', 'ч': 'ch', 'ш': 'sh', 'щ': 'shch',
    'ъ': '', 'ы': 'y', 'ь': '', 'э': 'e', 'ю': 'yu', 'я': 'ya',
}


def _translit_slug(text, fallback):
    translit = ''.join(_RU_TO_LAT.get(ch, ch) for ch in (text or '').lower())
    return slugify(translit) or fallback


def _unique_slug(model_cls, text, fallback, extra_filter=None):
    base = _translit_slug(text, fallback)[:180]
    candidate = base
    idx = 2
    qs = model_cls.objects.filter(**extra_filter) if extra_filter else model_cls.objects.all()
    while qs.filter(slug=candidate).exists():
        candidate = f"{base}-{idx}"
        idx += 1
    return candidate


def admin_required(view_func):
    """Allow access only to authenticated staff/superuser accounts."""
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            login_url = reverse('login')
            return redirect(f"{login_url}?next={quote(request.get_full_path())}")
        if not request.user.is_staff:
            messages.error(request, "Доступ к панели управления разрешён только администраторам.")
            return redirect('home')
        return view_func(request, *args, **kwargs)
    return _wrapped


@admin_required
def admin_dashboard_view(request):
    stats = {
        'tasks': Task.objects.count(),
        'courses': Course.objects.count(),
        'lessons': Lesson.objects.count(),
        'quizzes': QuizQuestion.objects.count(),
        'users': User.objects.count(),
        'submissions': Submission.objects.count(),
    }
    recent_tasks = Task.objects.select_related('language', 'category').order_by('-id')[:6]
    recent_quizzes = QuizQuestion.objects.select_related('lesson__module__course').order_by('-id')[:6]
    recent_courses = Course.objects.select_related('language').order_by('-id')[:6]
    return render(request, 'learning/manage/dashboard.html', {
        'stats': stats,
        'recent_tasks': recent_tasks,
        'recent_quizzes': recent_quizzes,
        'recent_courses': recent_courses,
        'active_tab': 'dashboard',
    })


@admin_required
def admin_task_create_view(request):
    next_number = (Task.objects.aggregate(m=Max('number'))['m'] or 0) + 1
    test_rows = [{'input': '', 'output': '', 'hidden': False}]

    if request.method == 'POST':
        form = AdminTaskForm(request.POST)
        inputs = request.POST.getlist('test_input')
        outputs = request.POST.getlist('test_output')
        hiddens = set(request.POST.getlist('test_hidden'))

        parsed_rows = []
        for idx in range(max(len(inputs), len(outputs))):
            inp = inputs[idx] if idx < len(inputs) else ''
            out = outputs[idx] if idx < len(outputs) else ''
            is_hidden = str(idx) in hiddens
            if inp.strip() or out.strip():
                parsed_rows.append({'input': inp, 'output': out, 'hidden': is_hidden})

        if parsed_rows:
            test_rows = parsed_rows

        valid_tests = [r for r in parsed_rows if r['output'].strip() != '']
        if not valid_tests:
            form.add_error(None, "Добавьте хотя бы один тест-кейс с ожидаемым выводом.")

        if form.is_valid() and valid_tests:
            with transaction.atomic():
                task = form.save(commit=False)
                task.slug = _unique_slug(Task, task.title, f"task-{task.number}")
                task.save()
                form.save_m2m()
                for order, row in enumerate(valid_tests):
                    TestCase.objects.create(
                        task=task,
                        input_data=row['input'],
                        expected_output=row['output'],
                        is_hidden=row['hidden'],
                        order=order,
                    )
            messages.success(request, f"Задача «{task.title}» создана ({len(valid_tests)} тест-кейсов)!")
            return redirect('task_detail', slug=task.slug)
    else:
        form = AdminTaskForm(initial={'number': next_number})

    return render(request, 'learning/manage/task_form.html', {
        'form': form,
        'test_rows': test_rows,
        'active_tab': 'task',
    })


@admin_required
def admin_quiz_create_view(request):
    option_rows = [
        {'text': '', 'is_correct': True},
        {'text': '', 'is_correct': False},
        {'text': '', 'is_correct': False},
        {'text': '', 'is_correct': False},
    ]

    if request.method == 'POST':
        form = AdminQuizQuestionForm(request.POST)
        texts = request.POST.getlist('option_text')
        correct_indices = set(request.POST.getlist('option_correct'))

        parsed_options = []
        for idx, text in enumerate(texts):
            clean_text = text.strip()
            if clean_text:
                parsed_options.append({'text': clean_text, 'is_correct': str(idx) in correct_indices})

        if parsed_options:
            option_rows = parsed_options

        if len(parsed_options) < 2:
            form.add_error(None, "Добавьте минимум два варианта ответа.")
        elif not any(opt['is_correct'] for opt in parsed_options):
            form.add_error(None, "Отметьте хотя бы один правильный вариант ответа.")

        if form.is_valid() and len(parsed_options) >= 2 and any(opt['is_correct'] for opt in parsed_options):
            with transaction.atomic():
                question = form.save()
                for order, opt in enumerate(parsed_options):
                    QuizOption.objects.create(
                        question=question,
                        text=opt['text'],
                        is_correct=opt['is_correct'],
                        order=order,
                    )
            messages.success(request, f"Вопрос квиза добавлен в урок «{question.lesson.title}»!")
            return redirect(
                'lesson_detail',
                course_slug=question.lesson.module.course.slug,
                lesson_slug=question.lesson.slug,
            )
    else:
        form = AdminQuizQuestionForm()

    return render(request, 'learning/manage/quiz_form.html', {
        'form': form,
        'option_rows': option_rows,
        'active_tab': 'quiz',
    })


@admin_required
def admin_course_manage_view(request):
    course_form = AdminCourseForm(prefix='course')
    module_form = AdminModuleForm(prefix='module')
    lesson_form = AdminLessonForm(prefix='lesson')

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'create_course':
            course_form = AdminCourseForm(request.POST, prefix='course')
            if course_form.is_valid():
                course = course_form.save(commit=False)
                course.slug = _unique_slug(Course, course.title, "course")
                course.save()
                messages.success(request, f"Курс «{course.title}» создан! Теперь добавьте в него модуль.")
                return redirect('admin_courses')
        elif action == 'create_module':
            module_form = AdminModuleForm(request.POST, prefix='module')
            if module_form.is_valid():
                module = module_form.save()
                messages.success(request, f"Модуль «{module.title}» добавлен в курс «{module.course.title}»!")
                return redirect('admin_courses')
        elif action == 'create_lesson':
            lesson_form = AdminLessonForm(request.POST, prefix='lesson')
            if lesson_form.is_valid():
                lesson = lesson_form.save(commit=False)
                lesson.slug = _unique_slug(
                    Lesson, lesson.title, "lesson", extra_filter={'module': lesson.module}
                )
                lesson.save()
                messages.success(request, f"Урок «{lesson.title}» создан!")
                return redirect(
                    'lesson_detail',
                    course_slug=lesson.module.course.slug,
                    lesson_slug=lesson.slug,
                )

    courses = Course.objects.select_related('language').prefetch_related('modules__lessons').order_by('order', 'id')
    return render(request, 'learning/manage/courses.html', {
        'course_form': course_form,
        'module_form': module_form,
        'lesson_form': lesson_form,
        'courses': courses,
        'active_tab': 'courses',
    })


@admin_required
def admin_taxonomy_manage_view(request):
    category_form = AdminCategoryForm(prefix='cat')
    tag_form = AdminTagForm(prefix='tag')

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'create_category':
            category_form = AdminCategoryForm(request.POST, prefix='cat')
            if category_form.is_valid():
                category = category_form.save(commit=False)
                category.slug = _unique_slug(
                    Category, category.name, "category", extra_filter={'language': category.language}
                )
                category.save()
                messages.success(request, f"Категория «{category.name}» создана!")
                return redirect('admin_taxonomy')
        elif action == 'create_tag':
            tag_form = AdminTagForm(request.POST, prefix='tag')
            if tag_form.is_valid():
                tag = tag_form.save(commit=False)
                tag.slug = _unique_slug(Tag, tag.name, "tag")
                tag.save()
                messages.success(request, f"Тег «{tag.name}» создан!")
                return redirect('admin_taxonomy')

    categories = Category.objects.select_related('language').order_by('language__order', 'order')
    tags = Tag.objects.order_by('name')
    return render(request, 'learning/manage/taxonomy.html', {
        'category_form': category_form,
        'tag_form': tag_form,
        'categories': categories,
        'tags': tags,
        'active_tab': 'taxonomy',
    })

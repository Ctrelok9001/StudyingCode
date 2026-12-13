from django.db.models import Count

from .models import (
    Achievement,
    Course,
    CourseCertificate,
    Submission,
    UserAchievement,
    UserQuizAttempt,
)


ACHIEVEMENT_SPECS = [
    {
        'slug': 'first-solve',
        'title': 'Первый шаг',
        'description': 'Решите свою первую практическую задачу',
        'icon': 'fa-solid fa-flag-checkered',
        'color': 'emerald',
        'xp_reward': 15,
        'order': 1,
    },
    {
        'slug': 'first-try',
        'title': 'С первого раза',
        'description': 'Сдайте задачу со статусом Accepted с первой попытки',
        'icon': 'fa-solid fa-crosshairs',
        'color': 'sky',
        'xp_reward': 20,
        'order': 2,
    },
    {
        'slug': 'five-solved',
        'title': 'Мастер практики',
        'description': 'Решите 5 различных практических задач',
        'icon': 'fa-solid fa-code',
        'color': 'indigo',
        'xp_reward': 30,
        'order': 3,
    },
    {
        'slug': 'quiz-master',
        'title': 'Знаток теории',
        'description': 'Дайте верный ответ на мини-квиз в учебном уроке',
        'icon': 'fa-solid fa-brain',
        'color': 'amber',
        'xp_reward': 10,
        'order': 4,
    },
    {
        'slug': 'streak-3',
        'title': 'В ритме кода',
        'description': 'Поддерживайте серию активности 3 дня подряд',
        'icon': 'fa-solid fa-fire',
        'color': 'orange',
        'xp_reward': 20,
        'order': 5,
    },
    {
        'slug': 'streak-7',
        'title': 'Неделя в огне',
        'description': 'Поддерживайте серию активности 7 дней подряд',
        'icon': 'fa-solid fa-bolt',
        'color': 'rose',
        'xp_reward': 50,
        'order': 6,
    },
    {
        'slug': 'course-graduate',
        'title': 'Выпускник',
        'description': 'Завершите курс и получите именной сертификат',
        'icon': 'fa-solid fa-graduation-cap',
        'color': 'purple',
        'xp_reward': 40,
        'order': 7,
    },
]


def ensure_achievements_exist():
    existing = {a.slug: a for a in Achievement.objects.all()}
    for spec in ACHIEVEMENT_SPECS:
        if spec['slug'] not in existing:
            obj, _ = Achievement.objects.get_or_create(
                slug=spec['slug'],
                defaults={
                    'title': spec['title'],
                    'description': spec['description'],
                    'icon': spec['icon'],
                    'color': spec['color'],
                    'xp_reward': spec['xp_reward'],
                    'order': spec['order'],
                },
            )
            existing[obj.slug] = obj
    return existing


def _has_first_try_solve(user):
    task_stats = (
        Submission.objects.filter(user=user)
        .values('task_id')
        .annotate(total=Count('id'))
    )
    single_attempt_task_ids = [item['task_id'] for item in task_stats if item['total'] == 1]
    if not single_attempt_task_ids:
        return False
    return Submission.objects.filter(
        user=user,
        task_id__in=single_attempt_task_ids,
        status='accepted',
    ).exists()


def check_and_award_achievements(user):
    if not user or not user.is_authenticated:
        return []

    achievements_map = ensure_achievements_exist()
    already_unlocked = set(
        UserAchievement.objects.filter(user=user).values_list('achievement__slug', flat=True)
    )

    solved_count = (
        Submission.objects.filter(user=user, status='accepted')
        .values('task_id')
        .distinct()
        .count()
    )
    profile = getattr(user, 'profile', None)
    streak = profile.streak_days if profile else 1

    eligible_slugs = []
    if 'first-solve' not in already_unlocked and solved_count >= 1:
        eligible_slugs.append('first-solve')
    if 'five-solved' not in already_unlocked and solved_count >= 5:
        eligible_slugs.append('five-solved')
    if 'first-try' not in already_unlocked and solved_count >= 1 and _has_first_try_solve(user):
        eligible_slugs.append('first-try')
    if 'quiz-master' not in already_unlocked and UserQuizAttempt.objects.filter(user=user, is_passed=True).exists():
        eligible_slugs.append('quiz-master')
    if 'streak-3' not in already_unlocked and streak >= 3:
        eligible_slugs.append('streak-3')
    if 'streak-7' not in already_unlocked and streak >= 7:
        eligible_slugs.append('streak-7')
    if 'course-graduate' not in already_unlocked:
        has_cert = CourseCertificate.objects.filter(user=user).exists()
        if not has_cert:
            has_cert = any(c.is_completed_by(user) for c in Course.objects.filter(is_published=True))
        if has_cert:
            eligible_slugs.append('course-graduate')

    newly_awarded = []
    for slug in eligible_slugs:
        ach = achievements_map.get(slug)
        if not ach:
            continue
        _, created = UserAchievement.objects.get_or_create(user=user, achievement=ach)
        if created:
            if profile and ach.xp_reward > 0:
                profile.add_xp(ach.xp_reward)
            newly_awarded.append({
                'slug': ach.slug,
                'title': ach.title,
                'description': ach.description,
                'icon': ach.icon,
                'color': ach.color,
                'xp_reward': ach.xp_reward,
            })

    return newly_awarded

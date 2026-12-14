import datetime
import json
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from .forms import UserProfileUpdateForm, UserRegistrationForm
from .models import (
    Achievement,
    Category,
    Course,
    CourseCertificate,
    Language,
    Lesson,
    LessonProgress,
    Module,
    QuizOption,
    QuizQuestion,
    Submission,
    Tag,
    Task,
    TaskHintUnlock,
    TestCase as TaskTestCase,
    UserAchievement,
    UserProfile,
    UserQuizAttempt,
)
from .runner import (
    MAX_CODE_LENGTH,
    analyze_code_safety,
    execute_python_code,
    format_python_code,
    normalize_output,
    run_test_cases,
    validate_code_preflight,
)


class ModelsTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="tester", password="secret123", email="tester@example.com")
        self.language = Language.objects.create(name="Python", slug="python")
        self.category = Category.objects.create(language=self.language, name="Основы", slug="basics")
        self.task = Task.objects.create(
            language=self.language,
            category=self.category,
            number=1,
            title="Сумма",
            slug="sum-task",
            difficulty="easy",
            description="Сложите два числа",
            xp_reward=25,
        )

    def test_profile_created_via_signal_and_levels(self):
        profile = self.user.profile
        self.assertIsInstance(profile, UserProfile)
        self.assertEqual(profile.level, 1)
        self.assertEqual(profile.level_progress, 0)

        profile.add_xp(145)
        self.assertEqual(profile.xp, 145)
        self.assertEqual(profile.level, 2)
        self.assertEqual(profile.level_progress, 45)

    def test_profile_streak_logic(self):
        profile = self.user.profile
        today = timezone.now().date()

        profile.last_activity_date = today - datetime.timedelta(days=1)
        profile.streak_days = 3
        profile.save()
        profile.add_xp(10)
        self.assertEqual(profile.streak_days, 4)

        profile.last_activity_date = today - datetime.timedelta(days=5)
        profile.save()
        profile.add_xp(10)
        self.assertEqual(profile.streak_days, 1)

        profile.last_activity_date = timezone.now() - datetime.timedelta(days=1)
        profile.streak_days = 2
        profile.add_xp(5)
        self.assertEqual(profile.streak_days, 3)

    def test_task_acceptance_rate(self):
        self.assertEqual(self.task.acceptance_rate, 100.0)

        Submission.objects.create(
            user=self.user, task=self.task, code="print(1)", status="accepted", tests_passed=1, tests_total=1
        )
        Submission.objects.create(
            user=self.user, task=self.task, code="print(2)", status="wrong_answer", tests_passed=0, tests_total=1
        )
        Submission.objects.create(
            user=self.user, task=self.task, code="print(3)", status="accepted", tests_passed=1, tests_total=1
        )
        self.assertEqual(self.task.total_submissions_count, 3)
        self.assertEqual(self.task.accepted_submissions_count, 2)
        self.assertEqual(self.task.acceptance_rate, 66.7)

    def test_course_completion_check(self):
        course = Course.objects.create(language=self.language, title="Python Start", slug="python-start", description="Desc")
        self.assertFalse(course.is_completed_by(self.user))

        module = Module.objects.create(course=course, title="Модуль 1", order=1)
        lesson1 = Lesson.objects.create(module=module, title="Урок 1", slug="l1", content="Text", order=1)
        lesson2 = Lesson.objects.create(module=module, title="Урок 2", slug="l2", content="Text", order=2)

        LessonProgress.objects.create(user=self.user, lesson=lesson1, completed=True)
        self.assertFalse(course.is_completed_by(self.user))

        LessonProgress.objects.create(user=self.user, lesson=lesson2, completed=True)
        self.assertTrue(course.is_completed_by(self.user))


class FormsTestCase(TestCase):
    def setUp(self):
        self.existing = User.objects.create_user(
            username="ExistingUser",
            email="existing@example.com",
            password="password123",
            first_name="Иван",
        )

    def test_registration_form_valid_and_duplicates(self):
        valid_form = UserRegistrationForm(data={
            "username": "new_coder",
            "first_name": "Анна",
            "email": "anna@example.com",
            "password": "strongpassword",
            "password_confirm": "strongpassword",
        })
        self.assertTrue(valid_form.is_valid())

        mismatch_form = UserRegistrationForm(data={
            "username": "another",
            "email": "another@example.com",
            "password": "password1",
            "password_confirm": "password2",
        })
        self.assertFalse(mismatch_form.is_valid())
        self.assertIn("password_confirm", mismatch_form.errors)

        dup_form = UserRegistrationForm(data={
            "username": "existinguser",
            "email": "EXISTING@example.com",
            "password": "strongpassword",
            "password_confirm": "strongpassword",
        })
        self.assertFalse(dup_form.is_valid())
        self.assertIn("username", dup_form.errors)
        self.assertIn("email", dup_form.errors)

    def test_profile_update_form_saves_user_and_profile(self):
        other = User.objects.create_user(username="other", email="other@example.com", password="password123")
        form = UserProfileUpdateForm(
            data={"first_name": "Иван Обновленный", "email": "new_ivan@example.com", "bio": "Изучаю Django"},
            instance=self.existing.profile,
        )
        self.assertTrue(form.is_valid())
        form.save()

        self.existing.refresh_from_db()
        self.existing.profile.refresh_from_db()
        self.assertEqual(self.existing.first_name, "Иван Обновленный")
        self.assertEqual(self.existing.email, "new_ivan@example.com")
        self.assertEqual(self.existing.profile.bio, "Изучаю Django")

        bad_email_form = UserProfileUpdateForm(
            data={"first_name": "Иван", "email": other.email, "bio": "Bio"},
            instance=self.existing.profile,
        )
        self.assertFalse(bad_email_form.is_valid())
        self.assertIn("email", bad_email_form.errors)


class RunnerTestCase(TestCase):
    def setUp(self):
        self.language = Language.objects.create(name="Python", slug="python")
        self.task = Task.objects.create(
            language=self.language,
            number=10,
            title="Удвоение",
            slug="double-num",
            description="Выведите 2*x",
        )
        self.test1 = TaskTestCase.objects.create(
            task=self.task, input_data="5\n", expected_output="10", is_hidden=False, order=1
        )
        self.test2 = TaskTestCase.objects.create(
            task=self.task, input_data="12\n", expected_output="24", is_hidden=True, order=2
        )

    def test_ast_safety_analyzer(self):
        self.assertEqual(analyze_code_safety("import math\nprint(math.sqrt(9))"), (True, ""))

        unsafe_samples = [
            "import os\nos.system('dir')",
            "from subprocess import Popen",
            "eval('2 + 2')",
            "exec('x = 1')",
            "__import__('os')",
            "import shutil\nshutil.rmtree('/')",
        ]
        for sample in unsafe_samples:
            safe, msg = analyze_code_safety(sample)
            self.assertFalse(safe, msg=f"Should block: {sample}")
            self.assertTrue(len(msg) > 0)

    def test_preflight_validation(self):
        self.assertIsNone(validate_code_preflight("print('ok')"))

        syntax_err = validate_code_preflight("def broken(")
        self.assertIsNotNone(syntax_err)
        self.assertEqual(syntax_err["status"], "syntax_error")

        indent_err = validate_code_preflight("if True:\nprint(1)")
        self.assertIsNotNone(indent_err)
        self.assertEqual(indent_err["status"], "syntax_error")

        oversized_err = validate_code_preflight("a = 1\n" * (MAX_CODE_LENGTH // 5 + 10))
        self.assertIsNotNone(oversized_err)
        self.assertEqual(oversized_err["status"], "runtime_error")

        sec_err = validate_code_preflight("import os")
        self.assertIsNotNone(sec_err)
        self.assertEqual(sec_err["status"], "security_error")

    def test_execute_python_code_scenarios(self):
        res_ok = execute_python_code("name = input()\nprint(f'Привет, {name}!')", stdin_data="Мир\n")
        self.assertTrue(res_ok["success"])
        self.assertEqual(res_ok["status"], "ok")
        self.assertEqual(res_ok["stdout"].strip(), "Привет, Мир!")

        res_rt = execute_python_code("print(1 / 0)")
        self.assertFalse(res_rt["success"])
        self.assertEqual(res_rt["status"], "runtime_error")
        self.assertIn("ZeroDivisionError", res_rt["stderr"])

        res_to = execute_python_code("while True:\n    pass", timeout=0.3)
        self.assertFalse(res_to["success"])
        self.assertEqual(res_to["status"], "timeout")

        res_sec = execute_python_code("import os")
        self.assertFalse(res_sec["success"])
        self.assertEqual(res_sec["status"], "security_error")

    def test_format_python_code_and_normalize(self):
        ok, formatted = format_python_code("def  f(a,b):\n  return a+b")
        self.assertTrue(ok)
        self.assertEqual(formatted, "def f(a, b):\n    return a + b")

        ok_err, _ = format_python_code("def broken(:")
        self.assertFalse(ok_err)

        self.assertEqual(normalize_output("  hello   \nworld  \r\n"), "hello\nworld")

    def test_run_test_cases_accepted_wrong_and_hidden(self):
        tests = list(self.task.test_cases.all().order_by("order"))

        res_pass = run_test_cases("x = int(input())\nprint(x * 2)", tests)
        self.assertEqual(res_pass["status"], "accepted")
        self.assertEqual(res_pass["tests_passed"], 2)
        self.assertEqual(res_pass["total_tests"], 2)
        self.assertEqual(res_pass["test_results"][1]["input"], "")
        self.assertEqual(res_pass["test_results"][1]["expected"], "")

        res_fail = run_test_cases("x = int(input())\nprint(10)", tests)
        self.assertEqual(res_fail["status"], "wrong_answer")
        self.assertEqual(res_fail["tests_passed"], 1)
        self.assertFalse(res_fail["test_results"][1]["passed"])
        self.assertEqual(res_fail["test_results"][1]["actual"], "")

        res_syntax = run_test_cases("def oops(", tests)
        self.assertEqual(res_syntax["status"], "syntax_error")
        self.assertEqual(res_syntax["tests_passed"], 0)
        self.assertEqual(len(res_syntax["test_results"]), 1)


class ViewsAndAPITestCase(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(username="student1", email="s1@example.com", password="password123", first_name="Студент")
        self.other_user = User.objects.create_user(username="student2", email="s2@example.com", password="password123", first_name="Олег")

        self.language = Language.objects.create(name="Python", slug="python", is_active=True)
        self.category = Category.objects.create(language=self.language, name="Базовый Python", slug="basic")
        self.tag_str = Tag.objects.create(name="Строки", slug="strings", color="emerald")
        self.tag_math = Tag.objects.create(name="Математика", slug="math", color="indigo")

        self.task = Task.objects.create(
            language=self.language,
            category=self.category,
            number=1,
            title="Приветствие",
            slug="hello-test",
            difficulty="easy",
            description="Выведите Привет",
            initial_code="print('')",
            hints="Используйте функцию print()",
            reference_solution="print('Привет')",
            xp_reward=20,
        )
        self.task.tags.add(self.tag_str, self.tag_math)
        TaskTestCase.objects.create(task=self.task, input_data="", expected_output="Привет", is_hidden=False, order=1)

        self.task_no_hint = Task.objects.create(
            language=self.language,
            category=self.category,
            number=2,
            title="Квадрат",
            slug="square-test",
            difficulty="medium",
            description="Возведите в квадрат",
            hints="",
            xp_reward=30,
        )
        self.task_no_hint.tags.add(self.tag_math)

        self.course = Course.objects.create(
            language=self.language, title="Курс Python", slug="course-py", description="Описание", is_published=True
        )
        self.module = Module.objects.create(course=self.course, title="Модуль 1", order=1)
        self.lesson1 = Lesson.objects.create(
            module=self.module, title="Урок 1", slug="lesson-1", content="Теория 1", task=self.task, order=1, xp_reward=15
        )
        self.lesson2 = Lesson.objects.create(
            module=self.module, title="Урок 2", slug="lesson-2", content="Теория 2", order=2, xp_reward=15
        )
        self.quiz = QuizQuestion.objects.create(
            lesson=self.lesson1, question="Что выведет print(2+2)?", explanation="2 + 2 = 4", order=1, xp_reward=5
        )
        self.opt_wrong = QuizOption.objects.create(question=self.quiz, text="22", is_correct=False, order=1)
        self.opt_right = QuizOption.objects.create(question=self.quiz, text="4", is_correct=True, order=2)

    def test_public_pages_status_200(self):
        for url in [
            reverse("home"),
            reverse("task_list"),
            reverse("task_detail", args=[self.task.slug]),
            reverse("courses_list"),
            reverse("course_detail", args=[self.course.slug]),
            reverse("playground"),
            reverse("leaderboard"),
        ]:
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, msg=f"URL failed: {url}")

    def test_registration_login_logout_and_profile_update(self):
        reg_resp = self.client.post(reverse("register"), {
            "username": "fresh_user",
            "first_name": "Новичок",
            "email": "fresh@example.com",
            "password": "password123",
            "password_confirm": "password123",
        })
        self.assertRedirects(reg_resp, reverse("dashboard"))
        fresh_user = User.objects.get(username="fresh_user")
        self.assertEqual(fresh_user.profile.xp, 25)

        self.client.logout()
        login_resp = self.client.post(reverse("login"), {"username": "fresh_user", "password": "password123"})
        self.assertRedirects(login_resp, reverse("dashboard"))

        prof_resp = self.client.post(reverse("profile"), {
            "first_name": "Новое Имя",
            "email": "fresh_updated@example.com",
            "bio": "Люблю Python",
            "avatar": "robot",
        })
        self.assertRedirects(prof_resp, reverse("profile"))
        fresh_user.refresh_from_db()
        fresh_user.profile.refresh_from_db()
        self.assertEqual(fresh_user.first_name, "Новое Имя")
        self.assertEqual(fresh_user.email, "fresh_updated@example.com")
        self.assertEqual(fresh_user.profile.bio, "Люблю Python")
        self.assertEqual(fresh_user.profile.avatar, "robot")
        self.assertEqual(fresh_user.profile.avatar_meta["icon"], "fa-solid fa-robot")

    def test_task_list_filters_and_no_n_plus_one(self):
        resp_tag = self.client.get(reverse("task_list"), {"tag": "math"})
        self.assertEqual(resp_tag.status_code, 200)
        tasks_in_ctx = resp_tag.context["tasks_list"]
        self.assertEqual(len(tasks_in_ctx), 2)

        resp_q_num = self.client.get(reverse("task_list"), {"q": "2"})
        self.assertEqual([item["task"].id for item in resp_q_num.context["tasks_list"]], [self.task_no_hint.id])

        with self.assertNumQueries(6):
            self.client.get(reverse("task_list"))

        for i in range(3, 13):
            Task.objects.create(
                language=self.language, category=self.category, number=i, title=f"Task {i}", slug=f"task-{i}", description="D"
            )

        with self.assertNumQueries(6):
            self.client.get(reverse("task_list"))

    def test_run_and_format_code_api(self):
        run_resp = self.client.post(
            reverse("api_run_code"),
            data=json.dumps({"code": "print(input())", "stdin": "Тест"}),
            content_type="application/json",
        )
        self.assertEqual(run_resp.status_code, 200)
        run_data = run_resp.json()
        self.assertTrue(run_data["success"])
        self.assertEqual(run_data["stdout"].strip(), "Тест")

        fmt_resp = self.client.post(
            reverse("api_format_code"),
            data=json.dumps({"code": "x=1+2"}),
            content_type="application/json",
        )
        self.assertEqual(fmt_resp.status_code, 200)
        self.assertEqual(fmt_resp.json()["code"], "x = 1 + 2")

    def test_submit_task_and_community_solutions_flow(self):
        Submission.objects.create(
            user=self.other_user,
            task=self.task,
            code="print('Привет')",
            status="accepted",
            tests_passed=1,
            tests_total=1,
            execution_time_ms=15,
        )

        self.client.force_login(self.user)

        comm_locked = self.client.get(reverse("api_community_solutions", args=[self.task.slug]))
        self.assertEqual(comm_locked.status_code, 403)

        wrong_resp = self.client.post(
            reverse("api_submit_task", args=[self.task.slug]),
            data=json.dumps({"code": "print('Пока')"}),
            content_type="application/json",
        )
        self.assertEqual(wrong_resp.status_code, 200)
        self.assertEqual(wrong_resp.json()["status"], "wrong_answer")
        self.assertEqual(self.user.profile.xp, 0)

        ok_resp = self.client.post(
            reverse("api_submit_task", args=[self.task.slug]),
            data=json.dumps({"code": "print('Привет')"}),
            content_type="application/json",
        )
        self.assertEqual(ok_resp.status_code, 200)
        ok_data = ok_resp.json()
        self.assertTrue(ok_data["success"])
        self.assertTrue(ok_data["is_first_accepted"])
        self.assertEqual(ok_data["xp_gained"], 20)
        self.assertTrue(any(a["slug"] == "first-solve" for a in ok_data["new_achievements"]))

        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.xp, 35)

        ok_repeat = self.client.post(
            reverse("api_submit_task", args=[self.task.slug]),
            data=json.dumps({"code": "print('Привет')"}),
            content_type="application/json",
        )
        self.assertFalse(ok_repeat.json()["is_first_accepted"])
        self.assertEqual(ok_repeat.json()["xp_gained"], 0)

        comm_open = self.client.get(reverse("api_community_solutions", args=[self.task.slug]))
        self.assertEqual(comm_open.status_code, 200)
        self.assertEqual(len(comm_open.json()["solutions"]), 1)

    def test_unlock_hint_api(self):
        unauth_resp = self.client.post(reverse("api_unlock_hint", args=[self.task.slug]))
        self.assertEqual(unauth_resp.status_code, 401)

        self.client.force_login(self.user)
        no_xp_resp = self.client.post(reverse("api_unlock_hint", args=[self.task.slug]))
        self.assertEqual(no_xp_resp.status_code, 400)

        no_hint_resp = self.client.post(reverse("api_unlock_hint", args=[self.task_no_hint.slug]))
        self.assertEqual(no_hint_resp.status_code, 400)

        self.user.profile.xp = 15
        self.user.profile.save()
        unlock_resp = self.client.post(reverse("api_unlock_hint", args=[self.task.slug]))
        self.assertEqual(unlock_resp.status_code, 200)
        self.assertEqual(unlock_resp.json()["user_xp"], 10)
        self.assertTrue(TaskHintUnlock.objects.filter(user=self.user, task=self.task).exists())

        repeat_resp = self.client.post(reverse("api_unlock_hint", args=[self.task.slug]))
        self.assertEqual(repeat_resp.status_code, 200)
        self.assertEqual(repeat_resp.json()["user_xp"], 10)

    def test_quiz_and_course_certificate_flow(self):
        self.client.force_login(self.user)

        cert_early = self.client.get(reverse("course_certificate", args=[self.course.slug]))
        self.assertRedirects(cert_early, reverse("course_detail", args=[self.course.slug]))

        wrong_quiz = self.client.post(
            reverse("api_check_quiz"),
            data=json.dumps({"question_id": self.quiz.id, "option_id": self.opt_wrong.id}),
            content_type="application/json",
        )
        self.assertEqual(wrong_quiz.status_code, 200)
        self.assertFalse(wrong_quiz.json()["is_correct"])
        self.assertEqual(wrong_quiz.json()["xp_gained"], 0)

        right_quiz = self.client.post(
            reverse("api_check_quiz"),
            data=json.dumps({"question_id": self.quiz.id, "option_id": self.opt_right.id}),
            content_type="application/json",
        )
        self.assertEqual(right_quiz.status_code, 200)
        self.assertTrue(right_quiz.json()["is_correct"])
        self.assertEqual(right_quiz.json()["xp_gained"], 5)
        self.assertTrue(UserQuizAttempt.objects.filter(user=self.user, question=self.quiz, is_passed=True).exists())

        self.client.get(reverse("lesson_detail", args=[self.course.slug, self.lesson1.slug]))
        self.client.get(reverse("lesson_detail", args=[self.course.slug, self.lesson2.slug]))

        cert_ok = self.client.get(reverse("course_certificate", args=[self.course.slug]))
        self.assertEqual(cert_ok.status_code, 200)
        self.assertTrue(CourseCertificate.objects.filter(user=self.user, course=self.course).exists())
        self.assertTrue(UserAchievement.objects.filter(user=self.user, achievement__slug="quiz-master").exists())
        self.assertTrue(UserAchievement.objects.filter(user=self.user, achievement__slug="course-graduate").exists())

    def test_home_daily_task_and_playground_prefill(self):
        home_resp = self.client.get(reverse("home"))
        self.assertEqual(home_resp.status_code, 200)
        self.assertIsNotNone(home_resp.context["daily_task"])
        self.assertEqual(home_resp.context["courses"].count(), 1)
        self.assertEqual(home_resp.context["categories"].count(), 1)
        self.assertContains(home_resp, self.course.title)

        pg_resp = self.client.get(reverse("playground"), {"code": "print(42)"})
        self.assertEqual(pg_resp.status_code, 200)
        self.assertEqual(pg_resp.context["default_code"], "print(42)")

    def test_task_list_difficulty_and_status_filters(self):
        self.client.force_login(self.user)
        Submission.objects.create(
            user=self.user, task=self.task, code="print('Привет')", status="accepted", tests_passed=1, tests_total=1
        )

        easy_resp = self.client.get(reverse("task_list"), {"difficulty": "easy"})
        self.assertEqual([item["task"].id for item in easy_resp.context["tasks_list"]], [self.task.id])

        solved_resp = self.client.get(reverse("task_list"), {"status": "solved"})
        self.assertEqual([item["task"].id for item in solved_resp.context["tasks_list"]], [self.task.id])
        self.assertEqual(solved_resp.context["solved_count"], 1)
        self.assertEqual(solved_resp.context["total_tasks"], 2)
        self.assertEqual(solved_resp.context["progress_pct"], 50)

        new_resp = self.client.get(reverse("task_list"), {"status": "new"})
        self.assertEqual([item["task"].id for item in new_resp.context["tasks_list"]], [self.task_no_hint.id])

    def test_profile_heatmap_progress_and_achievements(self):
        self.client.force_login(self.user)
        self.user.profile.streak_days = 7
        self.user.profile.save()
        Submission.objects.create(
            user=self.user, task=self.task, code="print('Привет')", status="accepted", tests_passed=1, tests_total=1
        )

        prof_resp = self.client.get(reverse("profile"))
        self.assertEqual(prof_resp.status_code, 200)
        self.assertEqual(len(prof_resp.context["heatmap_weeks"]), 12)
        self.assertGreaterEqual(prof_resp.context["total_recent_actions"], 1)
        self.assertEqual(len(prof_resp.context["difficulty_stats"]), 3)
        self.assertGreaterEqual(len(prof_resp.context["category_stats"]), 1)

        unlocked_slugs = set(
            UserAchievement.objects.filter(user=self.user).values_list("achievement__slug", flat=True)
        )
        self.assertIn("first-solve", unlocked_slugs)
        self.assertIn("first-try", unlocked_slugs)
        self.assertIn("streak-3", unlocked_slugs)
        self.assertIn("streak-7", unlocked_slugs)


class AdminManageViewsTests(TestCase):
    def setUp(self):
        self.student = User.objects.create_user(username="student_u", password="password123")
        self.admin = User.objects.create_user(
            username="admin_u", password="password123", is_staff=True, is_superuser=True
        )
        self.lang = Language.objects.create(name="Python", slug="python")
        self.category = Category.objects.create(language=self.lang, name="Основы", slug="osnovy")
        self.course = Course.objects.create(language=self.lang, title="Старт", slug="start", description="О курсе")
        self.module = Module.objects.create(course=self.course, title="Модуль 1", order=1)
        self.lesson = Lesson.objects.create(module=self.module, title="Урок 1", slug="urok-1", content="Текст")

    def test_admin_access_control(self):
        resp_anon = self.client.get(reverse("admin_dashboard"))
        self.assertEqual(resp_anon.status_code, 302)
        self.assertIn(reverse("login"), resp_anon.url)

        self.client.force_login(self.student)
        resp_student = self.client.get(reverse("admin_dashboard"))
        self.assertEqual(resp_student.status_code, 302)
        self.assertEqual(resp_student.url, reverse("home"))

        self.client.force_login(self.admin)
        for name in ("admin_dashboard", "admin_task_create", "admin_quiz_create", "admin_courses", "admin_taxonomy"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200)

    def test_admin_create_task_and_quiz(self):
        self.client.force_login(self.admin)

        task_resp = self.client.post(reverse("admin_task_create"), {
            "language": self.lang.id,
            "category": self.category.id,
            "number": 10,
            "title": "Сумма чисел",
            "difficulty": "easy",
            "xp_reward": 25,
            "description": "Сложите два числа",
            "initial_code": "a, b = map(int, input().split())\n",
            "test_input": ["2 3", "10 5"],
            "test_output": ["5", "15"],
            "test_hidden": ["1"],
        })
        self.assertEqual(task_resp.status_code, 302)
        task = Task.objects.get(title="Сумма чисел")
        self.assertEqual(task.slug, "summa-chisel")
        self.assertEqual(task.test_cases.count(), 2)
        self.assertEqual(task.test_cases.filter(is_hidden=True).count(), 1)

        quiz_resp = self.client.post(reverse("admin_quiz_create"), {
            "lesson": self.lesson.id,
            "question": "Что выведет print(2 + 2)?",
            "explanation": "2 + 2 = 4",
            "xp_reward": 10,
            "order": 1,
            "option_text": ["3", "4", "5"],
            "option_correct": ["1"],
        })
        self.assertEqual(quiz_resp.status_code, 302)
        q = QuizQuestion.objects.get(lesson=self.lesson)
        self.assertEqual(q.options.count(), 3)
        self.assertEqual(q.options.get(is_correct=True).text, "4")

    def test_admin_create_course_module_lesson_and_taxonomy(self):
        self.client.force_login(self.admin)

        self.client.post(reverse("admin_courses"), {
            "action": "create_course",
            "course-language": self.lang.id,
            "course-title": "Новый курс",
            "course-level": "novice",
            "course-estimated_time": "1 час",
            "course-xp_total": 100,
            "course-order": 2,
            "course-description": "Описание",
            "course-is_published": "on",
        })
        new_course = Course.objects.get(title="Новый курс")

        self.client.post(reverse("admin_courses"), {
            "action": "create_module",
            "module-course": new_course.id,
            "module-title": "Введение",
            "module-order": 1,
        })
        new_module = Module.objects.get(course=new_course, title="Введение")

        lesson_resp = self.client.post(reverse("admin_courses"), {
            "action": "create_lesson",
            "lesson-module": new_module.id,
            "lesson-title": "Первый урок",
            "lesson-order": 1,
            "lesson-xp_reward": 15,
            "lesson-content": "Теория",
        })
        self.assertEqual(lesson_resp.status_code, 302)
        self.assertTrue(Lesson.objects.filter(module=new_module, title="Первый урок").exists())

        self.client.post(reverse("admin_taxonomy"), {
            "action": "create_category",
            "cat-language": self.lang.id,
            "cat-name": "Словари",
            "cat-order": 3,
        })
        self.client.post(reverse("admin_taxonomy"), {
            "action": "create_tag",
            "tag-name": "Алгоритмы",
            "tag-color": "emerald",
        })
        self.assertTrue(Category.objects.filter(name="Словари").exists())
        self.assertTrue(Tag.objects.filter(name="Алгоритмы").exists())

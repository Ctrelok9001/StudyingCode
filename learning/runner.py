import ast
import logging
import os
import subprocess
import sys
import time


logger = logging.getLogger(__name__)

MAX_CODE_LENGTH = 50000

FORBIDDEN_MODULES = {
    "os", "subprocess", "shutil", "socket", "urllib", "requests",
    "http", "ftplib", "smtplib", "telnetlib", "pty", "commands",
    "multiprocessing", "threading", "ctypes", "winreg", "msvcrt",
    "posix", "pwd", "spwd", "grp", "crypt", "termios", "resource",
    "importlib", "pickle", "shelve", "marshal", "webbrowser",
    "tempfile", "platform"
}

FORBIDDEN_FUNCTIONS = {
    "eval", "exec", "__import__", "compile"
}

FORBIDDEN_METHODS = ("system", "popen", "spawn", "fork", "execv", "execve")

_UTF8_ENV = {
    **os.environ,
    "PYTHONIOENCODING": "utf-8",
    "PYTHONUTF8": "1",
}


def _analyze_ast_safety(tree: ast.AST) -> tuple[bool, str]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root_pkg = alias.name.split('.')[0]
                if root_pkg in FORBIDDEN_MODULES:
                    return False, f"Импорт модуля '{alias.name}' заблокирован системой безопасности."
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                root_pkg = node.module.split('.')[0]
                if root_pkg in FORBIDDEN_MODULES:
                    return False, f"Импорт из модуля '{node.module}' заблокирован системой безопасности."
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                if node.func.id in FORBIDDEN_FUNCTIONS:
                    return False, f"Вызов функции '{node.func.id}()' заблокирован системой безопасности."
            elif isinstance(node.func, ast.Attribute):
                if node.func.attr in FORBIDDEN_METHODS:
                    return False, f"Вызов системного метода '{node.func.attr}()' заблокирован."
    return True, ""


def analyze_code_safety(code: str) -> tuple[bool, str]:
    try:
        tree = ast.parse(code)
    except (SyntaxError, IndentationError):
        return True, ""
    return _analyze_ast_safety(tree)


def _format_syntax_error(err: SyntaxError) -> str:
    err_name = type(err).__name__
    line_num = err.lineno or 1
    source_line = (err.text or "").rstrip("\r\n")
    pointer = ""
    if err.offset and err.offset > 0:
        pointer = "\n  " + (" " * (err.offset - 1)) + "^"
    line_preview = f"\n  {source_line}{pointer}" if source_line else ""
    return f'File "solution.py", line {line_num}{line_preview}\n{err_name}: {err.msg}'


def validate_code_preflight(code: str) -> dict | None:
    if not isinstance(code, str):
        return {
            "success": False,
            "status": "runtime_error",
            "stdout": "",
            "stderr": "Некорректный формат исходного кода.",
            "duration_ms": 0,
            "message": "Некорректный формат исходного кода."
        }

    if len(code) > MAX_CODE_LENGTH:
        msg = f"Превышен допустимый размер кода ({MAX_CODE_LENGTH} символов)."
        return {
            "success": False,
            "status": "runtime_error",
            "stdout": "",
            "stderr": msg,
            "duration_ms": 0,
            "message": msg
        }

    try:
        tree = ast.parse(code)
    except SyntaxError as err:
        return {
            "success": False,
            "status": "syntax_error",
            "stdout": "",
            "stderr": _format_syntax_error(err),
            "duration_ms": 0,
            "message": "Синтаксическая ошибка в коде"
        }

    is_safe, security_msg = _analyze_ast_safety(tree)
    if not is_safe:
        return {
            "success": False,
            "status": "security_error",
            "stdout": "",
            "stderr": security_msg,
            "duration_ms": 0,
            "message": security_msg
        }

    return None


def format_python_code(code: str) -> tuple[bool, str]:
    if not code or not code.strip():
        return True, ""
    try:
        tree = ast.parse(code)
        formatted = ast.unparse(tree)
        return True, formatted
    except Exception as e:
        return False, str(e)


def decode_output(raw_bytes: bytes) -> str:
    if not raw_bytes:
        return ""
    for enc in ("utf-8", "cp1251", "cp866"):
        try:
            return raw_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("utf-8", errors="replace")


def execute_python_code(
    code: str,
    stdin_data: str = "",
    timeout: float = 3.0,
    skip_preflight: bool = False
) -> dict:
    if not skip_preflight:
        preflight_err = validate_code_preflight(code)
        if preflight_err is not None:
            return preflight_err

    start_time = time.perf_counter()
    process = None

    try:
        process = subprocess.Popen(
            [sys.executable, "-X", "utf8", "-I", "-s", "-c", code],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=_UTF8_ENV
        )
        stdin_bytes = stdin_data.encode("utf-8") if isinstance(stdin_data, str) else stdin_data
        stdout_bytes, stderr_bytes = process.communicate(input=stdin_bytes, timeout=timeout)
        stdout = decode_output(stdout_bytes)
        stderr = decode_output(stderr_bytes)
        duration_ms = int((time.perf_counter() - start_time) * 1000)

        if process.returncode != 0:
            if "SyntaxError" in stderr or "IndentationError" in stderr:
                return {
                    "success": False,
                    "status": "syntax_error",
                    "stdout": stdout,
                    "stderr": stderr,
                    "duration_ms": duration_ms,
                    "message": "Синтаксическая ошибка в коде"
                }
            return {
                "success": False,
                "status": "runtime_error",
                "stdout": stdout,
                "stderr": stderr,
                "duration_ms": duration_ms,
                "message": "Ошибка во время выполнения (Runtime Error)"
            }

        return {
            "success": True,
            "status": "ok",
            "stdout": stdout,
            "stderr": stderr,
            "duration_ms": duration_ms,
            "message": "Код успешно выполнен"
        }

    except subprocess.TimeoutExpired:
        if process is not None:
            process.kill()
            try:
                process.communicate(timeout=1.0)
            except Exception:
                pass
        duration_ms = int((time.perf_counter() - start_time) * 1000)
        logger.warning("Execution timeout after %.2fs", timeout)
        return {
            "success": False,
            "status": "timeout",
            "stdout": "",
            "stderr": f"Превышен лимит времени выполнения ({timeout} сек.)",
            "duration_ms": duration_ms,
            "message": "Time Limit Exceeded"
        }
    except Exception as e:
        duration_ms = int((time.perf_counter() - start_time) * 1000)
        logger.exception("Runner system error: %s", e)
        return {
            "success": False,
            "status": "runtime_error",
            "stdout": "",
            "stderr": str(e),
            "duration_ms": duration_ms,
            "message": f"Системная ошибка: {e}"
        }


def normalize_output(text: str) -> str:
    lines = [line.rstrip() for line in text.strip().splitlines()]
    return "\n".join(lines)


def _make_test_result(
    index: int,
    is_hidden: bool,
    passed: bool,
    status: str,
    input_data: str,
    expected: str,
    actual: str,
    error: str,
    duration_ms: int
) -> dict:
    return {
        "index": index,
        "is_hidden": is_hidden,
        "passed": passed,
        "status": status,
        "input": "" if is_hidden else input_data,
        "expected": "" if is_hidden else expected,
        "actual": "" if is_hidden else actual,
        "error": error,
        "duration_ms": duration_ms
    }


def run_test_cases(code: str, test_cases) -> dict:
    results = []
    tests_passed = 0
    total_time_ms = 0
    overall_status = "accepted"
    first_error_msg = ""
    total_tests = len(test_cases)

    preflight_err = validate_code_preflight(code)
    if preflight_err is not None:
        overall_status = preflight_err["status"]
        first_error_msg = preflight_err["stderr"] or preflight_err["message"]
        if total_tests > 0:
            first_test = test_cases[0]
            results.append(_make_test_result(
                index=1,
                is_hidden=first_test.is_hidden,
                passed=False,
                status=preflight_err["status"],
                input_data=first_test.input_data or "",
                expected=normalize_output(first_test.expected_output or ""),
                actual="",
                error=preflight_err["stderr"],
                duration_ms=0
            ))
        return {
            "status": overall_status,
            "tests_passed": 0,
            "total_tests": total_tests,
            "duration_ms": 0,
            "error_message": first_error_msg,
            "test_results": results
        }

    for index, test in enumerate(test_cases, 1):
        input_data = test.input_data or ""
        expected = normalize_output(test.expected_output or "")

        exec_res = execute_python_code(code, stdin_data=input_data, skip_preflight=True)
        total_time_ms += exec_res["duration_ms"]

        if not exec_res["success"]:
            overall_status = exec_res["status"]
            first_error_msg = exec_res["stderr"] or exec_res["message"]
            results.append(_make_test_result(
                index=index,
                is_hidden=test.is_hidden,
                passed=False,
                status=exec_res["status"],
                input_data=input_data,
                expected=expected,
                actual=exec_res["stdout"],
                error=exec_res["stderr"],
                duration_ms=exec_res["duration_ms"]
            ))
            break

        actual = normalize_output(exec_res["stdout"])
        if actual == expected:
            tests_passed += 1
            results.append(_make_test_result(
                index=index,
                is_hidden=test.is_hidden,
                passed=True,
                status="ok",
                input_data=input_data,
                expected=expected,
                actual=actual,
                error="",
                duration_ms=exec_res["duration_ms"]
            ))
        else:
            overall_status = "wrong_answer"
            first_error_msg = f"Тест #{index}: Несовпадение вывода"
            results.append(_make_test_result(
                index=index,
                is_hidden=test.is_hidden,
                passed=False,
                status="wrong_answer",
                input_data=input_data,
                expected=expected,
                actual=actual,
                error="Вывод не совпадает с ожидаемым",
                duration_ms=exec_res["duration_ms"]
            ))
            break

    if tests_passed == total_tests and total_tests > 0:
        overall_status = "accepted"

    return {
        "status": overall_status,
        "tests_passed": tests_passed,
        "total_tests": total_tests,
        "duration_ms": total_time_ms,
        "error_message": first_error_msg,
        "test_results": results
    }

"""Простая задача по коду через FreeLLMAPI напрямую, с проверкой тестами (гибрид, 26.10.2026).

1. Первая попытка — сразу несколькими моделями (--models или цепочка «code» из fl-models.json, по --parallel
   штук одновременно): каждый ответ проверяется, берётся первый, прошедший проверку.
2. Если не прошёл ни один — дальше исправляет модель лучшего варианта (меньше упавших тестов): получает вывод
   ошибки и свои файлы, до --tries попыток всего; сбой связи — следующая модель цепочки.
Модель не видит проект: всё нужное передаётся в задаче, образцы — --context (текст целиком),
интерфейсы модулей проекта — --symbols (только сигнатуры, докстринги и константы, без тел функций).

Пример:
  python fl-code.py --task задача.md --out C:\\...\\scratchpad\\job --files util.py,test_util.py ^
                    --test "python -m pytest -q test_util.py" --python C:\\...\\.venv\\Scripts\\python.exe ^
                    --symbols C:\\...\\src\\geometry.py,C:\\...\\src\\export.py

Итог: код возврата 0 — проверка прошла, 1 — нет; запись в delegation-reports с пометкой «не проверено Claude»
и строка в fl-metrics.csv. Файлы пишутся только в --out и только с именами из --files.
"""
from __future__ import annotations

import argparse
import queue
import os
import re
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fl_common import FreeLLMAPIDown, ask, log_metric, models_for, signatures, write_report  # noqa: E402

LATE_WAIT = 60   # с: сколько ждать остальные модели первой попытки после первого ответа
FILE_BLOCK = re.compile(r"###\s*FILE:\s*`?([^\s`]+)`?\s*\n+```[\w+-]*\n(.*?)```", re.S)
ANY_BLOCK = re.compile(r"```[\w+-]*\n(.*?)```", re.S)
SYSTEM = ("Ты опытный разработчик. Верни КАЖДЫЙ файл целиком в таком виде:\n### FILE: имя_файла\n```язык\n"
          "...код...\n```\nТолько файлы из списка, без пояснений между ними. Комментарии и докстринги по-русски. "
          "В тестах ожидаемые значения считай по шагам, вручную, по данным теста. Рассуждения не пиши. В конце — "
          "раздел «## Отчёт помощника»: что сделано, в чём не уверен (2–4 строки).")
FIX = ("Проверка `{test}` не прошла:\n```\n{check}\n```\nНайди причину (ошибка может быть и в коде, и в ожидаемых "
       "значениях тестов — пересчитай их вручную) и верни ВСЕ файлы целиком снова.")


def parse_files(text: str, names: list[str]) -> dict[str, str]:
    found = {os.path.basename(n): code for n, code in FILE_BLOCK.findall(text)}
    files = {n: found[n] for n in names if n in found}
    if len(files) < len(names):   # модель забыла заголовки: блоки по порядку, если их столько же
        blocks = ANY_BLOCK.findall(text)
        if len(blocks) == len(names):
            files = dict(zip(names, blocks))
    return files


def run_check(cmd: str, cwd: str, py: str | None, timeout: int) -> tuple[bool, str]:
    if py:
        cmd = re.sub(r"^python(\.exe)?\b", lambda _m: f'"{py}"', cmd)   # лямбда: обратные косые пути — как есть
    try:
        r = subprocess.run(cmd, shell=True, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, f"проверка не уложилась в {timeout} с"
    return r.returncode == 0, (r.stdout + "\n" + r.stderr).strip()[-4000:]


def badness(check: str) -> int:
    """Насколько плох вариант: упавшие тесты + ошибки; нет файлов или сбор не прошёл — очень плохо."""
    if check.startswith("в ответе нет файлов") or "error" in check.lower() and "passed" not in check:
        return 10_000
    nums = {k: int(v) for v, k in re.findall(r"(\d+) (failed|error|errors|passed)", check)}
    return nums.get("failed", 0) + nums.get("error", 0) + nums.get("errors", 0)


def try_answer(text: str, names: list[str], out: str, a) -> tuple[bool, str]:
    files = parse_files(text, names)
    missing = [x for x in names if x not in files]
    if missing:
        return False, f"в ответе нет файлов: {', '.join(missing)}"
    for name, code in files.items():
        with open(os.path.join(out, name), "w", encoding="utf-8") as fh:
            fh.write(code)
    return run_check(a.test, a.cwd or out, a.python, a.timeout)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--task", required=True, help="файл с текстом задачи (UTF-8)")
    ap.add_argument("--out", required=True, help="папка, куда писать файлы")
    ap.add_argument("--files", required=True, help="имена файлов через запятую, например util.py,test_util.py")
    ap.add_argument("--test", required=True, help="команда проверки, например «python -m pytest -q test_util.py»")
    ap.add_argument("--cwd", help="где запускать проверку (по умолчанию --out)")
    ap.add_argument("--context", default="", help="файлы-образцы через запятую: модель увидит их текст")
    ap.add_argument("--symbols", default="", help="модули проекта (.py) через запятую: модель увидит их сигнатуры")
    ap.add_argument("--python", help="python.exe для команды проверки (заменяет слово python в её начале)")
    ap.add_argument("--tries", type=int, default=3, help="попыток всего (первая — параллельная)")
    ap.add_argument("--model", default="", help="одна модель (замеры); иначе --models / цепочка «code»")
    ap.add_argument("--models", default="", help="модели через запятую для первой попытки")
    ap.add_argument("--parallel", type=int, default=3, help="сколько моделей в первой попытке")
    ap.add_argument("--timeout", type=int, default=600, help="предел времени проверки, с")
    ap.add_argument("--tag", default="", help="метка задачи для журнала метрик")
    ap.add_argument("--no-report", action="store_true", help="не писать отчёт в delegation-reports (замеры)")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    names = [n.strip() for n in a.files.split(",") if n.strip()]
    if any(os.path.basename(n) != n for n in names):
        raise SystemExit("--files: только имена файлов, без папок")
    chain = [a.model] if a.model else ([m.strip() for m in a.models.split(",") if m.strip()] or models_for("code"))
    out = os.path.abspath(a.out)
    os.makedirs(out, exist_ok=True)
    task = open(a.task, encoding="utf-8").read()
    ctx = []
    for f in [c.strip() for c in a.context.split(",") if c.strip()]:
        with open(f, encoding="utf-8", errors="replace") as fh:
            ctx.append(f"### Образец: {os.path.basename(f)}\n```\n{fh.read()[:12000]}\n```")
    for f in [c.strip() for c in a.symbols.split(",") if c.strip()]:
        ctx.append(f"### Интерфейс модуля проекта {os.path.basename(f)} (только сигнатуры)\n```python\n"
                   f"{signatures(f)}\n```")
    prompt = (f"{task}\n\nФайлы, которые нужно вернуть: {', '.join(names)}.\n"
              f"Проверка, которая должна пройти: `{a.test}`.\n" + "\n".join(ctx))
    base = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]
    t0, log, ok, check = time.time(), [], False, ""

    # 1. первая попытка — несколько моделей сразу; ответы проверяются по мере прихода, медленных не ждём
    first = chain[:max(1, a.parallel)]
    box: queue.Queue = queue.Queue()

    def call(m: str) -> None:
        try:
            box.put(ask(base, m))
        except RuntimeError as e:
            box.put(e)

    for m in first:   # потоки-демоны: процесс не ждёт медленную модель после удачного ответа
        threading.Thread(target=call, args=(m,), daemon=True).start()
    best, answers = None, []   # best — (плохость, ответ, вывод проверки)
    first_at = None
    for _ in first:
        # после первого ответа остальных ждём не дольше LATE_WAIT с: 28.10 зависший провайдер (poolside) держал
        # всю задачу 5 мин, хотя два ответа уже были и можно было переходить к исправлению
        try:
            left = None if first_at is None else max(1.0, LATE_WAIT - (time.time() - first_at))
            r = box.get(timeout=left)
        except queue.Empty:
            log.append(f"попытка 1: остальные модели не ответили за {LATE_WAIT} с после первой — не ждём")
            print(log[-1], flush=True)
            break
        first_at = first_at or time.time()
        if isinstance(r, Exception):
            log.append(f"попытка 1: {r}")
            print(log[-1], flush=True)
            continue
        answers.append(r)
        ok, check = try_answer(r["text"], names, out, a)
        log_metric("fl-code-cand", r.get("requested") or r["model"], ok, r["seconds"], 1, a.tag,
                   f"via {r.get('via') or '?'}")
        log.append(f"попытка 1: модель {r.get('requested') or r['model']}, {r['seconds']} с, "
                   f"проверка {'прошла' if ok else 'не прошла'}")
        print(log[-1], flush=True)
        if ok:
            break
        if best is None or badness(check) < best[0]:
            best = (badness(check), r, check)
    # 2. исправление лучшего варианта
    if not ok and best is not None:
        _, r, check = best
        try_answer(r["text"], names, out, a)   # вернуть в папку лучший вариант
        messages = [*base, {"role": "assistant", "content": r["text"]},
                    {"role": "user", "content": FIX.format(test=a.test, check=check)}]
        first_model = r.get("requested") or r["model"]
        order = [first_model, *[m for m in chain if m != first_model]]
        down = False
        for n in range(2, a.tries + 1):
            fixed = None
            for m in list(order):
                try:
                    fixed = ask(messages, model=m)
                    break
                except FreeLLMAPIDown as e:
                    log.append(f"попытка {n}: {e}")
                    down = True
                    break
                except RuntimeError as e:
                    log.append(f"попытка {n} ({m}): {e}")
                    order.remove(m)   # не спрашивать упавшую модель снова на следующей попытке
            if fixed is None or down:
                break
            ok, check = try_answer(fixed["text"], names, out, a)
            log.append(f"попытка {n}: модель {fixed.get('requested') or fixed['model']}, {fixed['seconds']} с, "
                       f"проверка {'прошла' if ok else 'не прошла'}")
            print(log[-1], flush=True)
            if ok:
                break
            messages += [{"role": "assistant", "content": fixed["text"]},
                         {"role": "user", "content": FIX.format(test=a.test, check=check)}]
    elif not answers:
        check = "ни одна модель не ответила"

    sec = time.time() - t0
    rounds = max([int(x.split()[1].rstrip(":")) for x in log if re.match(r"попытка \d+:", x)] or [0])
    status = (f"выполнено (проверка прошла, попытка {rounds})" if ok
              else f"ПРОВАЛ (проверка не прошла, попыток {rounds})")
    body = "\n".join(log) + f"\n\nФайлы: {', '.join(os.path.join(out, x) for x in names)}\n\nПоследняя проверка:\n```\n{check[-3000:]}\n```"
    used = sorted({m.split("модель ")[1].split(",")[0] for m in log if "модель " in m}) or chain[:1]
    log_metric("fl-code", ",".join(used), ok, sec, rounds, a.tag)
    rep = "не записан (--no-report)" if a.no_report else write_report("fl-code", status, out, sec, task, body)
    print(f"{status}; {round(sec)} с; отчёт: {rep}")
    print(f"вывод проверки (конец):\n{check[-1500:]}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

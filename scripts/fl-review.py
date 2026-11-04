"""Первичный обзор диффа через FreeLLMAPI напрямую, по частям, с проверкой замечаний второй моделью.

Дифф делится по файлам, большие файлы — по кускам (hunk) не длиннее --chunk строк; части отправляются
параллельно (--parallel). Каждую часть смотрит модель обзора (цепочка «review» из fl-models.json), затем её
замечания проверяет другая модель (цепочка «verify»): в отчёт идут только подтверждённые («ДА»), отклонённые —
в файл .raw.md. Модели видят только дифф, не проект: замечания — повод посмотреть (Claude проверяет каждое).

Пример:
  python fl-review.py --cwd C:\\Users\\<имя>\\Documents\\3D\\проект --out C:\\...\\scratchpad\\review.md
  python fl-review.py --diff изменения.diff --focus "потоки и Streamlit" --out review.md
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import os
import re
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fl_common import FreeLLMAPIDown, ask, log_metric, models_for, parse_chain, write_report  # noqa: E402

SYSTEM = ("Ты строгий ревьюер кода. Тебе дан кусок диффа. Найди только НАСТОЯЩИЕ дефекты: ошибки логики, "
          "необработанные исключения, гонки потоков, утечки данных, неверные пути, неверные граничные случаи. "
          "Стиль, имена и форматирование не обсуждай. Строка замечания: `файл:строка — HIGH|MEDIUM|LOW — проблема "
          "— как исправить` (строку бери из заголовка @@ +N). Не больше 6 замечаний. Если дефектов нет — ответь "
          "ровно «замечаний нет». Пиши по-русски. Рассуждения не пиши — только строки замечаний.")
VERIFY = ("Ты проверяешь замечания другого ревьюера. Дан кусок диффа и пронумерованные замечания. Для КАЖДОГО "
          "ответь одной строкой: `N. ДА — почему`, если по коду этого куска это действительно дефект, или "
          "`N. НЕТ — почему`, если замечание ложное, надуманное или не следует из кода. Только эти строки, по-русски.")
HUNK = re.compile(r"^@@ ", re.M)
_VERIFY_LOCK = threading.Lock()
_SYSTEM = SYSTEM            # инструкция обзора этого запуска (load_system)
# строка замечания: «файл:строка — HIGH — …»; рассуждения модели («Смотрю дифф…») в отчёт не попадают
FINDING = re.compile(r"^\s*[-*\d.)]*\s*`?([\w./\\-]+:\d+)`?\s*[—–-]+\s*\**(HIGH|MEDIUM|LOW)\**\s*[—–-]+\s*(.+)$",
                     re.M)
VERDICT = re.compile(r"^\s*\**(\d+)[.)]\**\s*\**(ДА|НЕТ)\b\**\s*[—–:-]*\s*(.*)$", re.M | re.I)


def findings(text: str) -> list[str]:
    """Только строки замечаний нужного формата, без повторов."""
    out = []
    for loc, sev, rest in FINDING.findall(text):
        line = f"{loc} — {sev} — {rest.strip()}"
        if line not in out:
            out.append(line)
    return out


NEAR_LINES = 3      # замечание дальше этого от строк диффа — модель выдумала номер
DUP_LINES = 2       # два замечания так близко в одном файле — одно и то же


def diff_lines(text: str) -> dict[str, set[int]]:
    """Имя файла (без папок) → номера строк нового файла, которые видны в диффе (+ и контекст)."""
    out: dict[str, set[int]] = {}
    cur, n = None, 0
    for line in text.splitlines():
        m = re.match(r"^\+\+\+ b/(\S+)", line)
        if m:
            cur = os.path.basename(m.group(1))
            out.setdefault(cur, set())
            continue
        m = re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)", line)
        if m:
            n = int(m.group(1))
            continue
        if cur and n and line.startswith(("+", " ")):
            out[cur].add(n)
            n += 1
    return out


def clean_findings(found: list[str], text: str) -> tuple[list[str], list[str]]:
    """Отсев замечаний без модели (одинаково для любой модели обзора) → (оставленные, отброшенные).

    * вместо имени файла модель написала «файл» или чужое имя, а в куске один файл — имя подставляется;
    * файла или строки (±NEAR_LINES) нет в диффе — номер выдуман, замечание отбрасывается;
    * повтор: то же место (±DUP_LINES) уже есть — отбрасывается.
    Замер 02.11.2026 на 619 ответах review-bench: балл 0,3747 → 0,3774, ни один случай не ухудшился.
    """
    lines = diff_lines(text)
    only = next(iter(lines)) if len(lines) == 1 else None
    kept, dropped, seen = [], [], []
    for f in found:
        m = re.match(r"([\w./\\-]+):(\d+)(.*)$", f, re.S)
        if not m or not lines:
            kept.append(f)
            continue
        name, num, rest = os.path.basename(m.group(1)), int(m.group(2)), m.group(3)
        if name not in lines and only:
            name, f = only, f"{only}:{num}{rest}"
        if name not in lines or not any(abs(num - k) <= NEAR_LINES for k in lines[name]):
            dropped.append(f"{f} [нет в диффе]")
            continue
        if any(s == name and abs(n - num) <= DUP_LINES for s, n in seen):
            dropped.append(f"{f} [повтор]")
            continue
        seen.append((name, num))
        kept.append(f)
    return kept, dropped


def split_diff(text: str, chunk: int) -> list[tuple[str, str]]:
    """[(файл, кусок диффа)]: по файлам; большой файл — по группам hunk не длиннее chunk строк."""
    parts = []
    for block in re.split(r"(?m)^(?=diff --git )", text):
        if not block.strip():
            continue
        m = re.match(r"diff --git a/(\S+) b/(\S+)", block)
        name = m.group(2) if m else "?"
        head, *hunks = HUNK.split(block)
        hunks = ["@@ " + h for h in hunks]
        cur = head
        for h in hunks or [""]:
            if cur != head and len((cur + h).splitlines()) > chunk:
                parts.append((name, cur))
                cur = head
            cur += h
        parts.append((name, cur))
    return parts


def ask_chain(messages: list[dict], chain: list[str], **kw) -> dict:
    """Ответ первой модели цепочки, которая ответила (сбой связи — следующая)."""
    last: Exception | None = None
    for m in chain:
        try:
            return ask(messages, model=m, **kw)
        except FreeLLMAPIDown:
            raise   # сервер выключен — остальные модели цепочки тоже не ответят
        except RuntimeError as e:
            last = e
    raise RuntimeError(str(last))


def without(chain: list[str], model: str) -> list[str]:
    """Цепочка проверки, где модель обзора стоит последней: замечание должна проверять другая модель
    (раньше при сбое gpt-oss обзор делала qwen3.8-max — и она же первой проверяла свои замечания)."""
    return [m for m in chain if m != model] + [m for m in chain if m == model]


PROMPT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "review-prompt")
PROMPT_FILES = ("systemprompt.md", "guardrails.md", "LongTermMEMORY.md")


def load_system(folder: str | None) -> str:
    """Инструкция обзора: тексты обвязки из папки (обучается Harness², review-bench/review_h2.py) или
    встроенная SYSTEM. Без --harness берётся принятая версия из review-prompt/, если она есть."""
    folder = folder or (PROMPT_DIR if os.path.isfile(os.path.join(PROMPT_DIR, PROMPT_FILES[0])) else None)
    if not folder:
        return SYSTEM
    parts = []
    for name in PROMPT_FILES:
        path = os.path.join(folder, name)
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                text = fh.read().strip()
            if text:
                parts.append(text)
    return "\n\n".join(parts) or SYSTEM


def review(part: tuple[str, str], focus: str, chain: list[str]) -> tuple[str, str, float, str]:
    name, text = part
    prompt = (f"Файл: {name}\n" + (f"Особое внимание: {focus}\n" if focus else "") + f"```diff\n{text}\n```")
    try:
        r = ask_chain([{"role": "system", "content": _SYSTEM}, {"role": "user", "content": prompt}], chain,
                      max_tokens=2500, timeout=240)
        return name, r["text"].strip(), r["seconds"], r.get("requested") or r["model"]
    except RuntimeError as e:
        return name, f"ОШИБКА: {e}", 0.0, ""


def verify(text: str, found: list[str], chain: list[str]) -> list[tuple[str, str, str]]:
    """Вторая модель подтверждает или отклоняет замечания: [(замечание, ДА|НЕТ|?, причина)]."""
    if not found:
        return []
    with _VERIFY_LOCK:   # по одной: сильные проверяющие (Ollama cloud) при параллельных запросах обрываются на 120 с
        return _verify(text, found, chain)


def _verify(text: str, found: list[str], chain: list[str]) -> list[tuple[str, str, str]]:
    listing = "\n".join(f"{i}. {f}" for i, f in enumerate(found, 1))
    try:
        r = ask_chain([{"role": "system", "content": VERIFY},
                       {"role": "user", "content": f"```diff\n{text}\n```\n\nЗамечания:\n{listing}"}], chain,
                      max_tokens=1500, timeout=240)
    except RuntimeError as e:
        return [(f, "?", f"проверка не удалась: {e}") for f in found]
    marks = {int(n): (v.upper(), why.strip()) for n, v, why in VERDICT.findall(r["text"])}
    return [(f, *marks.get(i, ("?", "проверяющий не ответил"))) for i, f in enumerate(found, 1)]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--diff", help="файл с диффом; без него — git diff в --cwd")
    ap.add_argument("--cwd", default=".", help="папка git-репозитория")
    ap.add_argument("--git-args", default="", help="аргументы git diff, например «main...HEAD» или «--cached»")
    ap.add_argument("--chunk", type=int, default=300, help="строк диффа в одной части")
    ap.add_argument("--parallel", type=int, default=3)
    ap.add_argument("--focus", default="")
    ap.add_argument("--model", default="", help="модель или цепочка через запятую (кончилась квота — следующая); по умолчанию — цепочка «review»")
    ap.add_argument("--verify-model", default="", help="модель проверки; по умолчанию — цепочка «verify»")
    ap.add_argument("--no-verify", action="store_true", help="без проверки замечаний второй моделью")
    ap.add_argument("--out", required=True, help="файл отчёта (Markdown)")
    ap.add_argument("--harness", help="папка с инструкцией обзора (systemprompt.md, guardrails.md, LongTermMEMORY.md)")
    ap.add_argument("--tag", default="", help="метка для журнала метрик")
    ap.add_argument("--no-report", action="store_true", help="не писать отчёт в delegation-reports (замеры)")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    if a.diff:
        text = open(a.diff, encoding="utf-8", errors="replace").read()
    else:
        proc = subprocess.run(["git", "-C", a.cwd, "-c", "core.quotepath=off", "diff", *a.git_args.split()],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        if proc.returncode != 0:   # раньше: не репозиторий / неверные --git-args → «дифф пуст», код 0
            print(f"git diff не сработал: {proc.stderr.strip()[:500]}")
            return 1
        text = proc.stdout
    parts = split_diff(text, a.chunk)
    if not parts:
        print("дифф пуст")
        return 0
    global _SYSTEM
    _SYSTEM = load_system(a.harness)
    chain = parse_chain(a.model) if a.model else models_for("review")
    vchain = parse_chain(a.verify_model) if a.verify_model else models_for("verify")
    t0 = time.time()

    def one(p):
        name, t, s, m = review(p, a.focus, chain)
        found, dropped = ([], []) if t.startswith("ОШИБКА") else clean_findings(findings(t), p[1])
        checked = [] if a.no_verify else verify(p[1], found, without(vchain, m))
        checked += [(f, "СКРИПТ", "отброшено без модели") for f in dropped]   # только в .raw.md
        return name, t, s, m, found, checked

    with cf.ThreadPoolExecutor(max(1, a.parallel)) as ex:
        results = list(ex.map(one, parts))
    sec = time.time() - t0
    errors = sum(1 for r in results if r[1].startswith("ОШИБКА"))
    raw_path = os.path.splitext(a.out)[0] + ".raw.md"
    with open(raw_path, "w", encoding="utf-8") as fh:   # сырые ответы и отклонённые замечания — для разбора
        fh.write("\n\n".join(
            f"## {i}. {n} ({s} с, {m})\n\n{t}\n\n" + "\n".join(f"- [{v}] {f} — {why}" for f, v, why in c)
            for i, (n, t, s, m, _, c) in enumerate(results, 1)))
    note = ("Оставлены замечания, которые подтвердила вторая модель ([?] — проверка не удалась); всё равно "
            "проверить. " if not a.no_verify else "Замечания не проверялись второй моделью. ")
    lines = [f"# Первичный обзор (FreeLLMAPI, {len(parts)} частей, {round(sec)} с)", "",
             f"Модели не видят проект. {note}Сырые ответы и отклонённые — `{os.path.basename(raw_path)}`.", ""]
    total, kept, by_file = 0, 0, {}
    for name, t, _, _, found, checked in results:
        total += len(found)
        if t.startswith("ОШИБКА"):
            keep = [t]   # в отчёт, но не в счёт замечаний (раньше ошибка связи считалась замечанием)
        elif a.no_verify:
            keep = found
        else:
            keep = [f"[?] {f}" if v == "?" else f for f, v, _ in checked if v in ("ДА", "?")]
        kept += 0 if t.startswith("ОШИБКА") else len(keep)
        by_file.setdefault(name, [])
        by_file[name] += [x for x in keep if x not in by_file[name]]
    for name, found in by_file.items():
        if found:
            lines += [f"## {name}", "", *[f"- {x}" for x in found], ""]
    if not kept and not errors:
        lines.append("Замечаний нет.")
    lines += ["", f"Всего замечаний обзора: {total}, оставлено после проверки: {kept}."]
    report = "\n".join(lines)
    with open(a.out, "w", encoding="utf-8") as fh:
        fh.write(report)
    status = (f"выполнено ({len(parts)} частей, замечаний {total}, оставлено {kept}, ошибок связи {errors})"
              if errors < len(parts) else "ПРОВАЛ (ни одна часть не обработана)")
    used = ",".join(sorted({r[3] for r in results if r[3]})) or chain[0]
    log_metric("fl-review", used, errors < len(parts), sec, len(parts), a.tag, f"замечаний {total}, оставлено {kept}")
    if not a.no_report:
        write_report("fl-review", status, a.cwd, sec, f"обзор диффа ({a.diff or 'git diff ' + a.git_args})",
                     f"Отчёт: {a.out}\n\n" + report[:15000])
    print(f"{status}; {round(sec)} с; отчёт: {a.out}")
    return 0 if errors < len(parts) else 1


if __name__ == "__main__":
    sys.exit(main())

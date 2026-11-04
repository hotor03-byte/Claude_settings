"""Черновик документа по фактам через FreeLLMAPI напрямую (гибрид, пункт 2, 26.10.2026).

Claude пишет только факты списком (что сделано, числа, файлы), модель превращает их в связный текст по-русски
в стиле проекта; Claude потом правит черновик. Экономит токены ответа Claude на длинных описаниях этапов,
картах кода, записях журнала, сообщениях коммитов.

Пример:
  python fl-doc.py --facts факты.md --kind stage --style docs\\18_этап_16_идеи_и_агент.md --out черновик.md
Виды (--kind): stage — описание этапа для пользователя; codemap — раздел карты кода; commit — сообщение коммита;
journal — строка журнала; free — свой текст задания в --facts.
Модель не добавляет фактов от себя: числа, имена файлов и выводы — только из --facts (проверка: числа ответа
сверяются с фактами, отсутствующие выводятся предупреждением).
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fl_common import FreeLLMAPIDown, ask, log_metric, models_for  # noqa: E402

# короткие тексты (коммит, строка журнала) — лёгкие модели со своими квотами (цепочка «light»), чтобы не тратить
# квоту сильных моделей основной цепочки; остальное — цепочка «doc»
CHAIN_FOR_KIND = {"commit": "light", "journal": "light"}

KINDS = {
    "stage": "Напиши раздел описания этапа работы для автора проекта (он не программист): заголовок, таблица "
             "«замечание — причина — что сделано» или короткие пункты, раздел «Проверка». Простые слова, без жаргона.",
    "codemap": "Напиши раздел карты кода для разработчика: таблица «что — где (файл, функция, строка) — зачем», "
               "коротко. Имена функций и файлов — в обратных кавычках.",
    "commit": "Напиши сообщение коммита: первая строка до 72 знаков в стиле «Этап N: …», пустая строка, затем 3–8 "
              "пунктов «- …». Только текст сообщения.",
    "journal": "Напиши одну строку журнала Obsidian: «- [[Ссылка]]: что сделано; главное число; где подробности». "
               "Не длиннее 300 знаков.",
    "free": "Выполни задание из фактов.",
}
SYSTEM = ("Ты технический писатель. Пиши по-русски, ясно и коротко, без рекламных слов и без вводных фраз. "
          "Используй ТОЛЬКО факты из задания: не добавляй чисел, файлов, выводов и оценок, которых там нет. "
          "Числа переноси точно. Ответ — только готовый текст в Markdown, без рассуждений и пояснений.")
NUM = re.compile(r"\d+(?:[.,]\d+)?")
CHECK = ("Отвечай по-русски. Сравни ЧЕРНОВИК с ФАКТАМИ. Найди в черновике утверждения, которых нет в фактах или "
         "которые их искажают (выдуманные причины, оценки, числа, названия, этапы, проверки). Верные пересказы "
         "фактов НЕ перечисляй. Каждая строка: `- «точная цитата из черновика» — что не так`. Если таких нет — "
         "ответь ровно «расхождений нет». Без рассуждений.")


def numbers(text: str) -> set[str]:
    return {n.replace(",", ".") for n in NUM.findall(text)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--facts", required=True, help="файл с фактами (Markdown/текст)")
    ap.add_argument("--kind", default="stage", choices=sorted(KINDS))
    ap.add_argument("--style", default="", help="файл-образец стиля (первые 6000 знаков)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--model", default="", help="модель; по умолчанию — цепочка «doc» из fl-models.json")
    ap.add_argument("--max-tokens", type=int, default=6000)
    ap.add_argument("--no-verify", action="store_true", help="без проверки черновика второй моделью")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    facts = open(a.facts, encoding="utf-8").read()
    style = ""
    if a.style:
        with open(a.style, encoding="utf-8", errors="replace") as fh:
            style = f"\n\nОбразец стиля (повторяй манеру, не содержание):\n```\n{fh.read()[:6000]}\n```"
    prompt = f"{KINDS[a.kind]}\n\nФакты:\n{facts}{style}"
    t0, text, used, err = time.time(), "", "", ""
    kind_chain = CHAIN_FOR_KIND.get(a.kind, "doc")
    chain = [a.model] if a.model else (models_for(kind_chain) + [m for m in models_for("doc")
                                                                   if kind_chain != "doc"])
    for model in dict.fromkeys(chain):   # light → затем doc как запас; без повторов
        try:
            r = ask([{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}], model=model,
                    max_tokens=a.max_tokens)
        except FreeLLMAPIDown as e:
            err = str(e)
            break
        except RuntimeError as e:
            err = str(e)
            continue
        text, used = r["text"].strip(), r.get("requested") or r["model"]
        if text:
            break
    sec = time.time() - t0
    ok = bool(text)
    log_metric("fl-doc", used or a.model, ok, sec, 1, a.kind)
    if not ok:
        print(f"ПРОВАЛ: черновик не получен ({err})")
        return 1
    text = re.sub(r"(?s)^.*?</think>\s*", "", text)   # модели с рассуждениями иногда оставляют их в ответе
    with open(a.out, "w", encoding="utf-8") as fh:
        fh.write(text + "\n")
    extra = sorted(numbers(text) - numbers(facts) - numbers(KINDS[a.kind]), key=len)[:20]
    print(f"черновик: {a.out}; модель {used}; {round(sec)} с; {len(text)} знаков")
    if extra:
        print("ПРОВЕРИТЬ: числа, которых нет в фактах:", ", ".join(extra))
    if not a.no_verify:   # вторая модель ищет выдуманное и искажённое (пункт 4)
        check = ""
        vchain = models_for("verify")
        vchain = [m for m in vchain if m != used] + [m for m in vchain if m == used]   # проверяет другая модель
        for model in vchain:
            try:
                check = ask([{"role": "system", "content": CHECK},
                             {"role": "user", "content": f"Факты:\n{facts}\n\nЧерновик:\n{text}"}],
                            model=model, max_tokens=2000)["text"].strip()
                break
            except FreeLLMAPIDown:
                break
            except RuntimeError:
                continue
        check = re.sub(r"(?s)^.*?</think>\s*", "", check)
        # только цитаты, которые действительно есть в черновике (проверяющий иногда пересказывает факты)
        claims = [x for x in check.splitlines() if x.strip().startswith("-")
                  and not re.search(r"match|соответству|совпада|верн[оы]|подтвержда", x, re.I)
                  and (q := re.search(r"[«\"“](.{8,}?)[»\"”]", x)) and q.group(1)[:30].strip() in text]
        with open(os.path.splitext(a.out)[0] + ".check.md", "w", encoding="utf-8") as fh:
            fh.write(check + "\n")
        print(f"ПРОВЕРИТЬ: утверждений не из фактов — {len(claims)}" + ("" if not claims else ":\n" + "\n".join(
            claims[:15])) if check else "проверка второй моделью не удалась")
    return 0


if __name__ == "__main__":
    sys.exit(main())

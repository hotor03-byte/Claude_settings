"""Общее для fl-code.py и fl-review.py: запрос к локальному FreeLLMAPI и запись отчёта помощника.

Адрес и ключ FreeLLMAPI берутся из переменных FREELLMAPI_URL / FREELLMAPI_KEY, затем из коннектора freellmapi
в ~/.claude.json (его прописывает install.py), затем из настроек OpenCode (~/.config/opencode/opencode.json).
Ключ никуда не печатается.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime

HOME = os.path.expanduser("~")   # пути через os.path.join: модуль работает и в Windows, и в WSL (Harness²)
REPORTS_DIR = os.environ.get("FLLINT_REPORTS_DIR") or os.path.join(HOME, ".claude", "delegation-reports")
OPENCODE_CFG = os.path.join(HOME, ".config", "opencode", "opencode.json")
TRANSIENT = (429, 500, 502, 503, 504)
# с: лимит со сбросом не дальше этого — ждём ту же модель; дальше — берём следующую. Помощникам в работе
# (fl-code, fl-review) ждать долго нельзя — 90 с; долгим циклам (review_h2) — FL_SHORT_WAIT=600
SHORT_WAIT = float(os.environ.get("FL_SHORT_WAIT", "90"))


def endpoint() -> tuple[str, str]:
    url, key = os.environ.get("FREELLMAPI_URL", ""), os.environ.get("FREELLMAPI_KEY", "")
    if url.rstrip("/").endswith("/mcp"):          # переменная для коннектора указывает на /mcp, нам нужен /v1
        url = url.rstrip("/")[:-4] + "/v1"
    if not url or not key:
        c_url, c_key = _from_claude_json()
        url, key = url or c_url, key or c_key
    if not url or not key:
        try:
            with open(OPENCODE_CFG, encoding="utf-8") as fh:
                opts = json.load(fh)["provider"]["freellmapi"]["options"]
            url, key = url or opts["baseURL"], key or opts.get("apiKey", "")
        except (OSError, KeyError, ValueError) as e:
            raise SystemExit(f"не найдены адрес и ключ FreeLLMAPI ({OPENCODE_CFG}): {e}")
    return url.rstrip("/"), key


def _from_claude_json() -> tuple[str, str]:
    """Адрес /v1 и ключ из коннектора freellmapi в ~/.claude.json (env FREELLMAPI_URL=.../mcp, FREELLMAPI_AUTH)."""
    try:
        with open(os.path.join(HOME, ".claude.json"), encoding="utf-8") as fh:
            env = json.load(fh)["mcpServers"]["freellmapi"].get("env", {})
    except (OSError, KeyError, ValueError, TypeError):
        return "", ""
    url = env.get("FREELLMAPI_URL", "").rstrip("/")
    if url.endswith("/mcp"):
        url = url[:-4] + "/v1"
    auth = env.get("FREELLMAPI_AUTH", "")
    key = auth[7:] if auth.lower().startswith("bearer ") else auth
    return url, key


class FreeLLMAPIDown(RuntimeError):
    """FreeLLMAPI.exe не запущен (порт не отвечает): другие модели цепочки тоже не ответят — цепочку прервать."""


class EmptyAnswer(RuntimeError):
    """Модель вернула 200 без текста (часто «думающая» модель упёрлась в max_tokens) — берём следующую модель."""


def _is_refused(err: BaseException) -> bool:
    reason = getattr(err, "reason", err)
    return isinstance(reason, ConnectionRefusedError) or "10061" in str(reason) or "refused" in str(reason).lower()


def _answer(data: dict, model: str, seconds: float, via: str) -> dict:
    """Разобрать ответ /chat/completions; пустой текст — ошибка EmptyAnswer, а не «ответ без замечаний»."""
    choice = (data.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    text = msg.get("content") or ""
    finish = choice.get("finish_reason") or ""
    if not text.strip():
        hint = " — модель потратила max_tokens на рассуждения, увеличьте max_tokens" if finish == "length" else ""
        raise EmptyAnswer(f"пустой ответ модели {model} (finish_reason={finish or '?'}, via {via or '?'}){hint}")
    return {"text": text, "model": data.get("model", model), "requested": model, "via": via,
            "finish": finish, "seconds": seconds, "usage": data.get("usage", {})}


def ask(messages: list[dict], model: str = "auto", max_tokens: int = 8000, temperature: float = 0.2,
        timeout: float = 300, retries: int = 3) -> dict:
    """Один ответ модели: {'text', 'model', 'requested', 'via', 'finish', 'seconds', 'usage'}.

    'via' — кто на самом деле ответил (заголовок X-Routed-Via «провайдер/модель»). Временные ошибки (429, 5xx,
    сеть) — повтор; FreeLLMAPI выключен — сразу FreeLLMAPIDown; пустой ответ — EmptyAnswer (обе — RuntimeError).
    """
    url, key = endpoint()
    body = json.dumps({"model": model, "temperature": temperature, "max_tokens": max_tokens,
                       "messages": messages}).encode("utf-8")
    last = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url + "/chat/completions", data=body,
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
        t0 = time.time()
        wait = 5.0 * (attempt + 1)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read().decode("utf-8"))
                via = r.headers.get("X-Routed-Via", "")
            return _answer(data, model, round(time.time() - t0, 1), via)
        except urllib.error.HTTPError as e:
            body_text = e.read().decode("utf-8", "replace")
            last = f"HTTP {e.code}: {body_text[:300]}"
            if e.code not in TRANSIENT:
                break
            # провайдер не ответил вовремя (502 «timeout» / «aborted»): повтор той же модели снова зависнет —
            # 28.10 так fl-review потратил 396 с на одну часть. Сразу отдаём ход следующей модели цепочки.
            if e.code in (502, 504) and re.search(r"timeout|timed out", body_text, re.I):
                break
            # шлюз оборвал долгий ответ провайдера («operation was aborted … 120s»): модель не заблокирована, она
            # перегружена — повтор той же модели снова упрётся в 120 с; сразу отдаём ход следующей модели цепочки
            if "aborted" in body_text.lower():
                break
            # 429: сервер говорит, когда освободится маршрут модели («retryAtMs»)
            m = re.search(r'"retryAtMs"\s*:\s*(\d+)', body_text)
            free_in = int(m.group(1)) / 1000 - time.time() if m else None
            if free_in is None:   # «Soonest reset ~3m» / «~16h» — когда освободится, словами
                r_m = re.search(r"reset\s*~\s*(\d+)\s*([smh])", body_text, re.I)
                if r_m:
                    free_in = int(r_m.group(1)) * {"s": 1, "m": 60, "h": 3600}[r_m.group(2).lower()]
            # короткий лимит (запросов в минуту, сброс ≤ SHORT_WAIT): ждём ту же модель, а не бросаем её —
            # 28.10 poolside с «reset ~3m» уходила в конец цепочки, и цикл обучения сорвался
            if e.code == 429 and free_in is not None and free_in <= SHORT_WAIT:
                if attempt < retries:
                    time.sleep(max(0.0, free_in) + 2)   # retryAtMs мог уже пройти: отрицательный sleep — ValueError
                    continue
                break
            # сброс дальше SHORT_WAIT: ждать 90 с и снова получить 429 бессмысленно — сразу следующая модель
            if e.code == 429 and free_in is not None and free_in > SHORT_WAIT:
                mark_cooldown(model, free_in)
                break
            # квота модели кончилась надолго («All models exhausted … Soonest reset ~16h»): ждать бессмысленно —
            # 28.10 так терялось по 270 с на каждый вызов. Запоминаем и сразу отдаём ход следующей модели цепочки.
            if e.code == 429 and (free_in is None or free_in > 90) and re.search(
                    r"exhausted|cooldown reset ~\d+\s*[hm]", body_text, re.I):
                mark_cooldown(model, free_in)
                break
            if free_in is not None:
                wait = min(90.0, max(wait, free_in + 1))
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
            last = f"{type(e).__name__}: {e}"
            if _is_refused(e):   # раньше: 3 повтора × 5–15 с на КАЖДУЮ модель цепочки ≈ 4 мин впустую
                raise FreeLLMAPIDown(f"FreeLLMAPI не запущен ({url}): запустите FreeLLMAPI.exe") from e
            if isinstance(e, TimeoutError) or "timed out" in str(e).lower():
                break   # модель не уложилась в timeout — повтор займёт столько же, берём следующую модель
        if attempt < retries:
            time.sleep(wait)
    raise RuntimeError(f"FreeLLMAPI не ответил: {last}")


MODELS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fl-models.json")


def signatures(path: str, limit: int = 8000) -> str:
    """Сжатый «интерфейс» модуля Python для модели без доступа к проекту (пункт 5): докстринг модуля,
    константы, классы с полями и методами, функции с параметрами и первой строкой докстринга — без тел."""
    import ast
    src = open(path, encoding="utf-8", errors="replace").read()
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        return f"# {os.path.basename(path)}: не разобран ({e})"

    def doc1(node) -> str:
        d = ast.get_docstring(node) or ""
        return d.strip().splitlines()[0][:160] if d.strip() else ""

    def sig(fn) -> str:
        head = ast.unparse(fn.args)
        ret = f" -> {ast.unparse(fn.returns)}" if fn.returns else ""
        pre = "async def" if isinstance(fn, ast.AsyncFunctionDef) else "def"
        d = doc1(fn)
        return f"{pre} {fn.name}({head}){ret}:" + (f'  # {d}' if d else "")

    out = [f"# модуль {os.path.basename(path)}" + (f": {doc1(tree)}" if doc1(tree) else "")]
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            out.append(ast.unparse(node))
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            text = ast.unparse(node)
            names = [t.id for t in (node.targets if isinstance(node, ast.Assign) else [node.target])
                     if isinstance(t, ast.Name)]
            if names and all(n.isupper() or n.startswith("_") and n[1:].isupper() for n in names):
                out.append(text if len(text) < 160 else text[:157] + "...")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append(sig(node))
        elif isinstance(node, ast.ClassDef):
            bases = ", ".join(ast.unparse(b) for b in node.bases)
            out.append(f"class {node.name}({bases}):" + (f"  # {doc1(node)}" if doc1(node) else ""))
            for item in node.body:
                if isinstance(item, ast.AnnAssign):
                    out.append("    " + ast.unparse(item))
                elif isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    out.append("    " + sig(item))
    text = "\n".join(out)
    return text if len(text) <= limit else text[:limit] + "\n# … (обрезано)"


COOLDOWN_FILE = os.path.join(REPORTS_DIR, "fl-cooldown.json")
COOLDOWN_DEFAULT = 2 * 3600   # сервер не сказал, когда сброс, — пропускаем модель 2 ч
COOLDOWN_MAX = 12 * 3600


def _read_cooldown() -> dict:
    try:
        with open(COOLDOWN_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


_COOLDOWN_LOCK = threading.Lock()


def mark_cooldown(model: str, seconds: float | None = None) -> None:
    """Запомнить, что у модели кончилась квота: следующие вызовы fl-* сразу берут другую модель цепочки.

    Пишется атомарно (временный файл + os.replace) под замком: fl-code и fl-review зовут модели из нескольких
    потоков, и при одновременной записи одна отметка терялась, а читатель мог увидеть полфайла."""
    if not model or model == "auto":
        return
    span = min(COOLDOWN_MAX, seconds if seconds and seconds > 0 else COOLDOWN_DEFAULT)
    with _COOLDOWN_LOCK:
        now = time.time()
        data = {m: t for m, t in _read_cooldown().items() if isinstance(t, (int, float)) and t > now}
        data[model] = now + span
        try:
            os.makedirs(REPORTS_DIR, exist_ok=True)
            tmp = f"{COOLDOWN_FILE}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=1)
            os.replace(tmp, COOLDOWN_FILE)
        except OSError:
            pass


def models_for(kind: str) -> list[str]:
    """Цепочка моделей для вида задачи (code, review, verify, doc) из fl-models.json; первая — основная,
    остальные — запасные. Модели с исчерпанной квотой (fl-cooldown.json) уходят в конец цепочки.
    Файла нет или вида нет — ["auto"] (FreeLLMAPI выбирает сам)."""
    try:
        with open(MODELS_FILE, encoding="utf-8") as fh:
            chain = json.load(fh).get(kind) or []
    except (OSError, ValueError):
        chain = []
    return order_by_cooldown([m for m in chain if isinstance(m, str) and m] or ["auto"])


def order_by_cooldown(chain: list[str]) -> list[str]:
    """Та же цепочка, но модели с исчерпанной квотой (fl-cooldown.json) — в конце."""
    now = time.time()
    cooled = {m for m, t in _read_cooldown().items() if isinstance(t, (int, float)) and t > now}
    return [m for m in chain if m not in cooled] + [m for m in chain if m in cooled]


def parse_chain(text: str) -> list[str]:
    """«a,b,c» → ['a','b','c'] с учётом квот: модель, у которой кончилась квота, уходит в конец."""
    return order_by_cooldown([m.strip() for m in text.split(",") if m.strip()])


METRICS = os.path.join(REPORTS_DIR, "fl-metrics.csv")
METRIC_FIELDS = ("time", "tool", "model", "ok", "seconds", "tries", "tag", "note")


def log_metric(tool: str, model: str, ok: bool, seconds: float, tries: int = 1, tag: str = "", note: str = "") -> None:
    """Строка в delegation-reports/fl-metrics.csv: какая модель, сколько секунд, прошла ли проверка.
    По этому журналу видно, какие модели работают, и маршрут (fl-models.json) правится по данным."""
    import csv
    os.makedirs(REPORTS_DIR, exist_ok=True)
    new = not os.path.isfile(METRICS)
    with open(METRICS, "a", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(METRIC_FIELDS)
        w.writerow([datetime.now().isoformat(timespec="seconds"), tool, model, int(bool(ok)), round(seconds, 1),
                    tries, tag, note[:200]])


def write_report(tool: str, status: str, folder: str, seconds: float, task: str, body: str) -> str:
    """Запись в delegation-reports/ГГГГ-ММ-ДД.md с пометкой «[ ] не проверено Claude»."""
    os.makedirs(REPORTS_DIR, exist_ok=True)
    now = datetime.now()
    path = os.path.join(REPORTS_DIR, f"{now:%Y-%m-%d}.md")
    entry = "\n".join([
        f"## {now.astimezone().isoformat(timespec='seconds')} — {tool}: {status} — [ ] не проверено Claude",
        f"- Папка: {folder}", "- Модель: freellmapi (напрямую, без OpenCode)", f"- Время: {round(seconds)} с", "",
        "### Задача", task[:4000], "", "### Результат", body[:20000], "", ""])
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(entry)
    return path

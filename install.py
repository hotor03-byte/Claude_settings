"""Установка настроек экономии лимитов Claude на новый компьютер.

Что делает (всё с копиями: старый файл -> <файл>.bak-<дата>):
  1. scripts/      -> ~/.claude/scripts/      (помощники fl-*, мост FreeLLMAPI, хуки памяти)
  2. agents/       -> ~/.claude/agents/       (sonnet-coder)
  3. rules/local/  -> ~/.claude/rules/local/  (памятка: какой навык и агент когда)
  4. CLAUDE.md     -> ~/.claude/CLAUDE.md     (главные правила; путь к хранилищу Obsidian подставляется)
  5. ~/.claude/settings.json — дописывает хуки SessionStart, env, плагины (своё не стирает)
  6. ~/.claude.json — коннекторы MCP freellmapi и context7 (ключ FreeLLMAPI спрашивает, в файлы репозитория не пишет)

Запуск (Claude Desktop перед этим ЗАКРЫТЬ — он сам переписывает ~/.claude.json):
  python install.py                 — показать план, ничего не менять
  python install.py --apply         — установить
Параметры: --vault <папка хранилища Obsidian> (по умолчанию ~/Documents/memory/ClaudeMemory),
           --no-mcp (не трогать ~/.claude.json), --key-env FREELLMAPI_KEY (взять ключ из переменной, без вопроса).
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import shutil
import sys
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parent
HOME = Path.home()
CLAUDE = HOME / ".claude"
CLAUDE_JSON = HOME / ".claude.json"
DEFAULT_VAULT = HOME / "Documents" / "memory" / "ClaudeMemory"
FREELLMAPI_MCP_URL = "http://127.0.0.1:31415/mcp"
TAG = f".bak-{date.today()}"

COPY_DIRS = [("scripts", CLAUDE / "scripts"), ("agents", CLAUDE / "agents"), ("rules/local", CLAUDE / "rules" / "local")]


def say(msg: str) -> None:
    print(msg, flush=True)


def backup(path: Path, apply: bool) -> None:
    if path.exists() and apply:
        shutil.copy2(path, path.with_name(path.name + TAG))


def copy_tree(src: Path, dst: Path, apply: bool) -> int:
    n = 0
    for f in sorted(src.rglob("*")):
        if f.is_dir() or "__pycache__" in f.parts:
            continue
        target = dst / f.relative_to(src)
        same = target.exists() and target.read_bytes() == f.read_bytes()
        if same:
            continue
        n += 1
        say(f"  {'обновить' if target.exists() else 'новый'}: {target}")
        if apply:
            target.parent.mkdir(parents=True, exist_ok=True)
            backup(target, apply)
            shutil.copy2(f, target)
    return n


def load_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError as err:
        raise SystemExit(f"{path} — повреждённый JSON ({err}). Исправьте или переименуйте файл и запустите снова.")


def write_json(path: Path, data: dict, apply: bool) -> None:
    if not apply:
        return
    backup(path, apply)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def hook_cmd(script: str) -> str:
    return f'node "{(CLAUDE / "scripts" / script).as_posix()}"'


def merge_settings(vault: Path, apply: bool) -> None:
    path = CLAUDE / "settings.json"
    settings = load_json(path)
    template = load_json(REPO / "settings.template.json")
    changed = []

    hooks = settings.setdefault("hooks", {})
    starts = hooks.setdefault("SessionStart", [])
    have = {h.get("command", "") for m in starts for h in m.get("hooks", [])}
    for script in ("freellmapi-check.js", "obsidian-memory-start.js"):
        cmd = hook_cmd(script)
        if not any(script in c for c in have):
            starts.append({"matcher": "startup|resume|clear", "hooks": [{"type": "command", "command": cmd}]})
            changed.append(f"хук SessionStart {script}")

    env = settings.setdefault("env", {})
    wanted_env = {k: v.replace("{{HOME}}", HOME.as_posix()).replace("{{VAULT}}", vault.as_posix())
                  for k, v in template.get("env", {}).items()}
    if vault.resolve() != DEFAULT_VAULT.resolve():
        wanted_env["OBSIDIAN_VAULT"] = str(vault)
    for k, v in wanted_env.items():
        if env.get(k) != v:
            env[k] = v
            changed.append(f"env {k}")

    for key in ("enabledPlugins", "extraKnownMarketplaces"):
        block = settings.setdefault(key, {})
        for k, v in template.get(key, {}).items():
            if k not in block:
                block[k] = v
                changed.append(f"{key} {k}")
    if "includeCoAuthoredBy" not in settings and "includeCoAuthoredBy" in template:
        settings["includeCoAuthoredBy"] = template["includeCoAuthoredBy"]
        changed.append("includeCoAuthoredBy")

    say(f"  {path}: " + (", ".join(changed) if changed else "уже настроен"))
    if changed:
        write_json(path, settings, apply)


def read_key(key_env: str | None) -> str:
    if key_env:
        key = os.environ.get(key_env, "")
        if not key:
            raise SystemExit(f"переменная {key_env} пуста")
        return key.strip()
    say("  Ключ FreeLLMAPI: окно FreeLLMAPI -> Settings -> API Key (общий ключ шлюза, не ключ поставщика).")
    say("  Ввод скрыт. Пустой ввод — пропустить коннектор freellmapi.")
    return getpass.getpass("  Ключ: ").strip()


def merge_mcp(apply: bool, key_env: str | None) -> None:
    data = load_json(CLAUDE_JSON)
    servers = data.setdefault("mcpServers", {})
    changed = []
    if "context7" not in servers:
        servers["context7"] = {"type": "http", "url": "https://mcp.context7.com/mcp"}
        changed.append("context7")
    bridge = (CLAUDE / "scripts" / "freellmapi-stdio.js")
    current = servers.get("freellmapi", {})
    if current.get("command") != "node" or str(bridge) not in current.get("args", []):
        key = read_key(key_env) if apply else ""
        if key or not apply:
            servers["freellmapi"] = {
                "type": "stdio", "command": "node", "args": [str(bridge)],
                "env": {"FREELLMAPI_URL": FREELLMAPI_MCP_URL, "FREELLMAPI_AUTH": f"Bearer {key or '<ключ>'}"},
            }
            changed.append("freellmapi")
        else:
            say("  freellmapi пропущен (нет ключа). Повторить: python install.py --apply")
    say(f"  {CLAUDE_JSON}: " + (", ".join(changed) if changed else "коннекторы уже есть"))
    if changed:
        write_json(CLAUDE_JSON, data, apply)


def install_claude_md(vault: Path, apply: bool) -> None:
    text = (REPO / "CLAUDE.md").read_text(encoding="utf-8").replace("{{VAULT}}", str(vault))
    target = CLAUDE / "CLAUDE.md"
    if target.exists() and target.read_text(encoding="utf-8") == text:
        say(f"  {target}: без изменений")
        return
    say(f"  {target}: {'заменить (старый -> ' + target.name + TAG + ')' if target.exists() else 'новый'}")
    if apply:
        target.parent.mkdir(parents=True, exist_ok=True)
        backup(target, apply)
        target.write_text(text, encoding="utf-8")


def check_tools() -> None:
    for exe in ("node", "python", "git", "uv"):
        say(f"  {exe}: {'есть' if shutil.which(exe) else 'НЕТ — см. README, шаг 1'}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="установить (без флага — только план)")
    ap.add_argument("--vault", default=str(DEFAULT_VAULT), help="папка хранилища Obsidian")
    ap.add_argument("--no-mcp", action="store_true", help="не трогать ~/.claude.json")
    ap.add_argument("--key-env", help="имя переменной окружения с ключом FreeLLMAPI")
    args = ap.parse_args()
    vault = Path(os.path.expanduser(args.vault))

    say("Программы:")
    check_tools()
    say(f"Хранилище Obsidian: {vault} ({'есть' if vault.is_dir() else 'ПАПКИ НЕТ — сначала репозиторий obsidian_settings'})")
    say("Файлы:")
    for src, dst in COPY_DIRS:
        if (REPO / src).is_dir():
            copy_tree(REPO / src, dst, args.apply)
    install_claude_md(vault, args.apply)
    say("Настройки:")
    merge_settings(vault, args.apply)
    if not args.no_mcp:
        merge_mcp(args.apply, args.key_env)
    if args.apply:
        say("\nГотово. Дальше: README, шаги 6–9 (3D-навыки, видимость навыков, caveman, коннекторы) и «Проверка». Открыть Claude Desktop заново.")
    else:
        say("\nЭто план. Установить: python install.py --apply")
    return 0


if __name__ == "__main__":
    sys.exit(main())

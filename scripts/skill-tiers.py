"""Раскладка навыков из ~/.claude/skills на три уровня видимости (skillOverrides в ~/.claude/settings.json).

Зачем: описание каждого навыка читается Claude в начале КАЖДОГО запроса. ECC ставит ~300 навыков —
это десятки тысяч токенов контекста на каждом ходу. Видимыми оставляем только нужные для 3D и экономии.

  ON        — полное описание: Claude сам видит, когда навык нужен (в skillOverrides не пишется);
  OFF       — навык выключен: чужие языки и отрасли;
  name-only — видно только имя (остальные): Claude может вызвать по имени, описание контекст не ест.

Запуск:  python skill-tiers.py            — только показать, что изменится
         python skill-tiers.py --apply    — записать (копия settings.json рядом: settings.json.bak-skill-tiers-<дата>)
Свой навык сделать видимым — добавить имя в ON и запустить снова с --apply.
"""
from __future__ import annotations

import json
import shutil
import sys
from datetime import date
from pathlib import Path

CLAUDE = Path.home() / ".claude"
SETTINGS = CLAUDE / "settings.json"
SKILLS = CLAUDE / "skills"

ON = {
    # 3D-модели под печать
    "3d-print-bambu", "cad", "img2threejs", "dfam-check", "bambu-labs", "gcode", "engineering-drawing",
    "dxf", "step-parts",
    # скрипты моделей — это Python (build123d)
    "python-patterns", "verification-loop", "search-first", "documentation-lookup",
    # экономия контекста и навигация по ECC
    "strategic-compact", "context-budget", "ecc-guide",
}

OFF_PREFIXES = (
    "healthcare-", "hipaa", "laravel-", "kotlin-", "swift", "springboot-", "quarkus-", "django-",
    "perl-", "golang-", "rust-", "cpp-", "csharp-", "fsharp-", "java-", "dotnet-", "ito-",
    "prediction-market-", "homelab-", "network-", "nasiko", "react-native", "nuxt4", "vue-",
    "angular-", "nestjs", "nextjs", "bun-", "dart-", "compose-", "android-", "scientific-db-",
    "scientific-pkg-", "motion-", "investor-", "x-api", "jira-", "react-", "vite-", "flutter-",
    "postgres-", "clickhouse-", "kubernetes-", "docker-",
)
OFF_EXACT = {
    "agent-payment-x402", "bengali-nlp", "blender-motion-state-inspection", "carrier-relationship-management",
    "cisco-ios-patterns", "customs-trade-compliance", "defi-amm-security", "deepseek-harness-setup",
    "energy-procurement", "evm-token-decimals", "flox-environments", "foundation-models-on-device",
    "hermes-imports", "inventory-demand-planning", "ios-icon-gen", "jpa-patterns", "liquid-glass-design",
    "llm-trading-agent-security", "logistics-exception-management", "mailtrap-email-integration", "mybatis-patterns",
    "mysql-patterns", "nanoclaw-repl", "netmiko-ssh-automation", "nodejs-keccak256", "openclaw-persona-forge",
    "production-scheduling", "prisma-patterns", "quality-nonconformance", "rails-patterns", "redis-patterns",
    "returns-reverse-logistics", "tinystruct-patterns", "ui-to-vue", "uncloud", "visa-doc-translate",
    "social-graph-ranker", "crosspost", "esign-field-placement", "master-agreement-generator",
    "counterparty-channel-discipline", "sms", "remotion-video-creation", "manim-video", "videodb", "tasteforge-video",
    "fal-ai-media", "nutrient-document-processing", "pytorch-patterns", "recsys-pipeline-architect",
    "frontend-slides", "ml-adoption-playbook", "operator-approval-loop",
}


def tier(name: str) -> str:
    if name in ON:
        return "on"
    if name in OFF_EXACT or name.startswith(OFF_PREFIXES):
        return "off"
    return "name-only"


def installed_skills() -> list[str]:
    if not SKILLS.is_dir():
        raise SystemExit(f"нет папки навыков: {SKILLS}")
    return sorted(p.name for p in SKILLS.iterdir() if (p / "SKILL.md").is_file())


def main() -> None:
    try:
        settings = json.loads(SETTINGS.read_text(encoding="utf-8")) if SETTINGS.exists() else {}
    except ValueError as err:
        raise SystemExit(f"{SETTINGS} — не JSON ({err}); исправьте файл и запустите снова")
    names = installed_skills()
    old = settings.get("skillOverrides", {})
    # навыки, которых уже нет в папке, но есть в старой раскладке, оставляем как были
    new = {k: v for k, v in old.items() if k not in names}
    new.update({n: tier(n) for n in names if tier(n) != "on"})
    counts = {t: sum(1 for n in names if tier(n) == t) for t in ("on", "name-only", "off")}
    print("Навыков в папке:", len(names), "| видимы полностью:", counts["on"],
          "| только имя:", counts["name-only"], "| выключены:", counts["off"])
    missing = sorted(ON - set(names))
    if missing:
        print("Не установлены (из списка ON):", ", ".join(missing))
    if "--apply" not in sys.argv:
        print("Это проверка. Записать: python skill-tiers.py --apply")
        return
    if SETTINGS.exists():
        backup = SETTINGS.with_name(f"settings.json.bak-skill-tiers-{date.today()}")
        shutil.copy2(SETTINGS, backup)
        print("Копия:", backup)
    SETTINGS.write_text(json.dumps({**settings, "skillOverrides": new}, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
    print("Записано в", SETTINGS, "— действует с нового чата.")


if __name__ == "__main__":
    main()

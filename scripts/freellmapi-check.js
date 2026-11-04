#!/usr/bin/env node
'use strict';

// SessionStart hook: if FreeLLMAPI.exe is not running, tell Claude to ask the user to start it.
// Prints nothing when FreeLLMAPI is up. Never blocks the session: any failure exits 0.

const os = require('os');
const path = require('path');
const { isRunning } = require('./freellmapi-proxy');

const RECHECK = path.join(os.homedir(), '.claude', 'scripts', 'freellmapi-recheck.js').replace(/\\/g, '/');

const ASK_USER_CONTEXT = [
  'FreeLLMAPI.exe сейчас НЕ запущен (127.0.0.1:31415 не отвечает).',
  'В самом начале первого ответа одной строкой попроси пользователя: «Запустите FreeLLMAPI.exe (Пуск → FreeLLMAPI) — без него помощники не работают».',
  'Когда пользователь запустит, инструменты mcp__freellmapi__* заработают сами (коннектор подключается к FreeLLMAPI при каждом вызове),',
  'переподключать чат или коннектор не нужно. Если список инструментов ещё короткий — зови mcp__freellmapi__ask_freellmapi / healthcheck.',
  'Это снимок на момент старта: пользователь обычно сразу запускает программу. Сразу запусти в фоне (Bash, run_in_background)',
  `\`node ${RECHECK}\` — проверки через 1 мин и ещё два раза через 5 мин;`,
  'по итогу FREELLMAPI_UP — делегируй по правилам, FREELLMAPI_DOWN — работай сам. Перед решением «делаю сам» всё равно вызови healthcheck.',
].join(' ');

async function main() {
  if (await isRunning()) return;
  process.stdout.write(JSON.stringify({
    hookSpecificOutput: { hookEventName: 'SessionStart', additionalContext: ASK_USER_CONTEXT },
  }));
}

main().catch(() => {}).finally(() => process.exit(0));

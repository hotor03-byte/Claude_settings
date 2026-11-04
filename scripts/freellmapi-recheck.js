#!/usr/bin/env node
'use strict';

// Повторная проверка FreeLLMAPI после старта чата (правило пользователя 2026-10-29):
// через 1 мин, затем ещё два раза через 5 мин. Выходит сразу, как только сервер ответил.
// Claude запускает в фоне (Bash run_in_background):  node ~/.claude/scripts/freellmapi-recheck.js
// Последняя строка вывода — итог: «FREELLMAPI_UP …» или «FREELLMAPI_DOWN …».

const { isRunning } = require('./freellmapi-proxy');

const DELAYS_MS = [60_000, 300_000, 300_000];
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function main() {
  let waited = 0;
  for (const [i, delay] of DELAYS_MS.entries()) {
    await sleep(delay);
    waited += delay;
    const up = await isRunning();
    const at = `${waited / 60_000} мин`;
    console.log(`проверка ${i + 1}/${DELAYS_MS.length} через ${at}: ${up ? 'работает' : 'не отвечает'}`);
    if (up) {
      console.log(`FREELLMAPI_UP через ${at} — помощники доступны`);
      return;
    }
  }
  console.log('FREELLMAPI_DOWN после 3 проверок (11 мин) — работать самому, при следующей задаче проверить ещё раз');
}

main().catch((err) => {
  console.log(`FREELLMAPI_DOWN ошибка проверки: ${err.message}`);
}).finally(() => process.exit(0));

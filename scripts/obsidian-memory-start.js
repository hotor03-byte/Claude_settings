#!/usr/bin/env node
'use strict';

// SessionStart hook: подгружает память пользователя из хранилища Obsidian в начало разговора.
// Читает 00 Индекс.md, Профиль.md, Правила памяти.md и список Входящие/.
// Хранилище недоступно или ошибка — молча выходит с кодом 0, запуск чата не ломает.

const fs = require('fs');
const os = require('os');
const path = require('path');

const VAULT = process.env.OBSIDIAN_VAULT || path.join(os.homedir(), 'Documents', 'memory', 'ClaudeMemory');
const NOTES = ['00 Индекс.md', 'Профиль.md', 'Правила памяти.md'];
const MAX_NOTE_CHARS = 12000; // на заметку: длинная заметка не должна съесть контекст

function readNote(name) {
  const file = path.join(VAULT, name);
  if (!fs.existsSync(file)) return '';
  const text = fs.readFileSync(file, 'utf8');
  const cut = text.length > MAX_NOTE_CHARS ? text.slice(0, MAX_NOTE_CHARS) + '\n…(обрезано — дочитай файл)' : text;
  return `### ${name}\n${cut.trim()}`;
}

function inbox() {
  const dir = path.join(VAULT, 'Входящие');
  if (!fs.existsSync(dir)) return '';
  const items = fs.readdirSync(dir).filter((n) => !n.startsWith('.'));
  return items.length ? `### Входящие/\n${items.map((n) => `- ${n}`).join('\n')}` : '';
}

// Снимок хранилища в git (история правок, откат ошибок): только если в vault есть .git; ошибки молча.
function snapshot() {
  if (!fs.existsSync(path.join(VAULT, '.git'))) return;
  const { execFileSync } = require('child_process');
  const git = (...args) => execFileSync('git', ['-C', VAULT, ...args], { stdio: 'ignore', timeout: 5000, windowsHide: true });
  try {
    git('add', '-A');
    git('commit', '-q', '-m', `снимок ${new Date().toISOString().slice(0, 16).replace('T', ' ')}`);
  } catch (_) {
    // нечего сохранять или git недоступен — не мешает запуску чата
  }
}

function main() {
  if (!fs.existsSync(VAULT)) return;
  snapshot();
  const parts = [...NOTES.map(readNote), inbox()].filter(Boolean);
  if (!parts.length) return;
  const context = [
    `Память пользователя (хранилище Obsidian ${VAULT}) уже подгружена хуком при старте чата —`,
    'это и есть шаг «прочитай 00 Индекс.md и Профиль.md» из CLAUDE.md. Учитывай её с первого ответа, не пересказывай без запроса.',
    'Заметку нужного проекта (Проекты/...) читай сам, когда задача про проект. В конце работы — итог в Журнал/ГГГГ-ММ-ДД.md.',
    '',
    ...parts,
  ].join('\n');
  process.stdout.write(JSON.stringify({
    hookSpecificOutput: { hookEventName: 'SessionStart', additionalContext: context },
  }));
}

try {
  main();
} catch (_) {
  // молча: память — подсказка, а не условие запуска
}
process.exitCode = 0; // не process.exit(): иначе вывод в канал может не успеть дописаться

'use strict';

// Lazy client for the FreeLLMAPI MCP server (FreeLLMAPI.exe, http://127.0.0.1:31415/mcp).
// Claude dials HTTP MCP servers only when a chat starts, and "Reconnect" does not re-dial
// user-config HTTP servers. freellmapi-stdio.js uses this module so the "freellmapi" connector
// always starts, and every call reaches FreeLLMAPI.exe at call time.

const fs = require('fs');
const os = require('os');
const path = require('path');

const DEFAULT_URL = 'http://127.0.0.1:31415/mcp';
const HEALTH_TIMEOUT_MS = 2000;
const LIST_TIMEOUT_MS = 5000;
const DEFAULT_CALL_TIMEOUT_MS = 180000;
const MAX_CALL_TIMEOUT_MS = 300000;
const TIMEOUT_MARGIN_MS = 10000;

const NOT_RUNNING_TEXT =
  'FreeLLMAPI не запущен: 127.0.0.1:31415 не отвечает. ' +
  'Попроси пользователя запустить FreeLLMAPI.exe (Пуск → FreeLLMAPI) и после его ответа повтори этот же вызов. ' +
  'Переподключать чат или коннектор не нужно: инструмент подключается при каждом вызове.';

// Used for tools/list while FreeLLMAPI.exe is down; replaced by the live list once it is up.
const FALLBACK_TOOLS = [
  {
    name: 'ask_freellmapi',
    description:
      'Ask a free model through FreeLLMAPI (text only). If FreeLLMAPI.exe is not running, the result says so: ' +
      'ask the user to start it, then retry. No reconnect needed.',
    inputSchema: {
      type: 'object',
      properties: {
        prompt: { type: 'string', description: 'The complete task or question.' },
        system: { type: 'string', description: 'Optional system instructions.' },
        model: { type: 'string', description: 'Model id, named chain, or auto (default auto).' },
        temperature: { type: 'number', minimum: 0, maximum: 2 },
        max_tokens: { type: 'integer', minimum: 1, maximum: 32768 },
        timeout_ms: { type: 'integer', minimum: 1000, maximum: MAX_CALL_TIMEOUT_MS },
      },
      required: ['prompt'],
    },
  },
  {
    name: 'healthcheck',
    description: 'Check whether FreeLLMAPI.exe is running and ready (providers, models). Spends no quota.',
    inputSchema: { type: 'object', properties: {} },
  },
];

// Connection settings: env (set in the stdio connector config) first, then the old HTTP entry in ~/.claude.json.
// The key is never logged or returned.
function readConnection() {
  if (process.env.FREELLMAPI_AUTH || process.env.FREELLMAPI_URL) {
    const headers = process.env.FREELLMAPI_AUTH ? { Authorization: process.env.FREELLMAPI_AUTH } : {};
    return { url: process.env.FREELLMAPI_URL || DEFAULT_URL, headers };
  }
  try {
    const raw = fs.readFileSync(path.join(os.homedir(), '.claude.json'), 'utf8');
    const server = (JSON.parse(raw).mcpServers || {}).freellmapi || {};
    const env = server.env || {};
    const headers = env.FREELLMAPI_AUTH ? { Authorization: env.FREELLMAPI_AUTH } : (server.headers || {});
    return { url: env.FREELLMAPI_URL || server.url || DEFAULT_URL, headers };
  } catch {
    return { url: DEFAULT_URL, headers: {} };
  }
}

function isConnectionError(err) {
  const code = (err && (err.code || (err.cause && err.cause.code))) || '';
  return ['ECONNREFUSED', 'ECONNRESET', 'EHOSTUNREACH', 'UND_ERR_CONNECT_TIMEOUT'].includes(code) ||
    /fetch failed|ECONNREFUSED|Unable to connect/i.test(String(err && err.message));
}

// The server may answer as plain JSON or as an SSE stream ("data: {...}").
// SSE: события разделены пустой строкой, одно событие может занимать несколько строк «data:» (по стандарту их
// склеивают через \n). Раньше бралась только последняя строка «data:» — длинный ответ, разбитый на строки, падал
// на JSON.parse. Берём последнее событие с result/error (перед ним могут идти уведомления о ходе работы).
function parseRpcBody(text) {
  const trimmed = text.trim();
  if (trimmed.startsWith('{')) return JSON.parse(trimmed);
  const events = trimmed.split(/\r?\n\r?\n/)
    .map((block) => block.split(/\r?\n/).filter((l) => l.startsWith('data:')).map((l) => l.slice(5).replace(/^ /, '')).join('\n'))
    .filter((data) => data.trim());
  if (events.length === 0) throw new Error('FreeLLMAPI: пустой ответ');
  const parsed = events.map((data) => { try { return JSON.parse(data); } catch { return null; } }).filter(Boolean);
  const reply = parsed.filter((m) => m.result !== undefined || m.error !== undefined).pop() || parsed.pop();
  if (!reply) throw new Error(`FreeLLMAPI: ответ не JSON: ${events[events.length - 1].slice(0, 200)}`);
  return reply;
}

async function rpc(method, params, timeoutMs) {
  const { url, headers } = readConnection();
  const res = await fetch(url, {
    method: 'POST',
    headers: { ...headers, 'Content-Type': 'application/json', Accept: 'application/json, text/event-stream' },
    body: JSON.stringify({ jsonrpc: '2.0', id: Date.now(), method, params }),
    signal: AbortSignal.timeout(timeoutMs),
  });
  const body = await res.text();
  if (!res.ok) throw new Error(`FreeLLMAPI HTTP ${res.status}: ${body.slice(0, 300)}`);
  const msg = parseRpcBody(body);
  if (msg.error) throw new Error(`FreeLLMAPI: ${msg.error.message || JSON.stringify(msg.error)}`);
  return msg.result;
}

async function isRunning() {
  const { url } = readConnection();
  try {
    const res = await fetch(new URL('/health', url), { signal: AbortSignal.timeout(HEALTH_TIMEOUT_MS) });
    return res.ok;
  } catch {
    return false;
  }
}

// Live initialize + tools/list from FreeLLMAPI, or null when it is not running.
async function fetchRemoteInfo() {
  try {
    const init = await rpc('initialize', {
      protocolVersion: '2025-06-18', capabilities: {}, clientInfo: { name: 'freellmapi-stdio', version: '1.0.0' },
    }, LIST_TIMEOUT_MS);
    const list = await rpc('tools/list', {}, LIST_TIMEOUT_MS);
    return { tools: list.tools || [], instructions: init.instructions || '' };
  } catch {
    return null;
  }
}

// Returns an MCP tools/call result ({content, isError, structuredContent?}). Never throws.
async function callRemoteTool(name, args) {
  const safeArgs = args || {};
  const timeoutMs = Math.min(safeArgs.timeout_ms || DEFAULT_CALL_TIMEOUT_MS, MAX_CALL_TIMEOUT_MS) + TIMEOUT_MARGIN_MS;
  try {
    const result = await rpc('tools/call', { name, arguments: safeArgs }, timeoutMs);
    return { ...result, content: result.content || [{ type: 'text', text: JSON.stringify(result) }] };
  } catch (err) {
    if (isConnectionError(err)) return { content: [{ type: 'text', text: NOT_RUNNING_TEXT }], isError: true };
    return { content: [{ type: 'text', text: `FreeLLMAPI error: ${err.message}` }], isError: true };
  }
}

module.exports = {
  FALLBACK_TOOLS, NOT_RUNNING_TEXT, isRunning, fetchRemoteInfo, callRemoteTool, parseRpcBody, readConnection,
};

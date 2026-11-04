#!/usr/bin/env node
'use strict';

// stdio MCP server "freellmapi": always starts with the chat (even when FreeLLMAPI.exe is off)
// and forwards every tools/call to FreeLLMAPI.exe at call time. While FreeLLMAPI is off it
// offers a short fallback tool list and checks every POLL_MS; once FreeLLMAPI is up it loads the
// full live list and sends notifications/tools/list_changed, so the tools appear without reconnect.

const readline = require('readline');
const proxy = require('./freellmapi-proxy');

const SERVER_INFO = { name: 'freellmapi', version: '1.0.0' };
const POLL_MS = 15000;
const NOT_RUNNING_INSTRUCTIONS =
  'FreeLLMAPI.exe не запущен. Если нужен FreeLLMAPI — попроси пользователя запустить FreeLLMAPI.exe ' +
  '(Пуск → FreeLLMAPI); после этого инструменты заработают сами, переподключать не нужно.';

let liveTools = null;
let instructions = '';
let pollTimer = null;

function send(msg) {
  process.stdout.write(JSON.stringify(msg) + '\n');
}

async function refreshTools() {
  const info = await proxy.fetchRemoteInfo();
  if (!info || info.tools.length === 0) return false;
  liveTools = info.tools;
  instructions = info.instructions;
  return true;
}

function stopPolling() {
  if (!pollTimer) return;
  clearInterval(pollTimer);
  pollTimer = null;
}

function startPolling() {
  if (pollTimer) return;
  pollTimer = setInterval(async () => {
    if (!(await refreshTools())) return;
    stopPolling();
    send({ jsonrpc: '2.0', method: 'notifications/tools/list_changed' });
  }, POLL_MS);
  pollTimer.unref();
}

const ready = refreshTools().then((ok) => { if (!ok) startPolling(); });

async function handle(msg) {
  const { id, method, params } = msg;
  if (method === 'initialize') {
    await ready;
    send({
      jsonrpc: '2.0',
      id,
      result: {
        protocolVersion: (params && params.protocolVersion) || '2025-06-18',
        capabilities: { tools: { listChanged: true } },
        serverInfo: SERVER_INFO,
        instructions: liveTools ? instructions : NOT_RUNNING_INSTRUCTIONS,
      },
    });
    return;
  }
  if (method === 'ping') {
    send({ jsonrpc: '2.0', id, result: {} });
    return;
  }
  if (method === 'tools/list') {
    if (!liveTools && (await refreshTools())) stopPolling();
    send({ jsonrpc: '2.0', id, result: { tools: liveTools || proxy.FALLBACK_TOOLS } });
    return;
  }
  if (method === 'tools/call') {
    const result = await proxy.callRemoteTool(params && params.name, (params && params.arguments) || {});
    send({ jsonrpc: '2.0', id, result });
    if (!liveTools && !result.isError && (await refreshTools())) {
      stopPolling();
      send({ jsonrpc: '2.0', method: 'notifications/tools/list_changed' });
    }
    return;
  }
  send({ jsonrpc: '2.0', id, error: { code: -32601, message: `Method not found: ${method}` } });
}

// Exit when stdin closes, but only after running calls have answered.
let pending = 0;
let closing = false;
function exitIfIdle() { if (closing && pending === 0) process.exit(0); }

const rl = readline.createInterface({ input: process.stdin });
rl.on('line', (line) => {
  let msg;
  try {
    msg = JSON.parse(line.trim());
  } catch {
    return;
  }
  if (!msg || msg.id === undefined) return; // notification
  pending += 1;
  handle(msg)
    .catch((err) => send({ jsonrpc: '2.0', id: msg.id, error: { code: -32603, message: err.message } }))
    .finally(() => { pending -= 1; exitIfIdle(); });
});
rl.on('close', () => { closing = true; exitIfIdle(); });

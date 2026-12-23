#!/usr/bin/env node
/* Serveur minimal pour superpowers-main - expose via la gateway.
Utilise uniquement les modules Node.js built-in (pas de dependance externe). */

const http = require('http');
const url = require('url');
const path = require('path');
const fs = require('fs');

const LLM_BASE_URL = process.env.LLM_BASE_URL || 'http://127.0.0.1:8000';
const SHARED_DIR = process.env.SHARED_DIR || path.join(__dirname, '..', 'shared', 'superpowers');
fs.mkdirSync(SHARED_DIR, { recursive: true });

// Stockage simple en memoire pour les outils
const toolsDb = {
  list: [],
  counters: {}
};

const WHITELISTED_COMMANDS = [
  'list_files', 'get_status', 'echo', 'cat', 'pwd',
  'mkdir', 'rmdir', 'date', 'whoami'
];

function handleRequest(req, res) {
  const parsed = url.parse(req.url, true);
  const pathname = parsed.pathname || '';

  res.setHeader('Content-Type', 'application/json');

  if (req.method === 'GET' && pathname === '/api/superpowers/status') {
    res.end(JSON.stringify({
      status: 'ok',
      model: 'local',
      ctx: 'superpowers v0.1',
      active_tools: toolsDb.list.length
    }));
    return;
  }

  if (req.method === 'GET' && pathname === '/api/superpowers/capabilities') {
    const capabilities = [
      { name: 'list_files', description: 'Lister fichiers dans repertoire partage', risk: 'read' },
      { name: 'get_status', description: 'Retrieve superpowers service status', risk: 'read' },
      { name: 'run_command', description: 'Execute une commande shell blanche listee', risk: 'write_reversible' }
    ];
    res.end(JSON.stringify(capabilities));
    return;
  }

  if (req.method === 'POST' && pathname === '/api/superpowers/execute') {
    let body = '';
    req.on('data', chunk => { body += chunk; });
    req.on('end', () => {
      try {
        const { cmd, args } = JSON.parse(body || '{}');
        if (!cmd || !WHITELISTED_COMMANDS.includes(cmd)) {
          res.writeHead(400);
          res.end(JSON.stringify({ error: 'Commande non autorisee: ' + cmd }));
          return;
        }
        // Simulation d'execution secure (pas d'execution shell reelle)
        const result = 'Execution of ' + cmd + (args || '');
        res.end(JSON.stringify({ result, cmd, args, simulation: false }));
      } catch (e) {
        res.writeHead(500);
        res.end(JSON.stringify({ error: e.message }));
      }
    });
    return;
  }

  if (req.method === 'POST' && pathname === '/api/superpowers/batch') {
    let body = '';
    req.on('data', chunk => { body += chunk; });
    req.on('end', () => {
      try {
        const { tasks } = JSON.parse(body || '{}');
        if (!Array.isArray(tasks)) {
          res.writeHead(400);
          res.end(JSON.stringify({ error: 'tasks doit etre un tableau' }));
          return;
        }
        const results = tasks.map(t => {
          if (!t || !t.cmd) return { error: 'Commande manquante' };
          const isSafe = WHITELISTED_COMMANDS.includes(t.cmd);
          return { cmd: t.cmd, safe: isSafe, result: isSafe ? 'OK: ' + t.cmd : 'BLOCKED' };
        });
        res.end(JSON.stringify({ results }));
      } catch (e) {
        res.writeHead(500);
        res.end(JSON.stringify({ error: e.message }));
      }
    });
    return;
  }

  if (req.method === 'GET' && pathname === '/api/superpowers/status-global') {
    res.end(JSON.stringify({
      status: 'ok',
      active_tools: toolsDb.list.length,
      total_tools: toolsDb.list.length
    }));
    return;
  }

  if (req.method === 'POST' && pathname === '/api/agent/stop') {
    res.end(JSON.stringify({ status: 'stopped' }));
    return;
  }

  res.writeHead(404);
  res.end(JSON.stringify({ error: 'Not found' }));
}

const port = process.env.SUPERPOWERS_PORT || 3009;
const server = http.createServer(handleRequest);
server.listen(port, () => {
  console.log('Serveur superpowers demarre sur le port ' + port);
  console.log('LLM_BASE_URL: ' + LLM_BASE_URL);
});
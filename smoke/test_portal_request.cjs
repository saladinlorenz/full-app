const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

const html = fs.readFileSync(path.join(__dirname, '../portal/index.html'), 'utf8');
const sendSource = html.slice(html.indexOf('async function send(){'), html.indexOf('function stopWatching(){'));

test('La syntaxe de tous les scripts du portail est valide', () => {
  for (const match of html.matchAll(/<script\b[^>]*>([\s\S]*?)<\/script>/gi)) {
    if (match[1].trim()) new vm.Script(match[1]);
  }
});

test('Une précision voyage séparément, sans question de l’agent ni anciens fichiers dans le message', async () => {
  const chat = { messages: [], files: [{ path: 'new.pdf', name: 'new.pdf' }],
    followUp: { request: 'Crée une vidéo', replies: [], files: ['old.pdf'], question: 'un PDF sur l’Afrique ?' } };
  const elements = { prompt: { value: 'les civilisations anciennes' }, sendBtn: { disabled: false }, sendMode: { value: 'plan' } };
  let sent;
  const noop = () => {};
  const ctx = vm.createContext({
    state: { chat }, $: (id) => elements[id],
    api: async (url, options) => { sent = { url, ...JSON.parse(options.body) }; return { status: 'needs_input', reply: 'Précisez',
      clarification: { request: 'Crée une vidéo', replies: ['les civilisations anciennes'], files: ['old.pdf', 'new.pdf'] } }; },
    renderAttachments: noop, updateComposer: noop, addMessage: noop, persistWorkspace: noop, renderMessages: noop, t: (key) => key,
  });
  await vm.runInContext(sendSource + '\nsend()', ctx);
  assert.equal(sent.message, 'les civilisations anciennes');
  assert.deepEqual(sent.files, ['new.pdf']);
  assert.equal(sent.options.clarification.request, 'Crée une vidéo');
  assert.equal(sent.options.clarification.question, undefined);
  assert.equal(chat.followUp.replies[0], 'les civilisations anciennes');
  assert.equal(sent.url, '/chef/prepare');
});

test('Les anciennes précisions contenant des questions fusionnées ne sont pas rejouées', async () => {
  const chat = { runId: 'wf_same_chat', messages: [], files: [], followUp: { message: 'Ancienne demande\nQuestion de l’agent', files: ['old.pdf'] } };
  const elements = { prompt: { value: 'Crée un PDF sur les étoiles' }, sendBtn: { disabled: false }, sendMode: { value: 'plan' } };
  let sent;
  const noop = () => {};
  const ctx = vm.createContext({ state: { chat }, $: (id) => elements[id],
    api: async (url, options) => { sent = JSON.parse(options.body); return { status: 'answered', reply: 'test' }; },
    renderAttachments: noop, updateComposer: noop, addMessage: noop, persistWorkspace: noop, renderMessages: noop, t: (key) => key,
  });
  await vm.runInContext(sendSource + '\nsend()', ctx);
  assert.equal(sent.message, 'Crée un PDF sur les étoiles');
  assert.deepEqual(sent.files, []);
  assert.equal(sent.options.clarification, undefined);
  assert.equal(sent.options.context_workflow, 'wf_same_chat');
});

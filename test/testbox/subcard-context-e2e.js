#!/usr/bin/env node
// Real Codex history inheritance into a separately owned child Card/worktree.
const {chromium} = require('../../desktop/node_modules/playwright');
const {terminalText} = require('./terminal-text');
const {execFileSync} = require('node:child_process');
const assert = require('node:assert/strict');
const base = process.env.STRAY_TESTBOX_URL || 'http://127.0.0.1:19882';
const container = process.env.STRAY_TESTBOX_CONTAINER || 'stray-child-context-test';
if (new URL(base).port === '9876') throw new Error('Production is not a fixture');
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
async function poll(label, fn, timeout = 90000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const value = await fn();
    if (value) return value;
    await delay(250);
  }
  throw new Error(label + ' timed out');
}

async function main() {
  const browser = await chromium.launch({headless:true});
  const context = await browser.newContext({viewport:{width:1440,height:900}});
  const api = async (path, body) => {
    const r = await context.request[body ? 'post' : 'get'](base + path, body ? {data:body} : {});
    const value = await r.json();
    if (!r.ok()) throw new Error(path + ': ' + JSON.stringify(value));
    return value;
  };
  const state = id => api('/api/card-state?card_id=' + encodeURIComponent(id));
  async function send(sid, text) {
    await poll('input ready', async () => {
      const r = await context.request.post(base + '/api/send', {data:{sid,text}});
      if (r.ok()) return true;
      const value = await r.json();
      if (value.retryable) return false;
      throw new Error(JSON.stringify(value));
    });
  }
  let parent, child, childTerminal;
  const started = Date.now();
  try {
    const marker = 'CHILD_MEMORY_' + Date.now();
    parent = await api('/api/new-session', {agent:'codex',cwd:'/workspace/sandbox',name:'Context parent'});
    const terminal = await context.newPage();
    await terminal.goto(base + parent.url);
    await send(parent.token, 'Remember this exact token: ' + marker + '. Reply only with that token. Do not use tools.');
    const before = await poll('parent history', async () => {
      const s = (await state(parent.card_id)).card;
      const text = await terminalText(terminal);
      if (/not logged in|quota exceeded|usage limit reached/i.test(text)) throw new Error('Agent environment: ' + text.slice(-500));
      return s.agent_activity === 'done_unread' && s;
    });
    console.log('parent history ready', Date.now() - started);
    const board = await context.newPage();
    await board.goto(base);
    await board.waitForFunction(() => typeof window.openTerminal === 'function');
    await board.evaluate(sid => openTerminal(null, sid), before.current_session_id);
    const response = board.waitForResponse(r => r.url().endsWith('/api/new-session') && r.request().method() === 'POST');
    await board.locator('.family-nav-actions .tside-inherit').click();
    await board.getByRole('dialog', {name:'继承哪张卡？'}).getByRole('button', {name:'主卡 Context parent',exact:true}).click();
    child = await (await response).json();
    assert.equal(child.inherited_context, true);
    await board.close();
    childTerminal = await context.newPage();
    await childTerminal.goto(base + child.url);
    // Codex may keep a freshly forked TUI unbound until its first new prompt.
    // The Card already exists and its launch token owns that first input.
    await poll('inherited terminal ready', async () => (await terminalText(childTerminal)).includes(marker));
    assert.equal((await state(child.card_id)).card.agent_activity, 'needs_user');
    await send(child.token, 'What exact token did I ask you to remember? Reply only with that token; do not use tools.');
    const bound = await poll('child binding', async () => {
      const s = (await state(child.card_id)).card;
      return s.current_conversation_id && s.current_session_id && s;
    });
    assert.equal(bound.parent_id, parent.card_id);
    assert.notEqual(bound.current_session_id, before.current_session_id);
    assert.notEqual(bound.current_conversation_id, before.current_conversation_id);
    assert.notEqual(bound.worktree, before.cwd);
    assert.equal(bound.launcher, before.launcher);
    console.log('isolated child bound', Date.now() - started);
    await poll('inherited memory response', async () => {
      const s = (await state(child.card_id)).card;
      const text = await terminalText(childTerminal);
      return s.agent_activity === 'done_unread' && text.includes(marker);
    });
    // The new answer (not a historical terminal repaint) must contain the token.
    const result = (await state(child.card_id)).card;
    const transcript = result.conversations.find(c => c.id === result.current_conversation_id).transcript_path;
    const proof = JSON.parse(execFileSync('docker', ['exec', '-u', 'stray', container, 'python3', '-c',
      "import json,sys; rows=[json.loads(x) for x in open(sys.argv[1])]; messages=[r['payload'] for r in rows if r.get('type')=='response_item' and r.get('payload',{}).get('role')=='assistant' and r.get('payload',{}).get('type')=='message']; print(json.dumps({'meta':rows[0]['payload'],'answer':messages[-1]}))", transcript], {encoding:'utf8'}));
    assert.equal(proof.meta.forked_from_id, before.current_session_id);
    assert.equal(proof.meta.cwd, bound.worktree);
    assert.ok(JSON.stringify(proof.answer).includes(marker));
    const after = (await state(parent.card_id)).card;
    assert.equal(after.current_session_id, before.current_session_id);
    assert.equal(after.current_conversation_id, before.current_conversation_id);
    assert.equal(after.sessions.length, before.sessions.length);
    assert.equal(after.turns.length, before.turns.length);
    console.log('PASS: inherited memory, separate Card/Conversation/worktree, parent unchanged', Date.now() - started);
  } catch (error) {
    if (childTerminal) console.error('Child terminal:', (await terminalText(childTerminal)).slice(-2500));
    throw error;
  } finally {
    if (child?.card_id) await api('/api/subcard-close', {id:child.card_id,force:true,event_id:'test-child-close-' + Date.now()}).catch(console.error);
    if (parent?.card_id) await api('/api/delete', {id:parent.card_id,event_id:'test-parent-close-' + Date.now()}).catch(console.error);
    // Delete commits before the serve-owned cleanup job finishes. Do not leak
    // transient deleted-holder audit errors into the next lifecycle scenario.
    const owned = new Set([child?.card_id, parent?.card_id].filter(Boolean));
    if (owned.size) await poll('test Card cleanup', async () => {
      const control = await api('/api/control-plane');
      return !(control.audit?.errors || []).some(error => owned.has(error.card_id));
    });
    await browser.close();
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });

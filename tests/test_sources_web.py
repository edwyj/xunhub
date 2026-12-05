"""Exercise the account section and first-run prompt in listen.js with a fake desktop host."""
from pathlib import Path
import shutil
import subprocess
import unittest


_DOM = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

class Element {
  constructor(tag = '') {
    this.tag = tag;
    this.children = [];
    this.handlers = {};
    this.textContent = '';
    this.value = '';
    this.open = false;
    this.hidden = false;
    this.disabled = false;
    this.checked = false;
    this.style = {};
  }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  setAttribute() {}
  showModal() { this.open = true; }
  close() { this.open = false; this.handlers.close?.({}); }
  focus() {}
  addEventListener(name, callback) { this.handlers[name] = callback; }
  emit(name) { return this.handlers[name]?.({preventDefault() {}}); }
  querySelector() { return null; }
}

const elements = new Map();
const id = name => {
  if (!elements.has(name)) elements.set(name, new Element());
  return elements.get(name);
};
let dialogMarkup = '';
id('monitor-button');
const document = {
  body: {
    insertAdjacentHTML(position, html) {
      assert.equal(position, 'beforeend');
      dialogMarkup = html;
      for (const [, name] of html.matchAll(/\bid="([^"]+)"/g)) id(name);
    },
  },
  events: {},
  addEventListener(name, callback) { this.events[name] = callback; },
  dispatchEvent(event) { this.events[event.type]?.(event); },
  getElementById: name => elements.get(name) ?? null,
  createElement: tag => new Element(tag),
};
class CustomEvent {
  constructor(type, options = {}) { this.type = type; this.detail = options.detail; }
}

const bound = {
  wechat: {configured: false, account: ''},
  qq: {configured: false, account: ''},
};
const catalog = {
  platforms: {qq: false, wechat: false},
  targets: [{platform: 'qq', kind: 'group', target_id: '1001', source_id: 'qq-source',
             name: '虚构通知群', enabled: false, revision: 1}],
};
const posted = [];
const uiPatches = [];
const events = [];
let firstRun = process.argv[2] === 'first-run';
let confirmAnswer = false;
let confirmations = 0;
const confirmMessages = [];
const webview = {
  handlers: {},
  addEventListener(name, callback) { this.handlers[name] = callback; },
  postMessage(message) {
    posted.push(message);
    if (message.command === 'state') {
      queueMicrotask(() => reply(message, {ok: true, platforms: structuredClone(bound)}));
    }
  },
};
const fetch = async (path, options = {}) => {
  if (path === '/api/ui-state') {
    if (options.method === 'PUT') {
      uiPatches.push(JSON.parse(options.body));
      return {ok: true, json: async () => ({})};
    }
    return {ok: true, json: async () => firstRun
      ? {sources_intro_shown: false, onboarding: {status: 'pending', step: 1}}
      : {sources_intro_shown: true, onboarding: {status: 'done', step: 0}}};
  }
  assert.equal(path, '/api/monitoring');
  return {ok: true, json: async () => structuredClone(catalog)};
};
function descendants(root) { return [root, ...root.children.flatMap(descendants)]; }
function reply(message, payload) {
  webview.handlers.message({data: {
    type: 'xunhub:sources-reply', id: message.id, command: message.command, ...payload,
  }});
}
function last(command) { return posted.filter(item => item.command === command).at(-1); }
async function tick(ms = 30) { await new Promise(resolve => setTimeout(resolve, ms)); }

const context = {
  document, fetch, AbortSignal, CustomEvent, URLSearchParams,
  window: {
    chrome: {webview}, setTimeout, clearTimeout,
    confirm(message) { confirmations += 1; confirmMessages.push(message); return confirmAnswer; },
  },
  location: {search: ''},
};
const originalDispatch = document.dispatchEvent.bind(document);
document.dispatchEvent = event => { events.push(event.type); originalDispatch(event); };

(async () => {
  vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), context);

  if (firstRun) {
    await new Promise(resolve => setTimeout(resolve, 50));
    assert.equal(id('monitor-dialog').open, true);
    assert.deepEqual(uiPatches, [{sources_intro_shown: true}]);
    return;
  }

  if (process.argv[2] === 'zero') {
    await id('monitor-button').emit('click');
    id('source-connect-auto').emit('click');
    const discovering = id('source-consent-start').emit('click');
    reply(last('discover'), {ok: true, candidates: []});
    await discovering;
    assert.equal(id('source-candidates').hidden, true);
    assert.equal(id('source-account-empty').hidden, false);
    assert.equal(id('source-connect-manual').hidden, false);
    assert.match(id('source-account-error').textContent, /没有找到|手动选择/);
    return;
  }

  await id('monitor-button').emit('click');
  assert.equal(id('monitor-dialog').open, true);
  assert.equal(id('source-account-empty').hidden, false);
  assert.match(id('monitor-intro').textContent, /先接入账号/);

  // Consent is required before discovery.
  id('monitor-tab-qq').emit('click');
  id('source-connect-auto').emit('click');
  assert.equal(id('source-consent').hidden, false);
  assert.equal(posted.filter(item => item.command === 'discover').length, 0);
  const discovering = id('source-consent-start').emit('click');
  const discovery = last('discover');
  assert.equal(discovery.platform, 'qq');
  assert.equal(discovery.type, 'xunhub:sources');
  assert.equal(typeof discovery.id, 'string');

  // A QQ result must not appear on the WeChat tab.
  id('monitor-tab-wechat').emit('click');
  reply(discovery, {ok: true, candidates: [
    {path: 'C:\\Users\\someone\\Documents\\Tencent Files\\123456', account: '123456'},
  ]});
  await discovering;
  assert.equal(id('source-candidates').hidden, true);
  id('monitor-tab-qq').emit('click');
  assert.equal(id('source-candidates').hidden, false);
  const radios = descendants(id('source-candidate-list')).filter(item => item.tag === 'input');
  assert.equal(radios.length, 1);
  assert.equal(radios[0].checked, true);
  assert.equal(id('source-candidates-save').disabled, false);

  // Confirming saves the selected account and refreshes the chat list.
  catalog.platforms.qq = true;
  bound.qq = {configured: true, account: '123456'};
  const saving = id('source-candidates-save').emit('click');
  const save = last('save');
  assert.equal(save.platform, 'qq');
  assert.equal(save.path, 'C:\\Users\\someone\\Documents\\Tencent Files\\123456');
  reply(save, {ok: true, platform: 'qq', account: '123456', platforms: structuredClone(bound)});
  await saving;
  assert.equal(id('source-connected').hidden, false);
  assert.equal(id('source-connected-name').textContent, '123456');
  assert.match(id('source-account-status').textContent, /已接入QQ账号/);
  assert.ok(events.includes('xunhub:sources-saved'));

  // A failed reload keeps the previous binding and offers a retry.
  id('source-change').emit('click');
  assert.equal(id('source-account-empty').hidden, false);
  const choosing = id('source-connect-manual').emit('click');
  const choose = last('choose');
  assert.equal(choose.platform, 'qq');
  reply(choose, {ok: true, path: 'C:\\Users\\someone\\Documents\\Tencent Files\\654321', account: '654321'});
  await choosing;
  assert.equal(id('source-candidates').hidden, false);
  const retrying = id('source-candidates-save').emit('click');
  reply(last('save'), {ok: false, code: 'reload_failed', message: '接入设置没有生效，已恢复原来的账号。请稍后重试。'});
  await retrying;
  assert.match(id('source-account-error').textContent, /已恢复原来的账号/);
  assert.equal(id('source-candidates').hidden, false);

  // Both platforms are connected; account changes are serialized in the host.
  id('source-candidates-cancel').emit('click');
  bound.wechat = {configured: true, account: 'wxid_fictional'};
  catalog.platforms.wechat = true;
  id('monitor-refresh').emit('click');
  await tick();
  assert.equal(id('source-connected').hidden, false);

  id('source-change').emit('click');
  const rechoosing = id('source-connect-manual').emit('click');
  reply(last('choose'), {ok: true, path: 'C:\\Users\\someone\\Documents\\Tencent Files\\777777', account: '777777'});
  await rechoosing;
  const rewriting = id('source-candidates-save').emit('click');
  const rewrite = last('save');
  // Switching tabs stays possible, but every account action is disabled while
  // the other platform's write is still running.
  id('monitor-tab-wechat').emit('click');
  assert.equal(id('source-connect-auto').disabled, true);
  assert.equal(id('source-connect-manual').disabled, true);
  assert.equal(id('source-change').disabled, true);
  assert.equal(id('source-disconnect').disabled, true);
  assert.match(id('source-account-status').textContent, /正在更新QQ/);
  bound.qq = {configured: true, account: '777777'};
  reply(rewrite, {ok: true, platform: 'qq', account: '777777', platforms: structuredClone(bound)});
  await rewriting;
  assert.equal(id('source-disconnect').disabled, false);
  assert.equal(id('source-connected').hidden, false);

  // Disconnecting asks once; cancelling keeps the account.
  id('source-disconnect').emit('click');
  assert.equal(confirmations, 1);
  assert.match(confirmMessages[0], /停止接收此微信账号的新消息。已收录的通知仍可查看/);
  assert.equal(posted.filter(item => item.command === 'disconnect').length, 0);
  assert.equal(id('source-connected').hidden, false);

  // A reload failure keeps the dialog and the account in place.
  confirmAnswer = true;
  id('source-disconnect').emit('click');
  const failing = last('disconnect');
  assert.equal(failing.platform, 'wechat');
  reply(failing, {ok: false, code: 'reload_failed', message: '解除没有生效，已恢复原来的接入。请稍后重试。'});
  await tick();
  assert.equal(id('source-connected').hidden, false);
  assert.match(id('source-account-error').textContent, /已恢复原来的接入/);

  // Confirming turns off only WeChat; QQ stays connected.
  id('source-disconnect').emit('click');
  const disconnecting = last('disconnect');
  bound.wechat = {configured: false, account: ''};
  reply(disconnecting, {ok: true, platform: 'wechat', platforms: structuredClone(bound)});
  await tick();
  assert.equal(id('source-connected').hidden, true);
  assert.equal(id('source-account-empty').hidden, false);
  assert.match(id('source-account-status').textContent, /已停止接收微信/);
  id('monitor-tab-qq').emit('click');
  assert.equal(id('source-connected').hidden, false);
  assert.equal(id('source-disconnect').disabled, false);
})().catch(error => { console.error(error); process.exitCode = 1; });

"""


class SourcesWebTests(unittest.TestCase):
    def run_node(self, mode):
        node = shutil.which('node')
        self.assertIsNotNone(node, 'Node is required for the local DOM behavior check')
        script = Path(__file__).resolve().parents[1] / 'xunhub' / 'web' / 'listen.js'
        result = subprocess.run([node, '-e', _DOM, str(script), mode],
                                text=True, encoding='utf-8', capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_account_consent_discovery_switch_and_save(self):
        self.run_node('account')

    def test_first_run_prompt_consumes_the_marker(self):
        self.run_node('first-run')

    def test_zero_results_keep_the_manual_option(self):
        self.run_node('zero')


if __name__ == '__main__':
    unittest.main()

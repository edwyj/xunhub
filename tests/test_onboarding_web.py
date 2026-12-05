"""Exercise the five-step guide state machine without a real browser."""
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
    this.hidden = false;
    this.style = {};
    this.offsetHeight = 120;
    this.isConnected = true;
  }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  setAttribute() {}
  addEventListener(name, callback) { this.handlers[name] = callback; }
  emit(name) { return this.handlers[name]?.({preventDefault() {}, stopPropagation() {}}); }
  focus() {}
  getBoundingClientRect() { return {left: 120, top: 120, right: 260, bottom: 160, width: 140, height: 40}; }
}

const elements = new Map();
const id = name => {
  if (!elements.has(name)) elements.set(name, new Element());
  return elements.get(name);
};
const documents = new Map();
const document = {
  events: {},
  body: Object.assign(new Element('body'), {
    insertAdjacentHTML(position, html) {
      for (const [, name] of html.matchAll(/\bid="([^"]+)"/g)) id(name);
    },
  }),
  addEventListener(name, callback) { this.events[name] = callback; },
  dispatchEvent(event) { this.events[event.type]?.(event); },
  getElementById: name => elements.get(name) ?? null,
  querySelector(selector) {
    if (!documents.has(selector)) documents.set(selector, new Element('a'));
    return documents.get(selector);
  },
};
class CustomEvent {
  constructor(type, options = {}) { this.type = type; this.detail = options.detail; }
}
Object.defineProperty(document.body, 'classList', {value: {
  contains: name => ['brief-page', 'digest-page'].includes(name),
}});
id('open-guide');
id('monitor-button');
id('digest-refresh');

const saved = [];
const events = [];
const mode = process.argv[2] || 'pending';
const fetch = async (path, options = {}) => {
  assert.equal(path, '/api/ui-state');
  if (options.method === 'PUT') {
    saved.push(JSON.parse(options.body));
    return {ok: true, json: async () => ({})};
  }
  if (mode === 'paused') {
    return {ok: true, json: async () => ({sources_intro_shown: true, onboarding: {status: 'paused', step: 3}})};
  }
  return {ok: true, json: async () => mode === 'complete'
    ? {sources_intro_shown: true, onboarding: {status: 'done', step: 0}}
    : {sources_intro_shown: true, onboarding: {status: 'pending', step: 1}}};
};
const originalDispatch = document.dispatchEvent.bind(document);
document.dispatchEvent = event => { events.push(event.type); originalDispatch(event); };
const context = {
  document, fetch, AbortSignal, CustomEvent, URLSearchParams, setTimeout, clearTimeout,
  window: {innerWidth: 1200, innerHeight: 800, addEventListener() {}, setTimeout, clearTimeout},
};
async function settle() { await new Promise(resolve => setTimeout(resolve, 15)); }
async function wait(ms) { await new Promise(resolve => setTimeout(resolve, ms)); }
function clickDocument(selector) {
  document.events.click({target: {closest: value => value === selector ? {} : null},
                         preventDefault() {}, stopPropagation() {}});
}
function pressEscape() {
  document.events.keydown({key: 'Escape', preventDefault() {}, stopPropagation() {}});
}

(async () => {
  vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), context);
  await settle();

  if (mode === 'complete') {
    assert.equal(elements.has('xunhub-guide'), false);
    await id('open-guide').emit('click');
    assert.equal(id('xunhub-guide').hidden, false);
    assert.equal(id('guide-progress').textContent, '1 / 5');
    return;
  }

  if (mode === 'paused') {
    assert.equal(elements.has('xunhub-guide'), false);
    assert.deepEqual(saved, []);
    await id('open-guide').emit('click');
    assert.equal(id('xunhub-guide').hidden, false);
    assert.equal(id('guide-progress').textContent, '3 / 5');
    assert.deepEqual(saved.at(-1), {onboarding: {status: 'pending', step: 3}});
    return;
  }

  assert.equal(id('xunhub-guide').hidden, false);
  assert.equal(id('guide-progress').textContent, '1 / 5');
  assert.match(id('guide-title').textContent, /接入消息来源/);
  assert.deepEqual(saved.at(-1), {onboarding: {status: 'pending', step: 1}});

  id('guide-next').emit('click');
  await settle();
  assert.equal(id('guide-progress').textContent, '2 / 5');
  assert.deepEqual(saved.at(-1), {onboarding: {status: 'pending', step: 2}});

  // Following a conversation moves to step 3 once the delayed callback runs.
  document.dispatchEvent(new CustomEvent('xunhub:sources-followed', {detail: {enabled: true}}));
  await wait(450);
  assert.equal(id('guide-progress').textContent, '3 / 5');
  assert.deepEqual(saved.at(-1), {onboarding: {status: 'pending', step: 3}});

  // Two quick notification clicks schedule two callbacks for step 3; only the
  // first may advance the guide.
  clickDocument('#item-list .item');
  clickDocument('#item-list .item');
  await wait(600);
  assert.equal(id('guide-progress').textContent, '4 / 5');
  assert.deepEqual(saved.at(-1), {onboarding: {status: 'pending', step: 4}});

  // A paused run discards callbacks scheduled before it; resuming keeps step 4.
  clickDocument('#digest-refresh');
  pressEscape();
  await settle();
  assert.equal(id('xunhub-guide').hidden, true);
  assert.deepEqual(saved.at(-1), {onboarding: {status: 'paused', step: 4}});
  await id('open-guide').emit('click');
  assert.equal(id('guide-progress').textContent, '4 / 5');
  assert.deepEqual(saved.at(-1), {onboarding: {status: 'pending', step: 4}});
  await wait(600);
  assert.equal(id('guide-progress').textContent, '4 / 5');

  clickDocument('#digest-refresh');
  await wait(600);
  assert.equal(id('guide-progress').textContent, '5 / 5');
  assert.equal(id('guide-next').textContent, '完成');

  id('guide-next').emit('click');
  await settle();
  assert.equal(id('xunhub-guide').hidden, true);
  assert.deepEqual(saved.at(-1), {onboarding: {status: 'done', step: 5}});
  assert.ok(events.includes('xunhub:guide-finish'));

  // Replaying starts from the beginning; Escape pauses and keeps the step.
  await id('open-guide').emit('click');
  assert.equal(id('guide-progress').textContent, '1 / 5');
  pressEscape();
  await settle();
  assert.equal(id('xunhub-guide').hidden, true);
  assert.deepEqual(saved.at(-1), {onboarding: {status: 'paused', step: 1}});
  await id('open-guide').emit('click');
  assert.equal(id('guide-progress').textContent, '1 / 5');

  id('guide-exit').emit('click');
  await settle();
  assert.equal(id('xunhub-guide').hidden, true);
  assert.deepEqual(saved.at(-1), {onboarding: {status: 'skipped', step: 1}});

  // Skipping is closed for good; the entry replays from the first step.
  await id('open-guide').emit('click');
  assert.equal(id('guide-progress').textContent, '1 / 5');
})().catch(error => { console.error(error); process.exitCode = 1; });

"""


class OnboardingWebTests(unittest.TestCase):
    def run_node(self, mode):
        node = shutil.which('node')
        self.assertIsNotNone(node, 'Node is required for the local DOM behavior check')
        script = Path(__file__).resolve().parents[1] / 'xunhub' / 'web' / 'onboarding.js'
        result = subprocess.run([node, '-e', _DOM, str(script), mode],
                                text=True, encoding='utf-8', capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_pending_guide_walks_finishes_pauses_and_skips(self):
        self.run_node('pending')

    def test_completed_guide_stays_quiet_until_replayed(self):
        self.run_node('complete')

    def test_paused_guide_stays_closed_until_resumed(self):
        self.run_node('paused')


if __name__ == '__main__':
    unittest.main()

"""Exercise the monitoring control with a fictional catalog and no collectors."""
from pathlib import Path
import shutil
import subprocess
import unittest


_DOM = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

class Element {
  constructor() {
    this.children = [];
    this.handlers = {};
    this.textContent = '';
    this.value = '';
    this.open = false;
  }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  setAttribute() {}
  showModal() { this.open = true; }
  close() { this.open = false; }
  focus() {}
  addEventListener(name, callback) { this.handlers[name] = callback; }
  emit(name) { return this.handlers[name]?.({preventDefault() {}}); }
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
  createElement: tag => Object.assign(new Element(), {tag}),
};
class CustomEvent {
  constructor(type, options = {}) { this.type = type; this.detail = options.detail; }
}
const targets = [
  {platform: 'wechat', kind: 'group', target_id: 'class@chatroom', source_id: 'fictional-class', name: '虚构课程群', enabled: true, revision: 2},
  {platform: 'qq', kind: 'direct', target_id: '1234', source_id: 'fictional-direct', name: '虚构同学', enabled: false, revision: 3},
  {platform: 'wechat', kind: 'group', target_id: 'legacy@chatroom', source_id: 'fictional-legacy', name: '历史关注群', enabled: true, revision: 6},
];
const requests = [];
const catalog = () => ({platforms: {qq: true, wechat: true}, targets});
const fetch = async (path, options) => {
  assert.equal(path, '/api/monitoring');
  requests.push(options);
  if (options.method === 'PUT') {
    const update = JSON.parse(options.body);
    const entry = targets.find(row => row.platform === update.platform && row.kind === update.kind && row.target_id === update.target_id);
    if (!entry || entry.revision !== update.revision) {
      return {ok: false, status: 409, json: async () => ({detail: '关注设置已更新'})};
    } else {
      entry.enabled = update.enabled;
      entry.revision++;
    }
  }
  return {ok: true, json: async () => structuredClone(catalog())};
};

function descendants(root) { return [root, ...root.children.flatMap(descendants)]; }
function rows() { return descendants(id('monitor-list')); }
function button(label) { return rows().find(row => row.tag === 'button' && row.textContent === label); }
function messages() { return rows().map(row => row.textContent).join(' '); }

(async () => {
  vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), {document, fetch, AbortSignal, CustomEvent, URLSearchParams, window: {}, location: {search: ''}});
  assert.doesNotMatch(dialogMarkup, /其他接收记录|按编号添加/);
  assert.equal(document.getElementById('monitor-form'), null);
  await id('monitor-button').emit('click');
  assert.equal(id('monitor-dialog').open, true);
  assert.match(messages(), /虚构课程群/);
  assert.doesNotMatch(messages(), /虚构同学/);
  assert.match(messages(), /群聊/);
  const toggle = button('取消关注');
  assert.ok(toggle);
  document.dispatchEvent(new CustomEvent('xunhub:source-status', {detail: {
    sources: [
      {id: 'fictional-class', platform: 'wechat', name: '不同的历史名称', status: 'received', last_received_at: '2026-11-24T02:45:00Z', collector_state: 'receiving'},
      {id: 'fictional-orphan', platform: 'manual', name: '历史导入', status: 'manual'},
    ], collectors: [{id: 'wechat_background', state: 'receiving'}], stale: false,
  }}));
  assert.match(messages(), /最近收到.*10:45.*读取中/);
  assert.match(id('monitor-collector').textContent, /微信接收.*读取中/);
  assert.equal(button('取消关注'), toggle);
  assert.doesNotMatch(messages(), /不同的历史名称|历史导入/);

  id('monitor-search').value = '课程';
  id('monitor-search').emit('input');
  id('monitor-tab-qq').emit('click');
  assert.doesNotMatch(messages(), /虚构课程群/);
  assert.match(messages(), /虚构同学/);
  assert.match(messages(), /私聊/);
  assert.equal(requests.length, 1);

  id('monitor-search').value = '虚构同学';
  id('monitor-search').emit('input');
  assert.doesNotMatch(messages(), /虚构课程群/);
  await button('关注').emit('click');
  assert.deepEqual(JSON.parse(requests.at(-1).body), {
    platform: 'qq', kind: 'direct', target_id: '1234', enabled: true, revision: 3,
  });
  assert.ok(button('取消关注'));
  assert.match(id('monitor-status').textContent, /已关注/);

  targets[1].revision++;
  await button('取消关注').emit('click');
  assert.equal(requests.at(-1).method, 'GET');
  assert.ok(button('取消关注'));
  assert.match(id('monitor-status').textContent, /关注设置已更新/);
  await button('取消关注').emit('click');
  assert.equal(JSON.parse(requests.at(-1).body).revision, 5);
  assert.ok(button('关注'));
  assert.match(id('monitor-status').textContent, /已取消关注/);

  id('monitor-tab-wechat').emit('click');
  assert.equal(id('monitor-search').value, '课程');
  assert.match(messages(), /虚构课程群/);
  assert.doesNotMatch(messages(), /虚构同学/);
  id('monitor-tab-qq').emit('click');
  assert.equal(id('monitor-search').value, '虚构同学');
  id('monitor-tab-wechat').emit('click');

  id('monitor-search').value = '历史关注';
  id('monitor-search').emit('input');
  assert.match(messages(), /历史关注群.*尚无接收记录/);
  await button('取消关注').emit('click');
  assert.deepEqual(JSON.parse(requests.at(-1).body), {
    platform: 'wechat', kind: 'group', target_id: 'legacy@chatroom', enabled: false, revision: 6,
  });
  await button('关注').emit('click');
  assert.deepEqual(JSON.parse(requests.at(-1).body), {
    platform: 'wechat', kind: 'group', target_id: 'legacy@chatroom', enabled: true, revision: 7,
  });
})().catch(error => { console.error(error); process.exitCode = 1; });
"""


class MonitoringWebTests(unittest.TestCase):
    def test_filter_toggle_and_reload_a_concurrently_changed_selection(self):
        node = shutil.which('node')
        self.assertIsNotNone(node, 'Node is required for the local DOM behavior check')
        script = Path(__file__).resolve().parents[1] / 'xunhub' / 'web' / 'listen.js'
        result = subprocess.run([node, '-e', _DOM, str(script)],
                                text=True, encoding='utf-8', capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

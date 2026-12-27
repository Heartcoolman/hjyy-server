"""Run the GM page's actual POST and retry handlers with a local, in-memory fetch."""
from pathlib import Path
import shutil
import subprocess
import unittest

from hjyy.config import ROOT


class GmWeb(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'requires Node.js for the browser JavaScript')
    def test_partial_http_error_renders_details_and_resumes_same_id(self):
        source = (Path(ROOT) / 'src/hjyy/gm/web/app.js').read_text()
        # Keep the page's lexical scope, replacing only the boot call with test access.
        script = source.replace('  boot();', '  globalThis.page = {postAction, state};')
        harness = r"""
const assert = require('node:assert/strict');
const elements = {};
function node() {
  return {
    children: [],
    appendChild(n) { this.children.push(n); },
    replaceChildren(...nodes) { this.children = nodes; },
    setAttribute() {},
    addEventListener(k, fn) { this[k] = fn; }
  };
}
globalThis.document = {
  createElement: node,
  getElementById: (id) => elements[id] ||= node(),
};
globalThis.setTimeout = () => {};
const storage = new Map();
globalThis.sessionStorage = {
  getItem: key => storage.get(key),
  setItem: (key, value) => storage.set(key, value),
  removeItem: key => storage.delete(key),
};
const payload = {action:'outfit_grant_suit', guid:1, suit_id:43};
const requests = [];
const failure = {ok:false, error:'发放中断', committed:true,
  steps:[{summary:'已发单件', ok:true}, {summary:'未发单件', ok:false, error:'发放中断'}],
  granted:[{views:[175]}], skipped:[], failed:[{views:[176]}]};
globalThis.fetch = async (path, opts) => {
  assert.equal(path, '/api/action');
  requests.push(JSON.parse(opts.body));
  if (requests.length === 2) throw Error('lost response');
  const ok = requests.length > 2;
  return {ok, status:ok ? 200 : 400, json:async () => ok ? {ok} : failure};
};
(async () => {
  await assert.rejects(page.postAction(payload), err => err.result === failure);
  assert.equal(page.state.lastCmdResult, failure);
  assert.equal(elements.drawerTitle.textContent, '部分操作已提交');
  const text = JSON.stringify(elements.drawerBody);
  for (const label of ['已发单件', '未发单件', '发放中断', 'granted', 'failed', 'skipped'])
    assert.ok(text.includes(label), label);
  const retry = elements.drawerExtraActions.children[0];
  assert.equal(retry.textContent, '仅重试未完成项');
  await retry.click();
  assert.equal(storage.size, 1);
  await page.postAction(payload);
  assert.equal(requests.length, 3);
  assert.ok(requests[0].batch_id);
  assert.ok(requests.every(r => r.batch_id === requests[0].batch_id));
  assert.equal(storage.size, 0);
  assert.equal(elements.drawerTitle.textContent, '批次已完成');
})().catch(err => { console.error(err); process.exitCode = 1; });
"""
        result = subprocess.run(['node', '-'], input=script + harness, capture_output=True,
                                text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { buildSync } from 'esbuild';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

const require = createRequire(import.meta.url);
const { isMethodAllowed } = require('../allowlist.cjs');
const { BackendManager } = require('../backend-manager.cjs');
const { RpcError } = require('../rpc-client.cjs');
const compiled = buildSync({
  stdin: {
    contents: `
      export { ChangeDiff } from './src/components/ChangeDiff';
      export { parseDiff } from './src/utils/unifiedDiff';
      export * from './src/utils/changeReview';
      export { useChanges } from './src/hooks/useChanges';
    `,
    resolveDir: fileURLToPath(new URL('../..', import.meta.url)),
  },
  bundle: true, platform: 'node', format: 'cjs', write: false, packages: 'external',
}).outputFiles[0].text;
const module = { exports: {} };
new Function('module', 'exports', 'require', compiled)(module, module.exports, require);
const { parseDiff, ChangeDiff, allowedActions, changeStates, verificationCommand } = module.exports;
const render = (patch) => renderToStaticMarkup(React.createElement(ChangeDiff, { patch, paths: ['code.py'] }));
const base = {
  id: 'a'.repeat(32), digest: 'b'.repeat(64), stale: false, diff: 'patch',
  checks: { baseline: { status: 'failed' }, candidate: { status: 'passed' } },
};

test('repeat checks require all paired observations before review or export', () => {
  const trial = {
    baseline: { status: 'failed', exit_code: 1, inputs_unchanged: true, marker_found: true },
    candidate: { status: 'passed', exit_code: 0, inputs_unchanged: true, marker_found: true },
    reproduced: true, passed: true,
  };
  const done = { ...base, state: 'verified', checks: null, verification_runs: 3, failure_exit_code: 1,
    reproduced: 3, passed: 3, trials: [trial, trial, trial] };
  assert.equal(changeStates.inconclusive, '证据不足');
  assert.deepEqual(allowedActions(done), ['reject', 'approve']);
  assert.deepEqual(allowedActions({ ...done, state: 'approved' }), ['export']);
  assert.deepEqual(allowedActions({ ...done, state: 'inconclusive' }), []);
  for (const partial of [
    { trials: [trial, trial] }, { trials: undefined }, { reproduced: 1 }, { passed: 2 }, { stale: true },
    { trials: [trial, trial, { ...trial, candidate: { ...trial.candidate, marker_found: false } }] },
  ]) {
    assert.deepEqual(allowedActions({ ...done, ...partial }), ['reject']);
    assert.deepEqual(allowedActions({ ...done, ...partial, state: 'approved' }), []);
  }
});

test('desktop can review and export, but cannot run verification, generate, or apply changes', () => {
  for (const method of ['list', 'get', 'decide', 'export']) assert.ok(isMethodAllowed('desktop.changes.' + method));
  for (const method of ['verify', 'propose', 'apply', 'run', 'delete']) {
    assert.equal(isMethodAllowed('desktop.changes.' + method), false);
  }
});

test('review IPC exposes only the public error reason and preserves project isolation', async () => {
  const manager = new BackendManager();
  manager.activeProject = { id: 'a' };
  manager.status = { state: 'ready' };
  const fail = new RpcError('internal message', -32602, { public_message: '需要刷新', debug: 'private' });
  manager.rpcClient = { rpc: async () => { throw fail; } };
  await assert.rejects(manager.rpc('b', 'desktop.changes.get'), /not the currently active backend/);
  assert.deepEqual(await manager.rpc('a', 'desktop.changes.get'), { changeError: '需要刷新' });
  await assert.rejects(manager.rpc('a', 'desktop.model.options'), fail);
  manager.rpcClient = { rpc: async () => { throw Error('private'); } };
  const result = await manager.rpc('a', 'desktop.changes.export');
  assert.doesNotMatch(JSON.stringify(result), /private/);
  assert.match(result.changeError, /刷新/);
});

test('only verified, current proposals can be approved, only approved ones exported', () => {
  const expected = { pending: ['reject'], verified: ['reject', 'approve'], approved: ['export'] };
  for (const state of Object.keys(changeStates)) {
    assert.deepEqual(allowedActions({ ...base, state }), expected[state] ?? []);
    assert.deepEqual(allowedActions({ ...base, state, stale: true }), (expected[state] ?? []).filter(a => a === 'reject'));
  }
  for (const invalid of [{ checks: null }, { diff: '' }, { stale: undefined }, { checks: {
    baseline: { status: 'passed' }, candidate: { status: 'passed' },
  } }]) {
    assert.deepEqual(allowedActions({ ...base, state: 'verified', ...invalid }), ['reject']);
    assert.deepEqual(allowedActions({ ...base, state: 'approved', ...invalid }), []);
  }
});

test('verification hint includes only valid object and digest identifiers, never arbitrary command or instruction', () => {
  const pending = { ...base, state: 'pending', command: ['not-a-shell-command'], instruction: 'untrusted' };
  assert.equal(verificationCommand(pending), `rincode maintain verify ${base.id} --digest ${base.digest} --trust-local`);
  const image = 'docker.io/library/python@sha256:' + 'b'.repeat(64);
  assert.equal(verificationCommand({ ...pending, vm_image: image }),
    `rincode maintain verify ${base.id} --digest ${base.digest} --vm-image ${image}`);
  for (const vm_image of [image + ' --trust-local', image + '\n', 'python:latest', null, [image]]) {
    assert.equal(verificationCommand({ ...pending, vm_image }), null);
  }
  for (const invalid of [{ id: 'abc;anything' }, { digest: base.digest + '\n' }, { id: base.id + 'a' },
    { digest: '' }, { digest: 'g'.repeat(64) }]) {
    assert.equal(verificationCommand({ ...pending, ...invalid }), null);
    assert.deepEqual(allowedActions({ ...pending, ...invalid }), []);
  }
  assert.equal(verificationCommand({ ...pending, stale: true }), null);
  assert.equal(verificationCommand({ ...pending, state: 'verified' }), null);
});

test('unified diff handles mixed hunks, edits looking like file headers, no newline marker, and multiple files', () => {
  const patch = ['--- a/x', '+++ b/x', '@@ -3,2 +3,3 @@ code', ' same', '--- a/header',
    '+++ b/header', '+another', '@@ -10 +11 @@', '-before', '\\ No newline at end of file', '+after',
    '--- a/y', '+++ b/y', '@@ -0,0 +1 @@', '+first', '@@ -8 +8,0 @@', '-last', ''].join('\n');
  const { rows, added, removed } = parseDiff(patch);
  assert.equal(added, 4);
  assert.equal(removed, 3);
  assert.equal(rows.length, 17);
  assert.deepEqual(rows.filter(row => row.before || row.after).map(row => [row.kind, row.before, row.after]), [
    ['context', 3, 3], ['remove', 4, undefined], ['add', undefined, 4], ['add', undefined, 5],
    ['remove', 10, undefined], ['add', undefined, 11], ['add', undefined, 1], ['remove', 8, undefined],
  ]);
  const html = render(patch);
  assert.match(html, /--- a\/header/);
  assert.match(html, /No newline at end of file/);
  assert.match(html, /\+\+\+ b\/y/);
});

test('diff content is plain text, never HTML, and hidden directional controls are visible', () => {
  const html = render('@@ -1 +1 @@\n-<img src=x>\n+<script>\u202e</script>\n');
  assert.match(html, /&lt;script&gt;\\u202e/);
  assert.doesNotMatch(html, /<script>|<img|\u202e/);
});

test('very tall patches keep the entire text without mounting thousands of line nodes', () => {
  const html = render('@@ -0,0 +1,3002 @@\n+first\n' + '+x\n'.repeat(3000) + '+last\n');
  assert.match(html, /<pre>@@ -0,0 \+1,3002 @@\n\+first/);
  assert.match(html, /\+last\n<\/pre>/);
  assert.doesNotMatch(html, /review-line/);
});

// Control the resolution order of RPC promises without a browser or timers.
function reviewHook(rpc) {
  let cursor;
  const slots = [];
  const hooks = {
    useEffect() {}, useCallback(fn) { return fn; },
    useRef(value) { return slots[cursor++] ??= { current: value }; },
    useState(initial) {
      const index = cursor++;
      if (!(index in slots)) slots[index] = initial;
      return [slots[index], value => { slots[index] = value; }];
    },
  };
  const local = { exports: {} };
  new Function('module', 'exports', 'require', compiled)(local, local.exports,
    name => name === 'react' ? hooks : require(name));
  return () => {
    cursor = 0;
    return local.exports.useChanges('demo-project', rpc);
  };
}

test('out-of-order details do not replace the new selection, and double submission writes only once', async () => {
  const slow = Promise.withResolvers();
  const decision = Promise.withResolvers();
  const older = { ...base, id: 'c'.repeat(32), state: 'verified' };
  const latest = { ...base, state: 'verified' };
  const writes = [];
  const read = reviewHook(async (project, method, params) => {
    assert.equal(project, 'demo-project');
    if (method === 'desktop.changes.get') return params.id === older.id ? slow.promise : latest;
    if (method === 'desktop.changes.list') return { items: [], total: 0 };
    assert.equal(method, 'desktop.changes.decide');
    writes.push(params);
    return decision.promise;
  });
  const pendingRead = read().select(older.id);
  await read().select(latest.id);
  slow.resolve(older);
  await pendingRead;
  assert.equal(read().detail.id, latest.id);
  const screen = read();
  const first = screen.act('approve', ' LGTM ');
  await screen.act('reject', 'second decision');
  await read().select(older.id);
  assert.equal(read().selected, latest.id);
  decision.resolve({ ...latest, state: 'approved' });
  await first;
  assert.deepEqual(writes, [{ id: latest.id, digest: latest.digest, decision: 'approve', note: 'LGTM' }]);
  assert.equal(read().detail.state, 'approved');
});

test('an export receipt with a different hash is rejected and requires a fresh read', async () => {
  let exports = 0;
  const read = reviewHook(async (_project, method) => {
    if (method === 'desktop.changes.get') return { ...base, state: 'approved', patch_sha256: 'c'.repeat(64) };
    exports++;
    return { path: 'bad.patch', sha256: 'd'.repeat(64) };
  });
  await read().select(base.id);
  await read().act('export');
  assert.equal(read().receipt, null);
  assert.match(read().error, /刷新/);
  await read().act('export');
  assert.equal(exports, 1);
});


test('artifact path, patch digest and portable receipt must agree', () => {
  const { matchesExport, reviewReason } = module.exports;
  const detail = { ...base, patch_sha256: 'a'.repeat(64) };
  const result = {
    path: '/tmp/change.patch', sha256: detail.patch_sha256,
    receipt_path: '/tmp/change.review.json', receipt_sha256: 'b'.repeat(64),
  };
  assert.equal(matchesExport(detail, result), true);
  for (const invalid of [
    { path: '/tmp/other.patch' }, { sha256: 'c'.repeat(64) },
    { receipt_path: '' }, { receipt_sha256: 'b'.repeat(63) }, { receipt_sha256: 'x'.repeat(64) },
  ]) assert.equal(matchesExport(detail, { ...result, ...invalid }), false);
  for (const phase of ['baseline', 'candidate']) {
    assert.match(reviewReason(phase + '_mutated_inputs'), /输入文件/);
    for (const field of ['inputs_unchanged', 'marker_found']) {
      const checks = { ...base.checks, [phase]: { ...base.checks[phase], [field]: false } };
      assert.deepEqual(allowedActions({ ...base, state: 'approved', checks }), []);
    }
  }
});

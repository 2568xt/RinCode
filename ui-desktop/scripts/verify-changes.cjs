'use strict';

// Offline desktop integration in temporary directories without user config or model credentials.
const assert = require('node:assert/strict');
const { createHash } = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const { _electron: electron } = require('playwright');
const { prepareDemo } = require('./demo-changes.cjs');

async function run() {
  const { launch, projects, maintain, demo, env, temp } = prepareDemo();
  assert.equal(demo.offline, true);
  assert.equal(demo.state, 'verified');
  const source = path.join(demo.project, 'inbox.py');
  const before = fs.readFileSync(source, 'utf8');
  const empty = path.join(temp, 'empty');
  fs.mkdirSync(empty);
  const emptyProject = projects.addProject(empty);
  const app = await electron.launch(launch);
  const errors = [];
  try {
    const page = await app.firstWindow();
    page.setDefaultTimeout(15000);
    page.on('pageerror', error => errors.push(error.message));
    const button = name => page.getByRole('button', { name, exact: true });
    const shot = name => page.screenshot({ path: path.join(temp, name + '.png'), scale: 'css' });
    const filter = page.getByLabel('按变更状态筛选');
    const detail = page.getByRole('region', { name: '变更详情' });
    const show = id => maintain('show', id, '--project', demo.project);

    await button('通过审阅').waitFor();
    assert.equal(await detail.locator('.review-instruction').textContent(), demo.instruction);
    assert.equal(await detail.locator('.review-line.is-add code').textContent(), '+        key = (workspace, delivery_id)');
    assert.equal(await button('导出补丁').count(), 0);
    await shot('verified');
    await button('补丁文本').click();
    assert.equal(await detail.locator('pre').textContent(), demo.diff);
    await button('验收详情').click();
    await detail.getByText(demo.digest, { exact: true }).waitFor();
    await button('文件变更').click();
    await button('通过审阅').click();
    await page.keyboard.press('Escape');
    await page.locator('.review-decision').waitFor({ state: 'hidden' });
    assert.equal(show(demo.id).state, 'verified');

    // A proposal arriving from the CLI must be visible after refresh and obey its own state.
    const overlay = path.join(temp, 'overlay');
    fs.mkdirSync(overlay);
    fs.writeFileSync(path.join(overlay, 'inbox.py'), before.replace('key = delivery_id', 'key = (delivery_id,)'));
    const imported = maintain('propose', '--manifest', demo.manifest, '--candidate', overlay,
      '--task', '保留单字段去重键', '--request-id', 'desktop-import');
    await filter.selectOption('pending');
    const hint = detail.locator('.review-verify code');
    assert.equal(await hint.textContent(), `rincode maintain verify ${imported.id} --digest ${imported.digest} --trust-local`);
    assert.equal(await button('通过审阅').count(), 0);
    await button('驳回').click();
    await page.getByLabel('审阅备注（可选）').fill('仍存在跨团队冲突。');
    await button('确认驳回').click();
    await detail.getByText('已驳回', { exact: true }).waitFor();
    const rejected = show(imported.id);
    assert.equal(rejected.state, 'rejected');
    assert.equal(rejected.events.at(-1).note, '仍存在跨团队冲突。');

    await filter.selectOption('');
    await page.getByRole('navigation', { name: '变更列表' }).getByText(demo.instruction).click();
    await button('通过审阅').waitFor();
    await shot('inbox');
    await button('通过审阅').click();
    await page.getByLabel('审阅备注（可选）').fill('同团队重试和跨团队投递都符合预期。');
    await button('确认通过').click();
    await button('导出补丁').click();
    const filename = await page.getByLabel('补丁路径').textContent();
    const metadata = await page.getByLabel('回执路径').textContent();
    const pin = await page.getByLabel('回执 SHA-256').textContent();
    assert.equal(metadata, filename.replace(/\.patch$/, '.review.json'));
    assert.equal(createHash('sha256').update(fs.readFileSync(metadata)).digest('hex'), pin);
    const recheck = maintain('recheck', '--manifest', demo.manifest, '--patch', filename,
      '--receipt-sha256', pin, '--trust-local');
    assert.equal(recheck.id, demo.id);
    assert.equal(recheck.state, 'verified');
    assert.equal(recheck.checks.candidate.inputs_unchanged, true);
    assert.ok(filename.startsWith(env.RINCODE_HOME + path.sep));
    assert.equal(createHash('sha256').update(fs.readFileSync(filename)).digest('hex'), demo.patch_sha256);
    assert.equal(fs.readFileSync(source, 'utf8'), before);
    const approved = show(demo.id);
    assert.equal(approved.state, 'approved');
    assert.equal(approved.events.at(-1).reason, 'patch_exported');
    await page.getByRole('button', { name: /操作历史/ }).click();
    await detail.getByText('同团队重试和跨团队投递都符合预期。').waitFor();
    await shot('exported');
    await page.keyboard.press('Escape');
    await page.locator('.change-review').waitFor({ state: 'hidden' });

    // Change the disposable baseline after opening the approved patch. A stale UI cannot export again.
    await button('变更审阅').click();
    await button('导出补丁').waitFor();
    fs.appendFileSync(source, '\n# New local edit\n');
    await button('导出补丁').click();
    await detail.getByRole('alert').waitFor();
    assert.match(await detail.getByRole('alert').innerText(), /基线|验收|项目/);
    await button('刷新重试').click();
    await detail.locator('.review-warning').waitFor();
    assert.equal(await button('导出补丁').count(), 0);
    await shot('stale');

    await button('关闭变更审阅').click();
    await page.locator(`.workspace-project[data-project-id="${emptyProject.id}"]`).click();
    await button('变更审阅').click();
    await detail.getByText('当前项目还没有变更').waitFor();
    assert.equal(await page.getByText(demo.instruction).count(), 0);
    assert.deepEqual(errors, []);
    console.log('Offline CLI, Electron, RPC, diff, review, rejection, export, stale guard and project isolation passed.');
  } catch (error) {
    const page = await app.firstWindow();
    await page.screenshot({ path: path.join(temp, 'failure.png') });
    throw error;
  } finally {
    await app.close();
  }
}

async function replayCase(feishu) {
  const { launch, demo, comparison, maintain, temp } = prepareDemo({ catalog: !feishu, feishu });
  assert.equal(demo.source, 'import');
  assert.equal(demo.provider_calls, 0);
  assert.equal(demo.checks.baseline.exit_code, 1);
  assert.equal(demo.checks.candidate.exit_code, 0);
  const app = await electron.launch(launch);
  try {
    const page = await app.firstWindow();
    if (feishu) await page.setViewportSize({ width: 1280, height: 1060 });
    page.setDefaultTimeout(15000);
    const detail = page.getByRole('region', { name: '变更详情' });
    await detail.getByRole('button', { name: '通过审阅' }).waitFor();
    await detail.getByText(demo.changed_paths[0], { exact: true }).waitFor();
    assert.match(await detail.locator('.review-diff').innerText(), feishu ? /message\.close\(\)/ : /NamedTemporaryFile/);
    await page.screenshot({ path: path.join(temp, feishu ? 'feishu.png' : 'catalog.png'), scale: 'css' });
    await detail.getByRole('button', { name: '验收详情' }).click();
    await detail.getByText(feishu ? 'REPRODUCED feishu 2/6' : 'REPRODUCED catalog 3/4', { exact: true }).waitFor();
    await detail.getByText(feishu ? 'VERIFIED feishu 6/6' : 'VERIFIED catalog 4/4', { exact: true }).waitFor();
    await page.screenshot({ path: path.join(temp, 'evidence.png'), scale: 'css' });
    assert.equal(maintain('show', demo.id, '--project', demo.project).state, 'verified');
    if (feishu) {
      assert.equal(comparison.source, 'import');
      assert.equal(comparison.provider_calls, 0);
      assert.equal(comparison.base_sha256, demo.base_sha256);
      assert.equal(comparison.policy_sha256, demo.policy_sha256);
      assert.equal(comparison.checks.baseline.marker_found, true);
      assert.equal(comparison.checks.candidate.exit_code, 1);
      await page.getByLabel('按变更状态筛选').selectOption('failed');
      await detail.getByText('候选验收未通过', { exact: true }).waitFor();
      assert.equal(await detail.getByRole('button', { name: '通过审阅' }).count(), 0);
      assert.equal(await detail.getByRole('button', { name: '导出补丁' }).count(), 0);
      assert.match(await detail.locator('.review-diff').innerText(), /except RuntimeError/);
      const report = maintain('report', '--project', demo.project);
      assert.deepEqual(report.by_source.import.current_states, { failed: 1, verified: 1 });
      await page.screenshot({ path: path.join(temp, 'failed.png'), scale: 'css' });
    }
    console.log(feishu ? 'Recorded Feishu diff rejected and corrected source independently verified.'
      : 'Historical catalog issue and local working-tree fix successfully replayed.');
  } finally {
    await app.close();
  }
}

const feishu = process.argv.includes('--feishu');
const verify = process.argv.includes('--catalog') || feishu ? () => replayCase(feishu) : run;
verify().catch(error => { console.error(error); process.exitCode = 1; });

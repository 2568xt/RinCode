'use strict';

// Both the interactive demo and the integration test start a real backend with
// a separate app profile. Do not inherit credentials, provider settings or projects.
const { execFileSync, spawn, spawnSync } = require('node:child_process');
const { createHash } = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { ProjectStore } = require('../electron/project-store.cjs');

function prepareDemo({ catalog = false, feishu = false } = {}) {
  if (catalog && feishu) throw new Error('请选择一个历史案例。');
  const desktop = path.resolve(__dirname, '..');
  const root = path.dirname(desktop);
  const temp = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'rincode-review-')));
  const userData = path.join(temp, 'user-data');
  const env = {
    PATH: process.env.PATH, HOME: temp, TMPDIR: temp, LANG: 'en_US.UTF-8',
    RINCODE_HOME: path.join(temp, 'state'),
    RINCODE_PYTHON: process.env.RINCODE_PYTHON || path.join(root, '.venv/bin/python'),
    LITELLM_LOCAL_MODEL_COST_MAP: 'True', HF_HUB_OFFLINE: '1', DO_NOT_TRACK: '1',
  };
  function invoke(expected, ...args) {
    const result = spawnSync(env.RINCODE_PYTHON, ['-m', 'rincode', 'maintain', ...args], {
      cwd: root, env, timeout: 90000, maxBuffer: 2 * 1024 * 1024, encoding: 'utf8', stdio: ['ignore', 'pipe', 'inherit'],
    });
    if (result.error) throw result.error;
    if (result.status !== expected) throw new Error(`maintain ${args[0]} 退出码异常 ${result.status}`);
    return JSON.parse(result.stdout);
  }
  const maintain = (...args) => invoke(0, ...args);
  console.log('独立演示目录', temp);
  let comparison;
  function replayCase(name) {
    const directory = path.join(temp, 'cases');
    execFileSync(env.RINCODE_PYTHON, ['scripts/prepare_review_cases.py', '--case', name,
      '--directory', directory], { cwd: root, env, timeout: 30000 });
    const folder = path.join(directory, name);
    const manifest = path.join(folder, 'task.json');
    const project = path.join(folder, 'project');
    if (feishu) {
      // Replay a recorded, unsuccessful model diff as an import. No live model
      // call or pre-populated review status is involved.
      const sample = JSON.parse(fs.readFileSync(path.join(root, 'tests/fixtures/review/feishu_incomplete.json'), 'utf8'));
      if (createHash('sha256').update(sample.diff).digest('hex') !== sample.patch_sha256) {
        throw new Error('对照补丁已变化');
      }
      const patch = path.join(folder, 'incomplete.patch');
      fs.writeFileSync(patch, sample.diff, { flag: 'wx' });
      const wrong = maintain('propose', '--manifest', manifest, '--patch', patch, '--request-id', 'feishu-incomplete',
        '--task', '回放 Qwen3 4B 的历史补丁。仅匹配报错文本并返回，检查协程是否正确释放。');
      if (wrong.base_sha256 !== sample.base_sha256 || wrong.candidate_sha256 !== sample.candidate_sha256 ||
          wrong.patch_sha256 !== sample.patch_sha256) throw new Error('历史输入或候选摘要不一致');
      comparison = invoke(1, 'verify', wrong.id, '--digest', wrong.digest, '--project', project, '--trust-local');
      if (comparison.state !== 'failed' || comparison.reason !== 'candidate_did_not_pass') {
        throw new Error('未按预期复现未释放的协程');
      }
    }
    const task = feishu
      ? '修复飞书关停时的协程泄漏。投递失败时释放未被接管的协程，主循环仍开放时保留原始异常。'
      : '修复模型目录缓存的并发写入冲突。验证两个线程能分别完成替换，异常时保留旧缓存并清理临时文件，读取无效缓存时返回未命中。';
    const pending = maintain('propose', '--manifest', manifest, '--candidate', path.join(folder, 'reference'),
      '--request-id', name + '-reference', '--task', task);
    const verified = maintain('verify', pending.id, '--digest', pending.digest, '--project', project, '--trust-local');
    return { ...verified, project, manifest, offline: true };
  }
  const demo = catalog || feishu ? replayCase(feishu ? 'feishu' : 'catalog')
    : maintain('demo', '--directory', path.join(temp, 'example'));
  if (!demo.offline || demo.state !== 'verified') throw new Error('离线例子未完成验收');
  const projects = new ProjectStore(userData);
  projects.addProject(demo.project);
  projects.saveProjects(projects.loadProjects().map(project => ({
    ...project, name: feishu ? 'RinCode · 飞书投递' : catalog ? 'RinCode · 模型目录缓存' : 'Webhook · 事件接收服务',
  })));
  const launch = {
    executablePath: require('electron'),
    args: [desktop, '--user-data-dir=' + userData, '--review-inbox'], env,
  };
  return { launch, projects, maintain, demo, comparison, env, temp };
}

if (require.main === module) {
  const catalog = process.argv.includes('--catalog');
  const feishu = process.argv.includes('--feishu');
  if ((catalog || feishu) && !process.argv.includes('--trust-local')) {
    throw new Error('回放将执行本地源码和测试。核对仓库可信后，请显式添加 --trust-local。');
  }
  const { launch, demo } = prepareDemo({ catalog, feishu });
  console.log('补丁已通过验收，等待人工审阅。');
  console.log('演示项目', demo.project);
  console.log('验收清单', demo.manifest);
  console.log(feishu ? '两份本地导入分别来自历史模型补丁和工作区修复，已重新独立验收。'
    : catalog ? '本次导入工作区修复，与历史版本对比。' : '本次使用离线脚本。');
  console.log('演示数据只保存在系统临时目录中。');
  const child = spawn(launch.executablePath, launch.args, { env: launch.env, stdio: 'inherit' });
  child.on('error', (error) => { console.error(error.message); process.exitCode = 1; });
  child.on('exit', (code, signal) => { process.exitCode = signal === 'SIGINT' ? 130 : (code ?? 1); });
}

module.exports = { prepareDemo };

import React, { useLayoutEffect, useRef, useState } from 'react';
import { AlertCircleIcon, CheckIcon, ChevronRightIcon, FolderIcon, RefreshCwIcon, XIcon } from '../icons';
import type { DesktopBridge, Project } from '../types';
import { pageSize, useChanges } from '../hooks/useChanges';
import { allowedActions, changeStates, reviewReason, verificationCommand, visibleText } from '../utils/changeReview';
import type { ChangeCheck, ChangeDetail, ChangeState, ReviewAction } from '../utils/changeReview';
import { ChangeDiff } from './ChangeDiff';
import './ChangeReview.css';

interface ReviewProps {
  project: Project;
  rpc: DesktopBridge['rpc'];
}

const sources = { model: '模型生成', import: '本地导入', demo: '离线演示' };
const checks = { passed: '通过', failed: '未通过', error: '运行错误', timeout: '超时', not_run: '未执行' };
const actions = { approve: '通过审阅', reject: '驳回', export: '导出补丁' };
const views = { diff: '文件变更', evidence: '验收详情', history: '操作历史' };

function timestamp(iso: string, showSeconds = false) {
  return new Date(iso).toLocaleString('zh-CN', {
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false,
    second: showSeconds ? '2-digit' : undefined,
  });
}

function ReviewIcon() {
  return <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M7 3H4v18h3m10-18h3v18h-3M9 8h6m-3-3v6m-3 5h6" />
  </svg>;
}

function StateLabel({ state }: { state: ChangeState }) {
  return <span className={`review-state is-${state}`}>{changeStates[state]}</span>;
}

function CheckResult({ label, result }: { label: string; result: ChangeCheck }) {
  return <span className="review-check">
    {label} <strong>{checks[result.status]}</strong>
    {result.status !== 'not_run' && <span>
      {result.exit_code !== null && `退出码 ${result.exit_code} · `}{Math.round(result.duration_ms)} ms
      {!label && result.marker_found != null && (result.marker_found ? ' · 命中标记' : ' · 缺少标记')}
      {!label && result.inputs_unchanged != null && (result.inputs_unchanged ? ' · 输入未变' : ' · 输入有变')}
    </span>}
  </span>;
}

function Observation({ result, ok, old }: { result: ChangeCheck; ok: boolean; old?: boolean }) {
  let label = ok ? (old ? '已复现' : '已通过') : (old ? '未复现' : '未通过');
  if (result.status === 'not_run' || result.status === 'error' || result.status === 'timeout') label = checks[result.status];
  else if (result.inputs_unchanged !== true) label = '输入已变';
  else if (old && result.status === 'failed' && !ok) label = '失败原因不符';
  else if (!old && result.status === 'passed' && !ok) label = '缺少通过标记';
  return <td>
    <strong className={ok ? 'is-confirmed' : 'is-unconfirmed'}>{label}</strong>
    {result.status !== 'not_run' && <small>
      {result.exit_code !== null && `退出码 ${result.exit_code} · `}{Math.round(result.duration_ms)} ms
    </small>}
  </td>;
}

function Evidence({ item }: { item: ChangeDetail }) {
  return <>
    {item.trials && <table className="review-trials" aria-label="逐轮验收记录">
      <thead><tr><th scope="col">轮次</th><th scope="col">旧版故障</th><th scope="col">新版测试</th></tr></thead>
      <tbody>{item.trials.map((trial, index) => <tr key={index}>
        <th scope="row">第 {index + 1} 轮</th>
        <Observation result={trial.baseline} ok={trial.reproduced} old />
        <Observation result={trial.candidate} ok={trial.passed} />
      </tr>)}</tbody>
    </table>}
    <dl className="review-evidence">
    <dt>变更编号</dt><dd>{item.id}</dd>
    <dt>创建时间</dt><dd>{new Date(item.created_at).toLocaleString('zh-CN')}</dd>
    {item.model && <><dt>模型</dt><dd>{visibleText(item.model)}</dd></>}
    {item.edit_mode && <><dt>编辑方式</dt><dd>{item.edit_mode === 'lines' ? '已读行号' : '唯一文本'}</dd></>}
    {item.provider_calls != null && <><dt>{item.source === 'demo' ? '脚本调用' : '模型调用'}</dt><dd>{item.provider_calls} 次</dd></>}
    <dt>工具调用</dt><dd>{item.tool_calls == null ? '未记录' : `${item.tool_calls} 次`}</dd>
    <dt>执行环境</dt><dd>{item.vm_image ? 'BoxLite · 独立虚拟机 · 来宾断网' : '本机 · 临时副本'}</dd>
    {item.vm_image && <><dt>镜像</dt><dd>{visibleText(item.vm_image)}</dd></>}
    <dt>验收命令</dt><dd>{visibleText(JSON.stringify(item.command))}</dd>
    {item.timeout_seconds != null && <><dt>单次时限</dt><dd>{item.timeout_seconds} 秒</dd></>}
    {item.failure_exit_code != null && <><dt>预期失败码</dt><dd>{item.failure_exit_code}</dd></>}
    {item.failure_marker && <><dt>失败标记</dt><dd>{visibleText(item.failure_marker)}</dd></>}
    {item.success_marker && <><dt>通过标记</dt><dd>{visibleText(item.success_marker)}</dd></>}
    {item.verification_runs && <><dt>计划轮数</dt><dd>{item.verification_runs} 轮，每轮在两个全新副本中检验</dd></>}
    {item.checks && <>
      <dt>基线结果</dt><dd><CheckResult label="" result={item.checks.baseline} /></dd>
      <dt>候选结果</dt><dd><CheckResult label="" result={item.checks.candidate} /></dd>
    </>}
    <dt>变更摘要</dt><dd>{item.digest || '—'}</dd>
    <dt>基线 SHA-256</dt><dd>{item.base_sha256 || '—'}</dd>
    <dt>候选 SHA-256</dt><dd>{item.candidate_sha256 || '—'}</dd>
    <dt>补丁 SHA-256</dt><dd>{item.patch_sha256 || '—'}</dd>
    {item.policy_sha256 && <><dt>策略 SHA-256</dt><dd>{item.policy_sha256}</dd></>}
    {item.audit_sha256 && <><dt>审计 SHA-256</dt><dd>{item.audit_sha256}</dd></>}
    </dl>
  </>;
}

function Detail({ item }: { item: ChangeDetail }) {
  const [view, setView] = useState<keyof typeof views>('diff');
  const command = verificationCommand(item);
  const text = visibleText(item.instruction);
  const firstLine = text.match(/^.{1,100}?[。！？\n](?=\S|\s+\S)/)?.[0] ?? text;
  return <>
    <div className="review-heading">
      <div className="review-meta">
        <StateLabel state={item.state} />
        <code title={item.id}>#{item.id.slice(0, 8)}</code>
        <span>{sources[item.source]}</span>
        <time dateTime={item.updated_at} title={item.updated_at}>{timestamp(item.updated_at)} 更新</time>
      </div>
      <div className="review-instruction">
        <h3>{firstLine}</h3>
        {firstLine.length < text.length && <p>{text.slice(firstLine.length)}</p>}
      </div>
      {item.trials && <div className="review-checks">
        <span>旧版复现 {item.reproduced}/{item.verification_runs} 次</span>
        <ChevronRightIcon size={14} />
        <span>新版通过 {item.passed}/{item.verification_runs} 次</span>
        {item.trials.length !== item.verification_runs && <span>第 {item.trials.length} 轮提前停止</span>}
      </div>}
      {item.checks && <div className="review-checks">
        <CheckResult label="基线" result={item.checks.baseline} />
        <ChevronRightIcon size={14} />
        <CheckResult label="候选" result={item.checks.candidate} />
      </div>}
    </div>
    {item.stale && <p className="review-warning" role="alert">
      <AlertCircleIcon />基线或验收策略已变化或不可用，无法继续验收、通过或导出。请检查输入后重新生成变更。
    </p>}
    {(item.state === 'failed' || item.state === 'interrupted' || item.state === 'inconclusive') &&
      <p className="review-warning" role="alert"><AlertCircleIcon />{reviewReason(item.reason) || changeStates[item.state]}</p>}
    {command && <div className="review-verify">
      <p>{item.vm_image
        ? '请在“验收详情”核对命令和镜像摘要。首次启动可能下载镜像。确认后在项目目录运行以下命令并刷新。'
        : '验收会在本机运行代码。请在“验收详情”核对命令，确认信任命令和补丁后，在项目目录运行以下命令并刷新。'}</p>
      <code>{command}</code>
    </div>}
    <div className="review-tabs" role="group" aria-label="变更详情视图">
      {(Object.keys(views) as (keyof typeof views)[]).map(value =>
        <button key={value} type="button" aria-pressed={view === value} onClick={() => setView(value)}>
          {views[value]}{value === 'history' && <span>{item.events.length}</span>}
        </button>)}
    </div>
    {view === 'diff' && <ChangeDiff patch={item.diff} paths={item.changed_paths} />}
    {view === 'evidence' && <Evidence item={item} />}
    {view === 'history' && <ol className="review-events">
      {item.events.map((event, index) => <li key={index}>
        <time dateTime={event.at} title={event.at}>{timestamp(event.at, true)}</time>
        <div>
          <strong>{changeStates[event.state]}</strong>
          {event.reason && <span title={event.reason}>{reviewReason(event.reason)}</span>}
          {event.note && <p>{visibleText(event.note)}</p>}
        </div>
      </li>)}
    </ol>}
  </>;
}

/** Native dialogs keep focus inside the active review, including nested confirmation. */
function useModal() {
  const ref = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    const panel = ref.current!;
    panel.showModal();
    return () => panel.close();
  }, []);
  return ref;
}

function DecisionDialog({ action, item, working, onCancel, onSubmit }: {
  action: 'approve' | 'reject';
  item: ChangeDetail;
  working: boolean;
  onCancel: () => void;
  onSubmit: (note: string) => void;
}) {
  const ref = useModal();
  const [note, setNote] = useState('');
  return <dialog className="review-decision" ref={ref} aria-labelledby="decision-title"
    onCancel={event => { event.preventDefault(); if (!working) onCancel(); }}>
    <h3 id="decision-title">{action === 'approve' ? '确认通过审阅？' : '确认驳回变更？'}</h3>
    <p>#{item.id.slice(0, 8)} · {visibleText(item.instruction)}</p>
    <p>{action === 'approve' ? '通过后可导出已验收的补丁，不会改动项目文件。'
      : '驳回后此变更不能再通过或导出。'}</p>
    <label>审阅备注（可选）
      <textarea rows={3} maxLength={500} value={note} disabled={working}
        onChange={event => setNote(event.target.value)} placeholder="记录判断依据，最多 500 字" />
    </label>
    <div className="review-actions">
      <button type="button" disabled={working} onClick={onCancel}>取消</button>
      <button type="button" disabled={working} className="review-primary" onClick={() => onSubmit(note)}>
        {working ? '提交中…' : action === 'approve' ? '确认通过' : '确认驳回'}
      </button>
    </div>
  </dialog>;
}

function EmptyChanges() {
  return <div className="review-empty">
    <ReviewIcon />
    <h3>当前项目还没有变更</h3>
    <p>可在终端创建一个独立的离线示例，体验审阅与导出。</p>
    <code>rincode maintain demo --directory ./rincode-example</code>
    <p>请使用不存在的新目录，完成后添加 <b>rincode-example/project</b> 项目。</p>
  </div>;
}

function ReviewDialog({ project, rpc, onClose }: ReviewProps & { onClose: () => void }) {
  const ref = useModal();
  const { filter, offset, page, selected, detail, receipt, error, working, select, load, act, refresh } =
    useChanges(project.id, rpc);
  const [decision, setDecision] = useState<'approve' | 'reject' | null>(null);
  const options = detail ? allowedActions(detail) : [];

  function startAction(action: ReviewAction) {
    if (action === 'export') void act(action);
    else setDecision(action);
  }

  return <dialog className="change-review" ref={ref} aria-labelledby="review-title"
    onCancel={event => { event.preventDefault(); if (!working && !decision) onClose(); }}>
    <div className="review-top">
      <ReviewIcon />
      <h2 id="review-title">变更审阅</h2>
      <span className="review-project" title={project.path}><FolderIcon size={14} />{project.name}</span>
      <button type="button" disabled={working} onClick={refresh}><RefreshCwIcon size={14} />刷新</button>
      <button type="button" disabled={working} onClick={onClose} aria-label="关闭变更审阅"><XIcon size={16} /></button>
    </div>
    <div className="review-columns">
      <aside className="review-list">
        <div className="review-filter">
          <select aria-label="按变更状态筛选" value={filter} disabled={working}
            onChange={event => void load(event.target.value as ChangeState | '')}>
            <option value="">全部状态</option>
            {Object.entries(changeStates).map(([state, label]) => <option value={state} key={state}>{label}</option>)}
          </select>
          {page && <span>{page.total} 条</span>}
        </div>
        <nav key={filter + offset} aria-label="变更列表" aria-busy={!page && !error}>
          {page?.items.map(item =>
            <button type="button" key={item.id} disabled={working} aria-current={selected === item.id}
              onClick={() => void select(item.id)}>
              <div><StateLabel state={item.state} /><time dateTime={item.updated_at}>{timestamp(item.updated_at)}</time></div>
              <strong>{visibleText(item.instruction)}</strong>
              <small>#{item.id.slice(0, 8)} · {sources[item.source]} · {item.changed_paths.length} 个文件</small>
            </button>)}
          {page?.items.length === 0 && <p>暂无匹配的变更</p>}
          {detail && filter && detail.state !== filter && <p>右侧变更已移出当前筛选结果。</p>}
        </nav>
        {page && (page.total > pageSize || offset > 0) && <div className="review-pages">
          <button type="button" disabled={working || !offset} onClick={() => void load(filter, offset - pageSize)}>上一页</button>
          <span>第 {1 + offset / pageSize} 页</span>
          <button type="button" disabled={working || offset + pageSize >= page.total}
            onClick={() => void load(filter, offset + pageSize)}>下一页</button>
        </div>}
      </aside>
      <section className="review-main" aria-label="变更详情">
        {error && <div className="review-error" role="alert">
          <span>{error}</span><button type="button" onClick={refresh}>刷新重试</button>
        </div>}
        {detail ? <>
          <div className="review-content" key={detail.id}>
            <Detail item={detail} />
          </div>
          {receipt && <div className="review-receipt" role="status">
            <CheckIcon /><div>
              <strong>补丁与复验回执已导出</strong>
              <code aria-label="补丁路径">{visibleText(receipt.path)}</code>
              <code aria-label="回执路径">{visibleText(receipt.receipt_path)}</code>
              <div>请通过可信渠道单独核对回执 SHA-256</div>
              <code aria-label="回执 SHA-256">{receipt.receipt_sha256}</code>
            </div>
          </div>}
          <div className="review-actions">
            <span>{detail.state === 'approved' ? '仅导出到本机，不会应用补丁。' : '审阅不会改动项目文件。'}</span>
            {options.map(action => <button key={action} type="button" className={action === 'reject' ? '' : 'review-primary'}
              disabled={working || Boolean(error) || (action === 'export' && !!receipt)}
              onClick={() => startAction(action)}>
              {action === 'export' && receipt ? '已导出' : actions[action]}
            </button>)}
          </div>
          {decision && <DecisionDialog action={decision} item={detail} working={working}
            onCancel={() => setDecision(null)}
            onSubmit={async note => { await act(decision, note); setDecision(null); }} />}
        </> : !error && (page?.items.length === 0
          ? filter || offset ? <p className="review-empty">没有匹配项，请切换状态或刷新列表。</p> : <EmptyChanges />
          : <p className="review-empty" role="status">正在读取变更…</p>)}
      </section>
    </div>
  </dialog>;
}

export function ChangeReview({ project, rpc, disabled }: ReviewProps & { disabled: boolean }) {
  const [open, setOpen] = useState(() => window.location.hash === '#review');
  return <>
    <button type="button" className="review-launch" aria-haspopup="dialog" disabled={disabled} onClick={() => setOpen(true)}>
      <ReviewIcon />变更审阅
    </button>
    {open && <ReviewDialog project={project} rpc={rpc} onClose={() => {
      if (window.location.hash === '#review') window.location.hash = '';
      setOpen(false);
    }} />}
  </>;
}

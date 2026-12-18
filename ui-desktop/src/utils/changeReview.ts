/** Wire contract for the project-scoped desktop.changes RPCs. */
export const changeStates = {
  pending: '待验收',
  verified: '待审阅',
  approved: '已通过',
  rejected: '已驳回',
  inconclusive: '证据不足',
  failed: '失败',
  generating: '生成中',
  verifying: '验收中',
  interrupted: '已中断',
};

export type ChangeState = keyof typeof changeStates;
export type ReviewAction = 'approve' | 'reject' | 'export';

export interface ChangeSummary {
  id: string;
  instruction: string;
  source: 'model' | 'import' | 'demo';
  state: ChangeState;
  created_at: string;
  updated_at: string;
  changed_paths: string[];
}

export interface ChangeCheck {
  status: 'passed' | 'failed' | 'error' | 'timeout' | 'not_run';
  exit_code: number | null;
  duration_ms: number;
  inputs_unchanged?: boolean | null;
  marker_found?: boolean | null;
}

export interface ChangeDetail extends ChangeSummary {
  digest: string;
  stale: boolean;
  diff: string;
  command: string[];
  vm_image?: string;
  reason: string;
  base_sha256: string;
  candidate_sha256: string;
  patch_sha256: string;
  audit_sha256?: string;
  policy_sha256?: string;
  timeout_seconds?: number;
  failure_exit_code?: number;
  verification_runs?: number;
  trials?: Array<{ baseline: ChangeCheck; candidate: ChangeCheck; reproduced: boolean; passed: boolean }>;
  reproduced?: number;
  passed?: number;
  failure_marker?: string;
  success_marker?: string;
  provider_calls?: number | null;
  edit_mode?: 'exact' | 'lines' | '';
  tool_calls: number | null;
  model: string;
  events: Array<{ at: string; state: ChangeState; reason: string; note: string }>;
  checks: { baseline: ChangeCheck; candidate: ChangeCheck } | null;
}

export interface PatchExport {
  path: string;
  sha256: string;
  receipt_path: string;
  receipt_sha256: string;
}

export function matchesExport(detail: ChangeDetail, result: PatchExport) {
  return result.sha256 === detail.patch_sha256 && /^[0-9a-f]{64}$/.test(result.sha256)
    && /^[0-9a-f]{64}$/.test(result.receipt_sha256)
    && result.path.endsWith('.patch')
    && result.receipt_path === result.path.slice(0, -6) + '.review.json';
}

function hasIdentity(change: ChangeDetail) {
  return /^[a-f0-9]{32}$/.test(change.id) && /^[a-f0-9]{64}$/.test(change.digest);
}

/** Never build a copyable shell command from paths, notes, or arbitrary RPC values. */
export function verificationCommand(change: ChangeDetail) {
  if (change.state !== 'pending' || change.stale !== false || !hasIdentity(change)) return null;
  const prefix = `rincode maintain verify ${change.id} --digest ${change.digest}`;
  if (change.vm_image === undefined || change.vm_image === '') return `${prefix} --trust-local`;
  if (typeof change.vm_image !== 'string' || !/^docker\.io\/library\/python@sha256:[0-9a-f]{64}$/.test(change.vm_image)) {
    return null;
  }
  return `${prefix} --vm-image ${change.vm_image}`;
}

function completeEvidence(change: ChangeDetail) {
  if (change.verification_runs !== undefined || change.trials !== undefined) {
    const count = change.verification_runs;
    return count !== undefined && Number.isInteger(count) && count >= 2 && count <= 5
      && change.trials?.length === count && change.reproduced === count && change.passed === count
      && change.trials.every(t => t.reproduced && t.passed
        && t.baseline.status === 'failed' && t.baseline.exit_code === change.failure_exit_code
        && t.candidate.status === 'passed' && t.candidate.exit_code === 0
        && [t.baseline, t.candidate].every(c => c.inputs_unchanged === true && c.marker_found === true));
  }
  return change.checks?.baseline.status === 'failed' && change.checks.candidate.status === 'passed'
    && [change.checks.baseline, change.checks.candidate].every(c =>
      c.inputs_unchanged !== false && c.marker_found !== false);
}

export function allowedActions(change: ChangeDetail): ReviewAction[] {
  if (!hasIdentity(change)) return [];
  const actions: ReviewAction[] = [];
  if (change.state === 'pending' || change.state === 'verified') actions.push('reject');
  if (change.stale === false && change.diff && completeEvidence(change)) {
    if (change.state === 'verified') actions.push('approve');
    if (change.state === 'approved') actions.push('export');
  }
  return actions;
}

const reasons = new Map([
  ['requested', '已接收任务'],
  ['patch_ready', '补丁已生成'],
  ['generation_failed', '补丁生成失败'],
  ['generation_tool_rejected', '工具调用被拒绝，已放弃本次修改'],
  ['generation_invalid_edit', '仍有未修正的文本匹配或语法问题'],
  ['generation_timeout', '生成超时'],
  ['generation_iteration_limit', '已达到提案迭代上限'],
  ['generation_context_limit', '模型上下文预算不足'],
  ['generation_output_limit', '模型输出长度达到上限'],
  ['generation_no_changes', '未生成有效修改'],
  ['generation_cancelled', '生成已取消'],
  ['verification_started', '开始执行验收命令'],
  ['verification_cancelled', '验收已取消'],
  ['verification_setup_failed', '验收环境或补丁回放失败'],
  ['baseline_failed_candidate_passed', '已复现问题，应用补丁后验收通过'],
  ['review_approved', '审阅者同意导出'],
  ['review_rejected', '审阅者驳回了本次变更'],
  ['patch_exported', '补丁已导出'],
  ['inputs_changed_during_verification', '验收期间，输入文件或策略发生变化'],
  ['baseline_did_not_fail', '基线未能复现预期的失败'],
  ['baseline_unstable', '旧版只在部分轮次复现故障。请先固定触发条件，再提交验收。'],
  ['candidate_unstable', '修改后仍有部分轮次未通过。请检查失败轮次，排查偶发问题。'],
  ['baseline_error', '旧版验收命令未能正常启动'],
  ['candidate_error', '新版验收命令未能正常启动'],
  ['candidate_unexpected_exit', '新版退出码异常，无法确认测试是否完整执行'],
  ['baseline_timeout', '旧版验收超时，无法确认故障'],
  ['unconfirmed_inputs', '无法确认验收副本中的文件是否保持原样'],
  ['baseline_unexpected_exit', '基线退出码与预期不符'],
  ['baseline_marker_missing', '未找到预期的失败标记'],
  ['baseline_mutated_inputs', '验收命令改写了基线副本中的输入文件'],
  ['candidate_mutated_inputs', '验收命令改写了候选副本中的输入文件'],
  ['candidate_timeout', '候选验收超时'],
  ['candidate_did_not_pass', '候选验收未通过'],
  ['candidate_marker_missing', '未找到预期的通过标记'],
  ['worker_lost', '执行进程已退出，请先核对现场'],
]);

export function reviewReason(reason: string) {
  return reasons.get(reason) ?? visibleText(reason);
}

/** Expose invisible direction changes in untrusted source, titles and review notes. */
export function visibleText(text: string) {
  return text.replace(/[\u0000-\u0008\u000b-\u001f\u007f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]/g,
    char => '\\u' + char.charCodeAt(0).toString(16).padStart(4, '0'));
}

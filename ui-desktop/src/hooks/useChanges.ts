import { useCallback, useEffect, useRef, useState } from 'react';
import type { DesktopBridge } from '../types';
import { allowedActions, matchesExport } from '../utils/changeReview';
import type { ChangeDetail, ChangeState, ChangeSummary, PatchExport, ReviewAction } from '../utils/changeReview';

export const pageSize = 25;
type Filter = ChangeState | '';
interface Page {
  items: ChangeSummary[];
  total: number;
}

class PublicReviewError extends Error {}

function message(error: unknown, fallback: string) {
  return error instanceof PublicReviewError ? error.message : fallback;
}

export function useChanges(projectId: string, rpc: DesktopBridge['rpc']) {
  const [filter, setFilter] = useState<Filter>('');
  const [offset, setOffset] = useState(0);
  const [page, setPage] = useState<Page | null>(null);
  const [selected, setSelected] = useState('');
  const [detail, setDetail] = useState<ChangeDetail | null>(null);
  const [receipt, setReceipt] = useState<PatchExport | null>(null);
  const [error, setError] = useState('');
  const [working, setWorking] = useState(false);
  const locked = useRef(false);
  // A slow response must never replace the patch under review, including on refresh.
  const generation = useRef(0);

  const request = useCallback(async (method: string, params: Record<string, unknown>) => {
    const response = await rpc(projectId, 'desktop.changes.' + method, params);
    if (typeof response?.changeError === 'string') throw new PublicReviewError(response.changeError);
    return response;
  }, [projectId, rpc]);

  const requestPage = useCallback((state: Filter, start: number): Promise<Page> =>
    request('list', { limit: pageSize, offset: start, ...(state ? { state } : {}) }),
    [request]);

  const select = useCallback(async (id: string) => {
    if (locked.current) return;
    const token = ++generation.current;
    setSelected(id);
    setDetail(null);
    setReceipt(null);
    setError('');
    try {
      const result: ChangeDetail = await request('get', { id });
      if (token !== generation.current) return;
      if (result.id !== id) throw new Error('Change identity mismatch');
      setDetail(result);
    } catch (err) {
      if (token === generation.current) setError(message(err, '无法读取这条变更，请刷新重试。'));
    }
  }, [request]);

  const load = useCallback(async (state: Filter, start = 0, prefer = '') => {
    if (locked.current) return;
    const token = ++generation.current;
    setFilter(state);
    setOffset(start);
    setPage(null);
    setSelected('');
    setDetail(null);
    setReceipt(null);
    setError('');
    try {
      const result = await requestPage(state, start);
      if (token !== generation.current) return;
      setPage(result);
      const id = result.items.find(item => item.id === prefer)?.id ?? result.items[0]?.id;
      if (id) void select(id);
    } catch (err) {
      if (token === generation.current) setError(message(err, '变更列表加载失败，请检查项目连接后刷新。'));
    }
  }, [requestPage, select]);

  useEffect(() => {
    void load('');
    return () => { generation.current++; };
  }, [load]);

  async function act(action: ReviewAction, note = '') {
    if (locked.current || error || !detail || !allowedActions(detail).includes(action)) return;
    locked.current = true;
    setWorking(true);
    const token = ++generation.current;
    const { id, digest } = detail;
    let confirmed = false;
    try {
      let next: ChangeDetail;
      if (action === 'export') {
        const result: PatchExport = await request('export', { id, digest });
        if (token !== generation.current) return;
        if (!matchesExport(detail, result)) throw new Error('Patch or verification receipt mismatch');
        setReceipt(result);
        confirmed = true;
        next = await request('get', { id });
      } else {
        next = await request('decide',
          { id, digest, decision: action, note: note.trim() });
      }
      if (token !== generation.current) return;
      if (next.id !== id || next.digest !== digest || next.state !== (action === 'reject' ? 'rejected' : 'approved')) {
        throw new Error('Unexpected review result');
      }
      confirmed = true;
      setDetail(next);
      // The inbox is ordered by updated_at. Refresh pagination after a write, keeping
      // the reviewed patch in focus rather than automatically selecting another one.
      const updated = await requestPage(filter, 0);
      if (token !== generation.current) return;
      setOffset(0);
      setPage(updated);
    } catch (err) {
      if (token === generation.current) {
        setError(confirmed ? '操作已完成，未能读取最新记录。请刷新核对。'
          : message(err, '未确认操作结果，变更状态或项目版本可能已更新，请刷新后核对。'));
      }
    } finally {
      locked.current = false;
      if (token === generation.current) setWorking(false);
    }
  }

  return { filter, offset, page, selected, detail, receipt, error, working, select, load, act,
    refresh: () => load(filter, offset, selected) };
}

import React, { useMemo, useState } from 'react';
import { CodeIcon } from '../icons';
import { visibleText } from '../utils/changeReview';
import { parseDiff } from '../utils/unifiedDiff';

export function ChangeDiff({ patch, paths }: { patch: string; paths: string[] }) {
  const { rows, added, removed } = useMemo(() => parseDiff(patch), [patch]);
  const [plain, setPlain] = useState(false);
  if (!patch) return <p className="review-empty">暂无文件差异</p>;
  return <section className="review-diff" aria-label="补丁内容">
    <div className="review-diff-bar">
      <CodeIcon />
      {paths.length === 1 ? <strong>{visibleText(paths[0])}</strong>
        : <details><summary>{paths.length} 个文件</summary>
          {paths.map(path => <div key={path}>{visibleText(path)}</div>)}
        </details>}
      <span className="review-added">+{added}</span>
      <span className="review-removed">−{removed}</span>
      {rows.length <= 3000 && <button type="button" aria-pressed={plain} onClick={() => setPlain(!plain)}>
        {plain ? '行号视图' : '补丁文本'}
      </button>}
    </div>
    {/* A bounded patch can still contain tens of thousands of short lines.
        Preserve the entire patch in one text node in that case. */}
    <div className="review-diff-scroll" tabIndex={0} aria-label="统一差异">
      {plain || rows.length > 3000
        ? <pre>{visibleText(patch)}</pre>
        : <div className="review-code">
          {rows.map(({ kind, text, before, after }, index) => {
            // The text view includes the full Git file headers. Keep every source row
            // here, even if the edited code itself looks like a header.
            if (kind === 'meta' && (/^index [0-9a-f]+\.\.[0-9a-f]+(?: \d+)?$/.test(text)
              || text.startsWith('diff --git ') || text.startsWith('--- a/')
              || (paths.length === 1 && text === '+++ b/' + paths[0]))) return null;
            return <div key={index} className={`review-line is-${kind}`}>
              {kind !== 'meta' && <>
                <span aria-hidden="true">{before}</span>
                <span aria-hidden="true">{after}</span>
              </>}
              <code>{visibleText(text)}</code>
            </div>;
          })}
        </div>}
    </div>
  </section>;
}

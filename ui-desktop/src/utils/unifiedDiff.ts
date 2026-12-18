type LineKind = 'meta' | 'hunk' | 'add' | 'remove' | 'context';
interface DiffLine {
  kind: LineKind;
  text: string;
  before?: number;
  after?: number;
}

/** Track declared hunk lengths, since real edits can themselves start with --- or +++. */
export function parseDiff(patch: string) {
  const lines = patch.split('\n');
  if (lines.at(-1) === '') lines.pop();
  let before = 0, after = 0, remainingBefore = 0, remainingAfter = 0;
  let added = 0, removed = 0;
  const rows = lines.map((text): DiffLine => {
    const header = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/.exec(text);
    if (header) {
      before = Number(header[1]);
      remainingBefore = Number(header[2] ?? 1);
      after = Number(header[3]);
      remainingAfter = Number(header[4] ?? 1);
      return { kind: 'hunk', text };
    }
    if (text.startsWith('+') && remainingAfter > 0) {
      added++;
      remainingAfter--;
      return { kind: 'add', text, after: after++ };
    }
    if (text.startsWith('-') && remainingBefore > 0) {
      removed++;
      remainingBefore--;
      return { kind: 'remove', text, before: before++ };
    }
    if (text.startsWith(' ') && remainingBefore > 0 && remainingAfter > 0) {
      remainingBefore--;
      remainingAfter--;
      return { kind: 'context', text, before: before++, after: after++ };
    }
    return { kind: 'meta', text };
  });
  return { rows, added, removed };
}

import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

// web-tools works with any proxy provider and depends on no other project. Providers are
// named in docs/proxies.md, as examples, and nowhere else.
const root = fileURLToPath(new URL('../../../', import.meta.url));
const NAMES = /evomi|nordvpn|nord_|scartoffie/i;
const ALLOWED = new Set(['docs/proxies.md', 'packages/toolkit/test/neutral.test.ts']);

describe('provider-neutral', () => {
  it('names no provider or client project outside docs/proxies.md', () => {
    const files = execFileSync('git', ['ls-files', '-co', '--exclude-standard', '--', ':!.claude/worktrees', ':!pnpm-lock.yaml'], { cwd: root, encoding: 'utf8' })
      .split('\n')
      .filter((f) => f && !ALLOWED.has(f));
    const named = files.flatMap((f) => {
      let text: string;
      try { text = readFileSync(root + f, 'utf8'); } catch { return []; } // deleted, not committed yet
      return text.split('\n').flatMap((line, i) => (NAMES.test(line) ? [`${f}:${i + 1}`] : []));
    });
    expect(named).toEqual([]);
  });
});

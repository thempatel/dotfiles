import { readFileSync } from 'node:fs';
import * as path from 'node:path';
import { test } from 'node:test';
import { parseGitNumStat } from '../lib/git.ts';

test('parseGitNumStat', (t) => {
  const dataDir = path.join(import.meta.dirname, 'data');
  const numstatContent = readFileSync(path.join(dataDir, 'numstat.txt'), 'utf8');
  const lines = numstatContent.trim().split('\n');

  const result = parseGitNumStat(lines);

  t.assert.snapshot(result);
});

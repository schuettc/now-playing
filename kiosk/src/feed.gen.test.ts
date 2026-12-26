import { readFile } from 'node:fs/promises';
import { expect, it } from 'vitest';
import { feedTypes, target } from '../scripts/feed-types.mjs';

it('feed.gen.ts is what the server says it sends (run `pnpm feed:types`)', async () => {
  expect(await readFile(target, 'utf8')).toBe(await feedTypes());
});

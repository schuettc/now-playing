import assert from 'node:assert/strict';
import { drive, feed, onScreen } from './lib.mjs';

await drive('find-a-record', '/', async (page, shot) => {
  await feed({ hear: null });
  await feed({ hear: null });
  assert.equal((await onScreen()).state, 'NEEDS_ID');
  await page.getByRole('link', { name: 'Help identify this song' }).click();
  await page.waitForURL('**/lookup?from=needs-id');
  const search = page.getByRole('textbox', { name: 'Search' });
  await search.waitFor();
  await shot('lookup');

  await search.fill('lanterns harbor');
  const card = page.getByRole('button', { name: /Harbor Lights.*The Paper Lanterns/ }).last();
  await card.waitFor();
  await page.getByRole('button', { name: 'Done', exact: true }).click();
  await shot('results');

  await card.click();
  await page.getByRole('button', { name: 'B2 Harbor Lights' }).waitFor();
  await shot('tracks');

  await page.getByRole('button', { name: 'B2 Harbor Lights' }).click();
  await page.getByText('Set as playing · B2').waitFor();
  await page.waitForURL(/:\d+\/$/);
  await page.getByRole('heading', { level: 1, name: 'Harbor Lights', exact: true }).waitFor();
  const now = await onScreen();
  assert.deepEqual([now.release_id, now.track_position, now.match_method], [101, 'B2', 'user-identified']);
  await page.locator('[data-card="picked"]').waitFor();
  await shot('playing');
});

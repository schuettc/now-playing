import assert from 'node:assert/strict';
import { drive, feed, get, onScreen } from './lib.mjs';

const nightFerry = { artist: 'The Paper Lanterns', title: 'Night Ferry' };
const saltAndRope = { artist: 'The Paper Lanterns', title: 'Salt and Rope' };

await drive('pi-screen', '/', async (page, shot) => {
  const title = (t) => page.getByRole('heading', { level: 1, name: t, exact: true }).waitFor();
  const pill = page.getByRole('button', { name: 'Something wrong?' });
  const row = (pos) => page.getByTestId(`tappable-row-${pos}`);

  await page.getByText('Matching against your collection…').waitFor();
  await shot('listening');

  await feed({ hear: { ...nightFerry, offset: 30 } });
  await title('Night Ferry');
  assert.equal(await pill.getAttribute('data-state'), 'confirmed-shazam');
  assert.equal(await row('A1').getAttribute('data-row-state'), 'current');
  await shot('matched');

  await row('A2').click();
  await title('Salt and Rope');
  assert.equal(await pill.getAttribute('data-state'), 'user-pinned');
  assert.equal((await onScreen()).match_method, 'user-identified');
  await shot('picked-in-tracklist');

  await feed({ hear: { ...nightFerry, offset: 60 } });
  assert.equal((await onScreen()).track_position, 'A2');
  await shot('one-other-match-does-not-move-it');

  await feed({ hear: { ...saltAndRope, offset: 20 } });
  assert.equal((await onScreen()).track_position, 'A2');

  await pill.click();
  await page.getByTestId('something-wrong-picker').waitFor();
  assert.deepEqual(
    await page.locator('[data-testid^="something-wrong-row-"] > div:first-child').allTextContents(),
    ['Wrong track', 'Wrong album', 'Wrong song entirely', 'Change album art'],
  );
  await shot('something-wrong');

  await page.getByTestId('something-wrong-row-wrong-track').click();
  await page.waitForURL('**/lookup?from=admin&scope=track');
  await page.getByRole('button', { name: 'A3 Low Tide' }).click();
  await page.getByText('Set as playing · A3').waitFor();
  await title('Low Tide');
  assert.equal((await onScreen()).duration_seconds, undefined);
  await shot('track-with-no-length');

  const [latest] = (await get('/api/history/recent?limit=1')).plays;
  console.log('newest history row:', JSON.stringify(latest));
});

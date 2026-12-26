import assert from 'node:assert/strict';
import { drive, feed } from './lib.mjs';

await drive('dashboard', '/dashboard', async (page, shot) => {
  const albums = async () => Object.fromEntries(await page.locator('#albums .album').evaluateAll((cards) =>
    cards.map((c) => [c.querySelector('.title').textContent, c.querySelector('.plays').textContent])));
  const rows = () => page.locator('#recent .row:not(.head)');
  const ready = () => page.getByText(/^Updated /).waitFor();

  await ready();
  assert.deepEqual(await albums(), {
    'Harbor Lights': '2 plays', 'Far Stations': '1 play', 'Short Songs': '1 play',
  });
  assert.equal(await rows().count(), 12);
  assert.match(await rows().first().innerText(), /Slow Signal · Glass Meridian/);
  await shot('past-plays');

  await feed({ hear: { artist: 'Tin Orchard', title: 'Kettle', offset: 5 } });
  await page.reload();
  await ready();
  assert.equal(await rows().count(), 13);
  assert.match(await rows().first().innerText(), /Kettle · Tin Orchard/);
  assert.equal((await albums())['Short Songs'], '2 plays');
  await shot('after-a-new-play');
});

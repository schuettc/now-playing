import assert from 'node:assert/strict';
import { buttonsCanBeHit, drive, feed, get, onScreen } from './lib.mjs';

const lanterns = (title, offset) => ({ hear: { artist: 'The Paper Lanterns', title, offset } });
const orchard = (title, offset) => ({ hear: { artist: 'Tin Orchard', title, offset } });

await drive('pi-screen', '/', async (page, shot) => {
  const title = (t) => page.getByRole('heading', { level: 1, name: t, exact: true }).waitFor();
  const pill = page.getByRole('button', { name: 'Something wrong?' });
  const row = (pos) => page.getByTestId(`tappable-row-${pos}`);
  const card = page.getByTestId('correction-card');
  const button = (name) => page.getByRole('button', { name, exact: true });

  const lit = () => page.locator('[data-row-state="current"]').evaluateAll((rows) => rows.map((r) => r.dataset.testid));
  /** One card of this kind, its words, and the pill's. */
  const says = async (kind, words, pillWords) => {
    await page.locator(`[data-card="${kind}"]`).waitFor();
    await page.waitForTimeout(500); // the card before it fades
    assert.equal(await card.count(), 1);
    assert.equal((await card.innerText()).replace(/\n+/g, ' '), words);
    if (pillWords) assert.ok((await pill.innerText()).includes(pillWords), await pill.innerText());
  };
  const titleLines = () => page.locator('h1').evaluate((h) => Math.round(h.offsetHeight / parseFloat(getComputedStyle(h).lineHeight)));
  /** The card stands level with the cover and every button can be hit. */
  const inPlace = async (lines) => {
    if (lines) assert.equal(await titleLines(), lines);
    const [a, b] = await page.evaluate(() => [
      document.querySelector('[data-testid="correction-card"]'),
      document.querySelector('.aspect-square'),
    ].map((e) => e.getBoundingClientRect().bottom));
    assert.ok(Math.abs(a - b) <= 2, `card ends at ${a}, cover at ${b}`);
    await buttonsCanBeHit(page);
  };

  await page.getByText('Matching against your collection…').waitFor();
  await shot('listening');

  await feed(lanterns('Night Ferry', 30));
  await title('Night Ferry');
  assert.equal(await pill.getAttribute('data-state'), 'confirmed-shazam');
  assert.deepEqual(await lit(), ['tappable-row-A1']);
  assert.equal(await card.count(), 0);
  await shot('matched');

  await row('A3').click();
  await title('Low Tide');
  await says('picked', 'You picked this Undo', 'Picked by you');
  assert.deepEqual(await lit(), ['tappable-row-A3']);
  assert.equal((await onScreen()).certainty, 'picked');
  await inPlace(1);
  await page.waitForTimeout(3500); // the learning chip goes
  await shot('after-pick');

  await feed(lanterns('Night Ferry', 60));
  await feed(lanterns('Night Ferry', 75));
  assert.equal((await onScreen()).track_position, 'A3');
  await says('picked', 'You picked this Undo', 'Picked by you');
  await shot('held-against-two-matches');

  await button('Undo').click();
  await title('Night Ferry');
  await says('undone', 'Undone The Pi also forgot what it learned from your pick.', 'Shazam · matched');
  assert.equal((await onScreen()).pick, null);
  await inPlace();
  await shot('undone');
  await card.waitFor({ state: 'detached', timeout: 11_000 });

  // A tap here, then another pick on the search page: only that one is lit.
  await row('A2').click();
  await title('Salt and Rope');
  await pill.click();
  await page.getByTestId('something-wrong-picker').waitFor();
  assert.deepEqual(
    await page.locator('[data-testid^="something-wrong-row-"] > div:first-child').allTextContents(),
    ['Wrong track', 'Wrong song entirely', 'Change album art'],
  );
  await shot('something-wrong');
  await page.getByTestId('something-wrong-row-wrong-track').click();
  await page.waitForURL('**/lookup?from=admin&scope=track');
  await page.getByRole('button', { name: 'A3 Low Tide' }).click();
  await page.getByText('Set as playing · A3').waitFor();
  await title('Low Tide');
  assert.deepEqual(await lit(), ['tappable-row-A3']);
  await button('Undo').click();
  await title('Salt and Rope');
  await button('Undo').click({ timeout: 11_000 });
  await title('Night Ferry');

  // The same song on another record.
  await feed(lanterns('Night Ferry', 90));
  await pill.click();
  await page.getByTestId('something-wrong-row-wrong-album').click();
  await page.getByTestId('alternates-modal').getByRole('button', { name: /Collected Singles/ }).click();
  await page.getByText('Collected Singles').first().waitFor();
  await says('picked', 'You picked this record Undo', 'Picked by you');
  await inPlace();
  await shot('record-only');

  // A title of three lines leaves the card where it is.
  await feed(lanterns('Letters From the Winter Market', 5));
  await title('Letters From the Winter Market');
  await says('picked', 'You picked this record Undo', 'Picked by you');
  await inPlace(3);
  await shot('three-line-title');
  await button('Undo').click();
  await says('undone', 'Undone The Pi also forgot what it learned from your pick.');
  await card.waitFor({ state: 'detached', timeout: 11_000 });

  // The song ends and the next is a guess: its card is the only one.
  await feed(orchard('Kettle', 42));
  await title('Kettle');
  await page.waitForTimeout(3500);
  await feed({ hear: null });
  await title('Doorbell');
  await page.getByTestId('guess-confirm-card').waitFor();
  assert.equal(await card.count(), 0);
  await buttonsCanBeHit(page);
  await shot('guess');
  await button("Yes, that's Doorbell").click();
  await says('picked', 'You picked this Undo', 'Picked by you');

  // The last track of a side is over and nothing more is recognized.
  await feed(orchard('Attic', 37));
  await feed(orchard('Attic', 38));
  if ((await onScreen()).title !== 'Attic') await button('Undo').click();
  await feed(orchard('Attic', 39));
  await title('Attic');
  await page.waitForTimeout(10_000); // over by now, and not said yet
  assert.equal((await onScreen()).out_of_date, false);
  await page.locator('[data-card="out-of-date"]').waitFor({ timeout: 40_000 });
  await says('out-of-date', 'May be out of date Nothing recognized for 1 minute. The next song may be playing. What’s playing?', 'Last matched 1 min ago');
  await inPlace(1);
  // It counts on by itself: the browser's clock moves, the server sends nothing.
  await page.evaluate(() => {
    const now = Date.now.bind(Date);
    Date.now = () => now() + 180_000;
  });
  await page.waitForTimeout(1500);
  await says('out-of-date', 'May be out of date Nothing recognized for 3 minutes. The next song may be playing. What’s playing?', 'Last matched 3 min ago');
  await shot('out-of-date');
  await button('What’s playing?').click();
  await page.waitForURL('**/lookup?from=admin&scope=track');
  await page.getByRole('button', { name: 'B2 Attic' }).waitFor();

  const [latest] = (await get('/api/history/recent?limit=1')).plays;
  console.log('newest history row:', JSON.stringify(latest));
});

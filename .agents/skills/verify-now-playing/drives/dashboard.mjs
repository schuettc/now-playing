import assert from 'node:assert/strict';
import { drive, feed, get } from './lib.mjs';

await drive('dashboard', '/dashboard', async (page, shot) => {
  const albums = async () => Object.fromEntries(await page.locator('#albums .album').evaluateAll((cards) =>
    cards.map((c) => [c.querySelector('.title').textContent, c.querySelector('.plays').textContent])));
  const activity = () => page.locator('#heatmap .cell').evaluateAll((cells) =>
    cells.reduce((n, c) => n + Number(/ · (\d+) play/.exec(c.title)?.[1] ?? 0), 0));
  const rows = () => page.locator('#recent .row:not(.head)');
  const row = (n) => rows().nth(n);
  const track = (n) => row(n).locator('.track').innerText();
  const list = async (count) => {
    const all = await rows().locator('.track').allInnerTexts();
    return all.slice(0, count);
  };
  const button = (n, name) => row(n).getByRole('button', { name, exact: true });
  const edit = page.locator('#recent .edit');
  const focused = () => page.evaluate(() => {
    const at = document.activeElement;
    const rows = [...document.querySelectorAll('#recent .row:not(.head)')];
    return [rows.indexOf(at.closest('.row')), at.textContent];
  });
  // Every change on the page is one it made after a reply from the server.
  const until = async (what, check) => {
    for (let i = 0; i < 50 && !(await check()); i++) await page.waitForTimeout(100);
    assert.ok(await check(), what);
  };
  const ready = () => page.getByText(/^Updated /).waitFor();
  const tick = async () => {
    const reloaded = page.waitForResponse(/\/api\/plays\?/);
    await page.clock.fastForward(30_000);
    await reloaded;
    await page.waitForTimeout(200);
  };
  // The second click of a double click, with the pointer where it is.
  const clickAgain = async (at) => {
    await at?.hover();
    await page.mouse.down({ clickCount: 2 });
    await page.mouse.up({ clickCount: 2 });
    await page.waitForTimeout(300);
  };
  // Hold back the server's next answer to a request until told to let go.
  const hold = async (url) => {
    let letGo;
    let arrived;
    const told = new Promise((r) => { letGo = r; });
    const here = new Promise((r) => { arrived = r; });
    await page.route(url, async (route) => {
      const response = await route.fetch();
      arrived();
      await told;
      await route.fulfill({ response });
    }, { times: 1 });
    return { here, letGo };
  };
  const noSidewaysScroll = async () => assert.equal(
    await page.evaluate(() => document.documentElement.scrollWidth - innerWidth), 0,
  );

  const thrown = [];
  page.on('pageerror', (e) => thrown.push(String(e)));
  await page.clock.install();
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.reload();
  await ready();
  const saved = await get('/api/plays?source=all&limit=200');
  const start = [
    'Harbor Lights · The Paper Lanterns', 'Last Train Inland · The Paper Lanterns',
    'Harbor Lights · The Paper Lanterns', 'Paper Boats · The Paper Lanterns',
    'The Lamp Room · The Paper Lanterns',
  ];
  assert.deepEqual(await albums(), {
    'Harbor Lights': '3 plays', 'Far Stations': '1 play', 'Short Songs': '1 play',
  });
  assert.equal(await activity(), 10);
  assert.deepEqual(await list(5), start);
  assert.equal(await rows().count(), 50);
  await rows().first().scrollIntoViewIfNeeded();
  await shot('songs');

  // Everything, and back.
  await page.getByRole('button', { name: 'Everything' }).click();
  await until('AirPlay shows', async () => (await track(4)) === 'Slow Signal · Glass Meridian');
  assert.equal(await row(4).getByRole('button').count(), 0);
  await page.getByRole('button', { name: 'Records' }).click();
  await until('only records show', async () => (await track(4)) === start[4]);

  // Another track of the record, by keyboard, which joins two songs.
  await button(1, 'Change').focus();
  await page.keyboard.press('Enter');
  await edit.getByText('as saved').waitFor();
  assert.deepEqual(await edit.locator('.tracks b').allTextContents(), ['A1', 'A2', 'A3', 'A4', 'B1', 'B2', 'B3']);
  assert.equal(await edit.locator('.cur').innerText().then((t) => t.replace(/\s+/g, ' ')), 'B3 Last Train Inland as saved');
  await shot('pick-the-track');
  await page.keyboard.press('Escape');
  await edit.waitFor({ state: 'detached' });
  assert.deepEqual(await focused(), [1, 'Change']);
  await page.keyboard.press('Enter');
  await edit.getByRole('button', { name: /^B2/ }).focus();
  await page.keyboard.press('Enter');
  await edit.waitFor({ state: 'detached' });
  await until('the songs join', async () => (await track(1)).startsWith('Paper Boats'));
  assert.equal(await track(0), 'Harbor Lights · The Paper Lanterns\nPart of it was Last Train Inland');
  assert.deepEqual(await focused(), [0, 'Change']);
  await shot('joined');
  await button(0, 'Change').click();
  await edit.getByRole('button', { name: /^A2/ }).click();
  await until('it says every title it was changed from', async () => (await track(0))
    === 'Salt and Rope · The Paper Lanterns\nWas Harbor Lights and Last Train Inland');
  await button(0, 'Undo').click();
  await until('the last change is undone', async () => (await track(0)).startsWith('Harbor Lights'));
  await button(0, 'Undo').click();
  await until('the songs part', async () => (await track(1)) === start[1]);
  assert.deepEqual(await list(5), start);

  // Four saved plays, one line, to a different record found by search.
  await button(3, 'Change').click();
  await edit.getByRole('button', { name: 'Different record' }).click();
  await edit.getByText('Played recently').waitFor();
  assert.deepEqual(await edit.locator('.recs b').allTextContents(), ['Short Songs', 'Twelve Rooms']);
  await shot('different-record');
  const search = edit.getByRole('textbox', { name: 'Search your records' });
  await search.pressSequentially('zebra');
  await edit.getByText('None of your records match').waitFor();
  await search.fill('tin orch');
  await edit.getByText('Your records', { exact: true }).waitFor();
  assert.deepEqual(await edit.locator('.recs b').allTextContents(), ['Short Songs']);

  // A reload meanwhile, with a new song on top, disturbs none of it.
  const panelTop = async () => (await edit.boundingBox()).y;
  const before = await panelTop();
  await feed({ hear: { artist: 'Tin Orchard', title: 'Kettle', offset: 5 } });
  await tick();
  assert.equal(await track(0), 'Kettle · Tin Orchard');
  assert.equal(await search.inputValue(), 'tin orch');
  assert.ok(await search.evaluate((e) => e === document.activeElement));
  assert.ok(Math.abs(await panelTop() - before) < 1, 'the page stays where it was');
  assert.equal((await albums())['Short Songs'], '2 plays');
  await shot('after-a-reload');

  await edit.getByRole('button', { name: /Short Songs/ }).click();
  await clickAgain(edit.getByRole('button', { name: /Attic/ }));
  assert.equal(await edit.count(), 1, 'the second click on the record picks no track');
  // Once it is sent the panel can't be used, up to when the song shows.
  const sent = await hold(/\/api\/plays\/fix$/);
  const shown = await hold(/\/api\/plays\?/);
  await edit.getByRole('button', { name: /Attic/ }).click();
  const cancel = await edit.getByRole('button', { name: 'Cancel' }).boundingBox();
  for (const stage of [sent, shown]) {
    await stage.here;
    await page.waitForTimeout(100);
    await page.mouse.click(cancel.x + cancel.width / 2, cancel.y + cancel.height / 2);
    await page.keyboard.press('Escape');
    assert.equal(await edit.count(), 1);
    assert.deepEqual(thrown, []);
    stage.letGo();
  }
  await until('the song is changed', async () =>
    (await track(4)) === 'Attic · Tin Orchard\nWas Paper Boats');
  assert.equal(await row(4).locator('.album').innerText(), 'Short Songs');
  assert.equal((await albums())['Short Songs'], '3 plays');
  assert.equal((await get('/api/history/recent')).plays.filter((p) => p.title === 'Attic').length, 4);
  assert.equal(await activity(), 12);
  await shot('changed');
  await button(4, 'Undo').click();
  await until('the change is undone', async () => (await track(4)) === start[3]);
  assert.equal((await albums())['Short Songs'], '2 plays');

  // Remove, and back.
  await button(2, 'Remove').click();
  await until('the song is removed', async () => /Removed$/.test(await track(2)));
  await clickAgain();
  assert.match(await track(2), /Removed$/, 'the second click on Remove is not one on Undo');
  assert.deepEqual(await row(2).getByRole('button').allTextContents(), ['Undo']);
  assert.match(await row(2).locator('.album').evaluate((e) => getComputedStyle(e).textDecorationLine), /line-through/);
  await shot('removed');
  await button(2, 'Undo').click();
  await until('the song is back', async () => (await track(2)) === start[1]);
  await clickAgain(button(2, 'Change'));
  assert.equal(await edit.count(), 0);

  // The right position with another song's title isn't "as saved".
  assert.equal(await track(12), 'Window · Tin Orchard');
  await button(12, 'Change').click();
  await edit.getByRole('button', { name: /^A3/ }).waitFor();
  assert.equal(await edit.getByText('as saved').count(), 0);
  await edit.getByRole('button', { name: /^A3/ }).click();
  await until('its title is put right', async () => (await track(12)) === 'Stairs · Tin Orchard\nWas Window');
  await button(12, 'Undo').click();
  await until('its title is back', async () => (await track(12)) === 'Window · Tin Orchard');
  // Either of a track's two titles is its own.
  for (const names of [{ title: 'Window (2019 Mix)', clean_title: 'Window' }, { title: 'Window', clean_title: 'Win' }]) {
    await page.route('**/api/release/102/tracklist', (route) =>
      route.fulfill({ json: { ok: true, tracks: [{ position: 'A3', ...names }] } }), { times: 1 });
    await button(12, 'Change').click();
    await edit.getByText('as saved').waitFor();
    await page.keyboard.press('Escape');
  }

  // What can't be saved says so, and changes nothing.
  const refuse = (how) => page.evaluate((how) => {
    window.realFetch ??= window.fetch;
    window.fetch = async (url, init) => {
      if (!how || init?.method !== 'POST') return window.realFetch(url, init);
      if (how === 'unreachable') throw new TypeError('Failed to fetch');
      return new Response(JSON.stringify({ ok: false, reason: how }), { status: 404 });
    };
  }, how);
  await refuse('unreachable');
  await button(2, 'Remove').click();
  await until('it says so', async () =>
    (await track(2)) === `${start[1]}\nCouldn't save that. Try again.`);
  await refuse('unknown-play');
  await button(2, 'Change').click();
  await edit.getByRole('button', { name: /^B2/ }).click();
  await until('it says why', async () =>
    (await track(2)) === `${start[1]}\nThat play is no longer there. Reload the page.`);
  await shot('refused');
  assert.match(await page.evaluate(() => document.activeElement.textContent), /^B2/);
  await refuse(null);
  await edit.getByRole('button', { name: 'Cancel' }).click();
  assert.equal(await track(2), start[1]);

  // A reload begun before Change was opened, whose answer no longer has the
  // line: a new song pushed it off the end.
  await feed({ hear: { artist: 'Tin Orchard', title: 'Doorbell', offset: 5 } });
  const early = await hold(/\/api\/plays\?/);
  await page.clock.fastForward(30_000);
  await early.here;
  const lastLine = await track(49);
  await button(49, 'Change').click();
  await edit.getByRole('button', { name: 'Different record' }).click();
  await search.fill('zebra');
  early.letGo();
  await until('the new song shows', async () => (await track(0)) === 'Doorbell · Tin Orchard');
  assert.equal(await search.inputValue(), 'zebra');
  assert.equal(await page.locator('#recent .row.open .track').innerText(), lastLine);
  await page.keyboard.press('Escape');

  // As far back as was saved, and a reload keeps it.
  const more = page.getByRole('button', { name: 'Show earlier plays' });
  await more.click();
  await until('all of them show', async () => (await rows().count()) === 76);
  assert.equal(await more.isVisible(), false);
  assert.equal(await track(75), 'Hallway · Cedar Avenue');
  await row(70).scrollIntoViewIfNeeded();
  const at = (await row(70).boundingBox()).y;
  await feed({ hear: { artist: 'Tin Orchard', title: 'Stairs', offset: 5 } });
  await tick();
  assert.equal(await rows().count(), 77);
  assert.ok(Math.abs((await row(71).boundingBox()).y - at) < 1, 'the page stays where it was');

  // A phone.
  await page.setViewportSize({ width: 390, height: 844 });
  await noSidewaysScroll();
  await button(5, 'Change').click();
  await edit.getByText('as saved').waitFor();
  await noSidewaysScroll();
  await shot('phone-tracks');
  await edit.getByRole('button', { name: 'Different record' }).click();
  await edit.getByText('Played recently').waitFor();
  await noSidewaysScroll();
  await shot('phone-records');
  await page.keyboard.press('Escape');

  // Every saved play is as it was.
  const now = await get('/api/plays?source=all&limit=200');
  assert.deepEqual(now.lines.slice(3), saved.lines);
});

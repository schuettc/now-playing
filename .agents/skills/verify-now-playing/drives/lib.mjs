// Shared by the drives. Env: RUN (this run's evidence directory), PORT, and
// PLAYWRIGHT_DIR (a directory with playwright installed in it).
import { appendFile, readFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import assert from 'node:assert/strict';

const { RUN, PORT, PLAYWRIGHT_DIR } = process.env;
const { chromium } = createRequire(`${PLAYWRIGHT_DIR}/`)('playwright');
const base = `http://127.0.0.1:${PORT}`;
const results = async () => (await readFile(`${RUN}/replay.out`, 'utf8')).split('\n').filter((l) => l.includes('"step"'));

/** Append one step and wait for the replay to finish it. */
export async function feed(step) {
  const before = (await results()).length;
  await appendFile(`${RUN}/steps.jsonl`, `${JSON.stringify(step)}\n`);
  let done = [];
  for (let i = 0; i < 300 && done.length <= before; i++) {
    await new Promise((r) => setTimeout(r, 100));
    done = await results();
  }
  const result = JSON.parse(done[before]);
  assert.equal(result.error, undefined);
  return result;
}

export const get = async (path) => (await fetch(base + path)).json(); // skylos: ignore SKY-D216 — base is always http://127.0.0.1 on this run's own port
export const onScreen = async () => (await get('/api/now-playing')).payload;

/** Open a page at the kiosk's size, run the drive, close the browser. */
export async function drive(name, path, fn) {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1920, height: 1080 } });
  const errors = [];
  page.on('pageerror', (e) => errors.push(String(e)));
  page.on('console', (m) => {
    // Made-up records have no covers. The cursor file is a known fault: the
    // app doesn't serve it.
    const { url } = m.location();
    if (m.type() === 'error' && !/\/art\/|\/cursor-light\.svg$/.test(url)) errors.push(`${m.text()} ${url}`);
  });
  let n = 0;
  const shot = async (what) => {
    await page.waitForTimeout(700);
    const file = `${RUN}/${name}-${String(++n).padStart(2, '0')}-${what}.png`;
    await page.screenshot({ path: file });
    console.log(`ok ${what}  ${file}`);
  };
  try {
    await page.goto(base + path);
    await fn(page, shot);
    assert.deepEqual(errors, []);
  } catch (e) {
    await page.screenshot({ path: `${RUN}/${name}-failed.png` });
    throw e;
  } finally {
    await browser.close();
  }
}

/** Every button on the page can be hit: 44px high or more, on the screen,
 *  and nothing else at its centre. */
export async function buttonsCanBeHit(page) {
  const bad = await page.evaluate(() => [...document.querySelectorAll('button')].flatMap((b) => {
    const r = b.getBoundingClientRect();
    const at = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
    return r.height >= 44 && b.contains(at) ? [] : [`${b.innerText} ${Math.round(r.height)}px, at its centre ${at?.outerHTML.slice(0, 80)}`];
  }));
  assert.deepEqual(bad, []);
}

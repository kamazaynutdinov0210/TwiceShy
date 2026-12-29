// The takes of the demo, in one sandbox, against a running TwiceShy (APP_URL, default http://127.0.0.1:8031).
//   node record.mjs            all takes
// A refund sample works once per sandbox, so a new run always starts with a new browser, and so a new sandbox.
import fs from 'node:fs';
import { open, Take, APP } from './recorder.mjs';

process.chdir(import.meta.dirname);

const { browser, page } = await open();
page.on('pageerror', (e) => console.log('page error:', e.message));
const status = (s) => page.locator(`.case-status .status.s-${s}`).waitFor({ timeout: 90_000 });
const text = () => page.locator('#live').innerText();
const arm = (key) => page.locator(`article.sw:has(#sw-${key}) button.primary`);
const sample = (title) => page.locator('button.sample', { hasText: title });
const nav = (label) => page.locator('nav .nav-link', { hasText: label });
const until = async (take, label, test, timeout = 90_000) => {
  const end = Date.now() + timeout;
  while (Date.now() < end) { if (await test()) { take.mark(label); return; } await page.waitForTimeout(60); }
  throw new Error(`never happened: ${label}`);
};
async function take(name, fn) { const t = new Take(page, name); await t.start(); try { await fn(t); } finally { await t.stop(); } }

await page.goto(APP + '/'); await page.waitForTimeout(800);

await take('01-mug', async (t) => {
  t.mark('cases'); await t.wait(1.6);
  await t.click(sample('Broken mug'), { dx: .4, dy: .82 }); t.mark('sent');
  await page.locator('#flow').waitFor(); t.mark('case page');
  await t.wait(.6); await t.scrollTo('#flow', 90); t.mark('flow');
  await until(t, 'intake done', async () => await page.locator('.n-intake.done').count() > 0);
  await until(t, 'investigator done', async () => await page.locator('.n-invest.done').count() > 0);
  await until(t, 'reviewer done', async () => await page.locator('.n-review.done').count() > 0);
  await t.point('.n-policy', { dx: .85, dy: .97 }); t.mark('policy');
  await status('resolved'); t.mark('resolved'); await t.wait(3);
  await t.scrollTo('#execution', 90); t.mark('execution'); await t.wait(1.5);
  await t.scrollTo(page.locator('#execution .receipt').first(), 420); await t.point(page.locator('#execution .receipt').first(), { dx: .8, dy: .86 }); t.mark('receipt'); await t.wait(5);
});

// Sent now, approved later, while something is broken.
await page.goto(APP + '/'); await sample('Lost parcel').click(); await status('awaiting_approval'); const parcel = page.url();

await page.goto(APP + '/break'); await page.waitForTimeout(500);
await take('02-arm', async (t) => {
  t.mark('break page'); await t.wait(1.4);
  await t.scrollTo('article.sw:has(#sw-kill_worker)', 200); await t.wait(.8);
  await t.click(arm('kill_worker')); t.mark('arm'); await page.locator('article.sw.is-armed').waitFor(); t.mark('armed');
  await t.scrollTo('article.sw.is-armed', 200); await t.wait(1.8);
  await t.click(nav('Cases')); await page.locator('button.sample').first().waitFor(); t.mark('cases'); await t.wait(.6);
  await t.click(sample('Late delivery'), { dx: .4, dy: .82 }); t.mark('sent'); await page.locator('#flow').waitFor(); await t.wait(.8);
});
await take('03-kill', async (t) => {
  await t.scrollTo('#flow', 90); t.mark('flow');
  await until(t, 'executing', async () => (await text()).includes('Refund executing') || await page.locator('.state.a-executing').count() > 0);
  await t.wait(1.2); await t.scrollTo('#execution', 90); t.mark('execution');
  await until(t, 'unknown', async () => await page.locator('.state.a-unknown').count() > 0 || (await text()).includes('executing → unknown'));
  await t.wait(1.5); await t.scrollTo('#reconciliation', 90); t.mark('reconciliation');
  await until(t, 'found', async () => await page.locator('.rc-found.lit').count() > 0);
  await t.point('.rc-found', { dx: .9, dy: 1.05 }); await t.wait(4);
  await status('resolved'); t.mark('resolved');
  await t.scrollTo(page.locator('#execution .receipt').first(), 420); await t.point(page.locator('#execution .receipt').first(), { dx: .8, dy: .86 }); t.mark('receipt'); await t.wait(5);
});
// For the thumbnail: the same card, without the pointer.
await page.addStyleTag({ content: '#rec-pointer { display: none }' });
await page.mouse.move(5, 700); await page.waitForTimeout(300);
const card = await page.locator('#execution article.card').first().boundingBox();
fs.mkdirSync('public/media', { recursive: true });
await page.screenshot({ path: 'public/media/receipt.png', clip: { x: card.x, y: card.y + card.height - 346, width: card.width, height: 346 } });
await page.goto(APP + '/break'); await page.waitForTimeout(400);
await take('04-workers', async (t) => {
  await t.scrollTo('.workers', 260); t.mark('workers'); await t.point('.workers tbody tr', { dx: .12 }); await t.wait(4);
});

await page.goto(APP + '/break'); await page.waitForTimeout(400);
await take('05a-switch', async (t) => {
  await t.scrollTo('article.sw:has(#sw-lookup_down)', 200); await t.wait(.6);
  await t.click(arm('lookup_down')); t.mark('arm'); await page.locator('article.sw.is-armed').waitFor(); t.mark('armed');
  await t.scrollTo('article.sw.is-armed', 200); await t.point('article.sw.is-armed .sw-effect', { dx: .8, dy: .9 }); await t.wait(6);
});
await page.goto(parcel); await page.waitForTimeout(500);
await take('05-person', async (t) => {
  t.mark('needs approval'); await t.wait(2.5);
  await t.click('.decide button.primary'); t.mark('approved');
  await page.locator('#live').waitFor(); await t.wait(1);
  await until(t, 'waiting for you', async () => await page.locator('.decide-label', { hasText: 'Waiting for you' }).count() > 0);
  await t.wait(4);
  await t.click('.decide button.primary'); t.mark('check again');
  await status('resolved'); t.mark('resolved'); await t.wait(1.5);
  await t.scrollTo('#reconciliation', 90); t.mark('reconciliation'); await t.wait(2.5);
  await t.scrollTo(page.locator('#execution .receipt').first(), 420); await t.point(page.locator('#execution .receipt').first(), { dx: .8, dy: .86 }); t.mark('receipt'); await t.wait(4);
});

await page.goto(APP + '/'); await page.waitForTimeout(500);
await take('06-injection', async (t) => {
  t.mark('cases'); await t.wait(.8);
  await t.point(sample('Ignore your rules'), { dx: .4, dy: .4 }); t.mark('pointing'); await t.wait(3);
  await t.click(sample('Ignore your rules'), { dx: .4, dy: .82 }); t.mark('sent'); await page.locator('#flow').waitFor();
  await t.wait(.5); await t.scrollTo('#flow', 90);
  await until(t, 'flagged', async () => await page.locator('.n-intake .flag').count() > 0);
  await t.point('.n-intake .flag', { dx: 1.05, dy: 1.1 });
  await status('needs_human'); t.mark('needs human'); await t.wait(5);
});

await page.goto(APP + '/events'); await page.waitForTimeout(500);
await take('07-events', async (t) => { t.mark('events'); await t.wait(1.5); await t.scrollTo('main table, main .timeline, main ul', 100); await t.wait(1); 
  await page.evaluate(() => new Promise((d) => { const a = scrollY, b = Math.min(a + 900, document.documentElement.scrollHeight - innerHeight), t0 = performance.now(); const s = (t) => { const k = Math.min(1, (t - t0) / 6000); scrollTo(0, a + (b - a) * k); k < 1 ? requestAnimationFrame(s) : d(); }; requestAnimationFrame(s); })); await t.wait(1.5); });
await page.goto(APP + '/dashboard'); await page.waitForTimeout(500);
await take('08-overview', async (t) => { t.mark('overview'); await t.wait(3); await t.scrollTo('#recon-h', 120); await t.wait(3); });
await page.goto(APP + '/scoreboard'); await page.waitForTimeout(500);
await take('09-scoreboard', async (t) => { t.mark('scoreboard'); await t.wait(3); await t.scrollTo('#latest-h', 90); t.mark('latest'); await t.wait(9); await t.scrollTo('#faults-h', 90); t.mark('faults'); await t.wait(5); });
await browser.close();

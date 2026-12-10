// IRIS tab with IRIS running here + Boards dialog rules (live Studio; read-only, presses no robot button).
import {chromium, expect} from '@playwright/test';
import fs from 'node:fs';
const runtime = JSON.parse(fs.readFileSync(new URL('../../studio_runtime.json', import.meta.url)));
const browser = await chromium.launch({headless: true, executablePath: 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe', args: ['--enable-unsafe-swiftshader']});
const page = await browser.newPage({viewport: {width: 1600, height: 1000}});
const errors = [];
page.on('pageerror', e => errors.push(e.message));
let failed = 0;
const check = (label, ok, extra = '') => { console.log((ok ? 'PASS ' : 'FAIL ') + label + (extra ? `  [${extra}]` : '')); if (!ok) failed++; };
try {
  await page.goto(runtime.url + '&tab=iris');
  await expect.poll(() => page.evaluate(() => document.body.dataset.workspace), {timeout: 15000}).toBe('iris');
  await expect.poll(() => page.textContent('#irisLocalState'), {timeout: 10000}).toBe('Running');
  check('IRIS on this laptop shows Running', true, await page.textContent('#irisLocalLog'));
  await expect.poll(() => page.isEnabled('#irisAskBtn'), {timeout: 8000}).toBe(true);
  check('Ask is enabled once IRIS answers', true);
  check('header shows Thing ready', (await page.textContent('#irisKeyText')).includes('ready'), await page.textContent('#irisKeyText'));
  check('face buttons wait for a face board', await page.locator('[data-iris-face]').first().isDisabled());
  check('the voice tab offers Thing on this laptop', (await page.textContent('#irisLocalInfo')).includes('Thing'));
  check('no Gemini key leaks into the page', !(await page.content()).match(/AIza[0-9A-Za-z_-]{10,}/));
  await page.click('#connectBtn');
  await page.waitForSelector('#connectDialog[open]');
  await page.waitForTimeout(800);
  for (const id of ['headPort', 'portSelect', 'fingersPort']) {
    const bt = await page.locator(`#${id} option`).evaluateAll(os => os.filter(o => /Bluetooth/.test(o.textContent)).every(o => o.disabled));
    check(`${id}: Bluetooth ports cannot be chosen`, bt);
  }
  check('Connect is disabled with no USB board plugged in',
    await page.isDisabled('#headConnect') && await page.isDisabled('#connectNow') && await page.isDisabled('#fingersConnect'));
  check('the lists say no USB board is plugged in', (await page.locator('#headPort option').first().textContent()).includes('No USB board'));
  check('no page errors', errors.length === 0, errors.join(' | '));
} finally { await browser.close(); }
console.log(failed ? `${failed} failed` : 'all passed');
process.exit(failed ? 1 : 0);

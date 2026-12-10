// Robot tab against the running Studio (read-only: it only reads /api/robot; it presses no robot button).
// Usage (Studio running): node digital_twin/dev/verify-robot-tab.mjs [screenshot-dir]
import {chromium, expect} from '@playwright/test';
import fs from 'node:fs';
const runtime = JSON.parse(fs.readFileSync(new URL('../../studio_runtime.json', import.meta.url)));
const out = process.argv[2];
const browser = await chromium.launch({headless: true, executablePath: 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe', args: ['--enable-unsafe-swiftshader']});
const page = await browser.newPage({viewport: {width: 1600, height: 1000}});
const errors = [];
page.on('pageerror', e => errors.push(e.message));
let failed = 0;
const check = (label, ok, extra = '') => { console.log((ok ? 'PASS ' : 'FAIL ') + label + (extra ? `  [${extra}]` : '')); if (!ok) failed++; };
try {
  await page.goto(runtime.url + '&tab=robot');
  await expect.poll(() => page.evaluate(() => document.body.dataset.workspace), {timeout: 15000}).toBe('robot');
  check('Studio opens on the Robot tab', true);
  await expect.poll(() => page.locator('#rbBodyJoints .rb-joint').count(), {timeout: 8000}).toBeGreaterThan(9);
  const joints = await page.locator('#rbBodyJoints .rb-joint').count();
  check('body joints listed with groups', joints >= 10, `${joints} joints`);
  check('status cards filled', (await page.textContent('#rbBody b')).includes('Body Nano') && (await page.textContent('#rbHead b')).length > 5);
  check('motions listed', await page.locator('#rbMotions button').count() >= 10);
  check('hand rows drawn', await page.locator('#rbHandR .rb-finger').count() === 6);
  check('offline Studio error hidden', await page.locator('#rbOffline').isHidden());
  check('Enable disabled while the body Nano is offline', await page.locator('#rbBodyJoints .rb-enable').first().isDisabled());
  check('uncalibrated joint explains Follow', (await page.locator('#rbBodyJoints [data-id="rightShoulder"] .rb-follow-text').textContent()).includes('calibrate first'));
  check('no page errors', errors.length === 0, errors.join(' | '));
  if (out) {
    const panel = page.locator('[data-panel="robot"]');
    await page.screenshot({path: `${out}/robot_tab_top.png`});
    await panel.evaluate(el => el.closest('.panel').scrollTop = 900);
    await page.waitForTimeout(300);
    await page.screenshot({path: `${out}/robot_tab_body.png`});
    await panel.evaluate(el => el.closest('.panel').scrollTop = 99999);
    await page.waitForTimeout(300);
    await page.screenshot({path: `${out}/robot_tab_bottom.png`});
  }
} finally {
  await browser.close();
}
console.log(failed ? `${failed} failed` : 'all passed');
process.exit(failed ? 1 : 0);

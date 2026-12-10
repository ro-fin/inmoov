// Camera preview must appear once the camera is live and recover after a restart (live Studio; camera only).
import {chromium, expect} from '@playwright/test';
import fs from 'node:fs';
const runtime = JSON.parse(fs.readFileSync(new URL('../../studio_runtime.json', import.meta.url)));
const base = runtime.url.split('#')[0];
const act = body => fetch(base + 'api/action', {method: 'POST', headers: {'X-Studio-Token': runtime.token, 'Content-Type': 'application/json'}, body: JSON.stringify(body)}).then(r => r.json());
const browser = await chromium.launch({headless: true, executablePath: 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe', args: ['--enable-unsafe-swiftshader']});
const page = await browser.newPage({viewport: {width: 1600, height: 1000}});
const errors = [];
page.on('pageerror', e => errors.push(e.message));
let failed = 0;
const check = (label, ok, extra = '') => { console.log((ok ? 'PASS ' : 'FAIL ') + label + (extra ? `  [${extra}]` : '')); if (!ok) failed++; };
const frames = () => page.evaluate(() => { const v = document.getElementById('rbCamView'); return !v.hidden && v.naturalWidth > 0; });
const broken = () => page.evaluate(() => { const v = document.getElementById('rbCamView'); return !v.hidden && v.complete && v.naturalWidth === 0; });
try {
  await page.goto(runtime.url + '&tab=robot');
  await expect.poll(() => page.evaluate(() => document.body.dataset.workspace), {timeout: 15000}).toBe('robot');
  await act({action: 'camera_stop'});
  await expect.poll(() => page.textContent('#rbCamState'), {timeout: 15000}).toBe('Off');
  check('camera off: placeholder text, no broken image', !(await broken()) && await page.isVisible('#rbCamEmpty'), await page.textContent('#rbCamEmpty'));
  await act({action: 'camera_start', camera: 0});
  let sawBroken = false;
  const t0 = Date.now();
  while (Date.now() - t0 < 30000 && !(await frames())) { sawBroken ||= await broken(); await page.waitForTimeout(250); }
  check('video appears by itself after the camera starts', await frames(), `${((Date.now() - t0) / 1000).toFixed(1)} s`);
  check('no broken-image icon while starting', !sawBroken);
  await act({action: 'camera_stop'});
  await expect.poll(() => page.textContent('#rbCamState'), {timeout: 15000}).toBe('Off');
  await act({action: 'camera_start', camera: 0});
  await expect.poll(frames, {timeout: 30000}).toBe(true);
  check('video comes back after a camera restart', true);
  check('no page errors', errors.length === 0, errors.join(' | '));
} finally { await browser.close(); }
console.log(failed ? `${failed} failed` : 'all passed');
process.exit(failed ? 1 : 0);

// Talk with Thing (live Studio, IRIS running here): a fake microphone speaks a question, and the orb must go
// listen -> gather (beats dissolve into a circle) -> burst (Thing starts speaking) with the reply captioned.
// Thing answers aloud through this laptop's speakers. Presses no robot button and moves no servo.
//   node digital_twin/dev/verify-thing-voice.mjs <spoken question .wav> <screenshot dir>
import {chromium, expect} from '@playwright/test';
import fs from 'node:fs';
const [wav, shots = '.'] = process.argv.slice(2);
const runtime = JSON.parse(fs.readFileSync(new URL('../../studio_runtime.json', import.meta.url)));
const browser = await chromium.launch({headless: true, executablePath: 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
  args: ['--enable-unsafe-swiftshader', '--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream',
         `--use-file-for-fake-audio-capture=${wav}%noloop`, '--autoplay-policy=no-user-gesture-required']});
const context = await browser.newContext({viewport: {width: 1600, height: 1000}, permissions: ['microphone']});
const page = await context.newPage();
const errors = [];
page.on('pageerror', e => errors.push(e.message));
let failed = 0;
const check = (label, ok, extra = '') => { console.log((ok ? 'PASS ' : 'FAIL ') + label + (extra ? `  [${extra}]` : '')); if (!ok) failed++; };
const phase = () => page.evaluate(() => window.thingVoice?.phase);
const orb = name => page.locator('.thing-talk').screenshot({path: `${shots}/thing-${name}.png`});
try {
  await page.goto(runtime.url + '&tab=iris');
  await expect.poll(() => page.isEnabled('#thingMic'), {timeout: 20000}).toBe(true);
  check('the microphone button is ready once Thing runs', true, await page.textContent('#thingStatus'));
  check('the tab is called Thing', (await page.textContent('[data-tab="iris"]')).trim() === 'Thing');
  await page.screenshot({path: `${shots}/studio-dark.png`});
  await orb('idle');
  await page.click('#thingMic');
  await expect.poll(() => page.getAttribute('#thingMic', 'aria-pressed'), {timeout: 5000}).toBe('true');
  check('pressing it turns the microphone on', true, await page.textContent('#thingStatus'));
  await expect.poll(phase, {timeout: 15000, intervals: [50]}).toBe('listen');
  await page.waitForTimeout(500); await orb('listening');
  check('vocal beats show while the person speaks', true);
  await expect.poll(phase, {timeout: 15000, intervals: [50]}).toBe('gather');
  await page.waitForTimeout(450); await orb('dissolving');
  check('the beats dissolve into particles when the person stops', await page.evaluate(() => window.thingVoice.particles) > 300);
  await expect.poll(phase, {timeout: 6000, intervals: [100]}).toBe('think');
  await orb('circle');
  check('the particles form a circle while Thing thinks', true, await page.textContent('#thingCaption'));
  await expect.poll(phase, {timeout: 60000, intervals: [50]}).toBe('burst');
  await page.waitForTimeout(250); await orb('explode');
  check('the circle explodes as Thing starts to speak', true, await page.textContent('#thingStatus'));
  await page.waitForTimeout(1800); await orb('speaking');
  const said = await page.textContent('#thingCaption');
  check('Thing\'s answer is captioned', /^Thing:/.test(said), said.slice(0, 120));
  await expect.poll(phase, {timeout: 60000, intervals: [200]}).toBe('idle');
  const whole = (await page.textContent('#thingCaption')).trim();     // the full reply, once Thing has finished
  check('the answer is whole: no stray text, ends a sentence', !/\*\*|check\)/.test(whole) && /[.!?…)]$/.test(whole), whole.slice(0, 160));
  await expect.poll(phase, {timeout: 60000, intervals: [200]}).toBe('idle');
  check('back to listening after the answer', (await page.textContent('#thingStatus')).startsWith('Listening'));
  await page.click('#thingMic');
  check('pressing again stops the microphone', (await page.getAttribute('#thingMic', 'aria-pressed')) === 'false');
  await page.emulateMedia({reducedMotion: 'reduce'});
  await page.goto(runtime.url + '&tab=iris');
  await expect.poll(() => page.isEnabled('#thingMic'), {timeout: 20000}).toBe(true);
  await orb('idle-reduced-motion');
  check('no page errors', errors.length === 0, errors.join(' | '));
} finally { await browser.close(); }
console.log(failed ? `${failed} failed` : 'all passed');
process.exit(failed ? 1 : 0);

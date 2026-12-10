// Face Control page in head-agent mode (real page, real head agent HTTP server, fake Uno).
// Start the fixture first: python Head/bridge/dev/face_test_fixture.py <lines.json>  (PYTHONPATH=.runtime-packages)
// Usage: node digital_twin/dev/verify-face-agent.mjs <lines.json>
import {chromium, expect} from '@playwright/test';
import fs from 'node:fs';
const linesFile = process.argv[2];
const browser = await chromium.launch({headless: true, executablePath: 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'});
const page = await browser.newPage();
const errors = [];
page.on('pageerror', e => errors.push(e.message));
const sent = () => JSON.parse(fs.readFileSync(linesFile, 'utf8'));
let failed = 0;
const check = (label, ok, extra = '') => { console.log((ok ? 'PASS ' : 'FAIL ') + label + (extra ? `  [${extra}]` : '')); if (!ok) failed++; };
try {
  await page.goto('http://127.0.0.1:8775/#agent=face-test-token');
  check('token removed from the address bar', !page.url().includes('face-test-token'), page.url());
  await page.click('#connect');
  await expect.poll(async () => page.textContent('#status'), {timeout: 5000}).toContain('Head agent connected');
  check('page connects through the agent (no Web Serial prompt)', true);
  await expect.poll(async () => page.textContent('#serialStatus'), {timeout: 5000}).toContain('Loaded saved CH0-CH7');
  check('EEPROM calibration rows load from the agent', true);
  const before = sent().length;
  // Move one slider the way the operator would; the page sends C<ch> <us> through the agent.
  const moved = await page.evaluate(() => {
    const slider = document.querySelector('input[type=range]:not([disabled])');
    if (!slider) return null;
    slider.value = String(Math.min(+slider.max, +slider.value + 20));
    slider.dispatchEvent(new Event('input', {bubbles: true}));
    slider.dispatchEvent(new Event('change', {bubbles: true}));
    return slider.value;
  });
  await page.waitForTimeout(600);
  const fresh = sent().slice(before);
  check('slider move reached the Uno as a calibrated C command', fresh.some(l => /^C\d+ \d+$/.test(l)), fresh.join(' | ') || `slider ${moved}`);
  await page.click('#connect');
  await page.waitForTimeout(500);
  check('Disconnect turns the outputs off ("0")', sent().slice(-1)[0] === '0', sent().slice(-3).join(' | '));
  check('no page errors', errors.length === 0, errors.join(' | '));
} finally {
  await browser.close();
}
console.log(failed ? `${failed} failed` : 'all passed');
process.exit(failed ? 1 : 0);

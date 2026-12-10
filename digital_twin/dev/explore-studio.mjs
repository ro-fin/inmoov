// Click through the integrated Studio like an operator (test Studio on :8799, no hardware). Reports every
// page error, failed request and toast, plus whether motions show on the twin.
import {chromium} from '@playwright/test';
const browser = await chromium.launch({headless: true, executablePath: 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe', args: ['--enable-unsafe-swiftshader']});
const page = await browser.newPage({viewport: {width: 1600, height: 1000}});
const problems = [], toasts = [];
page.on('pageerror', e => problems.push('pageerror: ' + e.message));
page.on('console', m => { if (m.type() === 'error') problems.push('console: ' + m.text().slice(0, 160)); });
page.on('response', r => { if (r.status() >= 400) problems.push(`HTTP ${r.status()} ${r.url()} @${Date.now() % 100000}`); });
page.on('dialog', d => d.accept());
const toastNow = async label => { const t = await page.locator('#toast').textContent().catch(() => ''); toasts.push(`${label} -> ${t}`); };
const sleep = ms => page.waitForTimeout(ms);
await page.goto('http://127.0.0.1:8799/');
await page.waitForFunction(() => window.studioDebug?.ready, null, {timeout: 60000});
await sleep(1500);
console.log('workspace:', await page.evaluate(() => document.body.dataset.workspace));
// Motions should move the twin in Preview with no board.
const before = await page.evaluate(() => ({...window.studioDebug.targets}));
await page.click('#rbMotions button:has-text("hi")'); await sleep(300); await toastNow('motion hi');
await sleep(2500);
const after = await page.evaluate(() => ({...window.studioDebug.targets}));
const moved = Object.keys(after).filter(k => Math.abs((after[k] ?? 0) - (before[k] ?? 0)) > 2);
console.log('twin joints moved by "hi":', moved.join(', ') || 'NONE');
await page.click('#rbMotions button:has-text("fist")'); await sleep(300); await toastNow('motion fist (replaces)');
await sleep(1500);
const fist = await page.evaluate(() => window.studioDebug.targets.rightIndex);
console.log('twin right index during fist:', fist?.toFixed?.(1));
await page.click('#rbMotionStop'); await sleep(400); await toastNow('stop motion');
// Autonomy on (dialog accepted) then Stop everything.
await page.click('#rbAutonomy'); await sleep(800); await toastNow('autonomy on');
console.log('autonomy text:', await page.textContent('#rbAutonomyState'));
await page.click('#rbStop'); await sleep(800); await toastNow('stop everything');
console.log('autonomy after stop:', await page.isChecked('#rbAutonomy'), await page.textContent('#rbAutonomyState'));
// Follow on the locked left arm (allowed) and on an uncalibrated joint (disabled).
const leftFollow = page.locator('#rbBodyJoints [data-id="leftShoulder"] .rb-follow input');
console.log('left shoulder follow enabled:', await leftFollow.isEnabled());
await leftFollow.check(); await sleep(600); await toastNow('follow left shoulder');
console.log('right shoulder follow disabled:', await page.locator('#rbBodyJoints [data-id="rightShoulder"] .rb-follow input').isDisabled());
// Hands + head buttons offline.
console.log('hands connect enabled:', await page.isEnabled('#rbHandsConnect'), '| home disabled:', await page.isDisabled('#rbHandsHome'));
// Camera list
await sleep(1500);
console.log('webcams:', await page.locator('#rbCamSelect option').allTextContents());
// IRIS via Alt+I
await page.keyboard.press('Alt+i'); await sleep(500);
console.log('after Alt+I workspace:', await page.evaluate(() => document.body.dataset.workspace));
console.log('IRIS header:', await page.textContent('#irisKeyText'), '| ask disabled:', await page.isDisabled('#irisAskBtn'));
// Other tabs still work, and back to Robot.
for (const tab of ['control', 'inspect', 'spares', 'motion', 'robot']) { await page.click(`[data-tab="${tab}"]`); await sleep(400); }
console.log('back on:', await page.evaluate(() => document.body.dataset.workspace), '| body rows:', await page.locator('#rbBodyJoints .rb-joint').count());
// Robot-mode switch then Preview
await page.click('#modeRobot').catch(() => {}); await sleep(500); await page.click('#modePreview').catch(() => {}); await sleep(300);
await page.screenshot({path: process.argv[2] + '/explore_end.png'});
console.log('TOASTS:\n  ' + toasts.join('\n  '));
console.log('PROBLEMS:\n  ' + (problems.join('\n  ') || 'none'));
await browser.close();

import {chromium} from '@playwright/test';
import {readFileSync} from 'node:fs';

const runtime = JSON.parse(readFileSync(new URL('../../studio_runtime.json', import.meta.url), 'utf8'));
const browser = await chromium.launch({headless:true, executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'});
const page = await browser.newPage({viewport:{width:1440,height:950}});
const errors = [];
page.on('pageerror', error => errors.push(error.message));
await page.goto(runtime.url);
await page.click('[data-tab="control"]');
await page.waitForFunction(() => document.querySelector('#mcJoint')?.options.length === 40);
const count = await page.locator('#mcJoint option').count();
const groups = await page.locator('#mcJoint optgroup').evaluateAll(nodes => nodes.map(n => [n.label, n.querySelectorAll('option').length]));
await page.selectOption('#mcJoint', 'rightThumb');
const rightThumb = await page.locator('#mcPin').textContent();
await page.selectOption('#mcJoint', 'leftWrist');
const leftWrist = await page.locator('#mcPin').textContent();
await page.selectOption('#mcJoint', 'rightOmoplate');
const rightOmo = await page.locator('#mcPin').textContent();
await page.selectOption('#mcJoint', 'jaw');
const jaw = await page.locator('#mcPin').textContent();
const headDisabled = await page.locator('#mcEnable').isDisabled();
const status = await page.locator('#mcStatus').textContent();
await page.screenshot({path:'C:/Users/rk037/Documents/Codex/2026-11-16/d-claude-projects/work/mega-calibrator.png'});
console.log(JSON.stringify({count,groups,rightThumb,leftWrist,rightOmo,jaw,headDisabled,status,errors},null,2));
await browser.close();
if (count !== 40 || rightThumb !== 'Mega D23' || leftWrist !== 'Mega D45' ||
    rightOmo !== 'Mega D32' || !jaw?.includes('PCA 13') || !headDisabled || errors.length) process.exit(1);

import {chromium} from '@playwright/test';

const browser = await chromium.launch({headless:true, executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'});
const page = await browser.newPage({viewport:{width:1440,height:950}});
const errors = [];
page.on('pageerror', error => errors.push(error.message));
await page.goto('http://127.0.0.1:8799/#token=fixture-token&tab=control');
await page.waitForFunction(() => document.querySelector('#mcJoint')?.options.length === 40);
await page.evaluate(() => dispatchEvent(new CustomEvent('twin-joint-selected', {detail:{id:'rightBicep'}})));
const picked = await page.locator('#mcJoint').inputValue();
const pin = await page.locator('#mcPin').textContent();
const label = await page.locator('#jPin').textContent();
await page.selectOption('#mcJoint', 'leftWrist');
const wrist = await page.locator('#mcPin').textContent();
console.log(JSON.stringify({picked,pin,label,wrist,errors}));
await browser.close();
if (picked !== 'rightBicep' || pin !== 'Mega D26' || !label?.startsWith('Mega D') || wrist !== 'Mega D45' || errors.length) process.exit(1);

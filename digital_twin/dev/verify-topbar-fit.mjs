// E-STOP must be fully on screen at every common laptop width (live Studio; read-only).
import {chromium} from '@playwright/test';
import fs from 'node:fs';
const runtime = JSON.parse(fs.readFileSync(new URL('../../studio_runtime.json', import.meta.url)));
const browser = await chromium.launch({headless: true, executablePath: 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe', args: ['--enable-unsafe-swiftshader']});
let failed = 0;
try {
  for (const width of [360, 420, 600, 820, 1024, 1280, 1366, 1440, 1536, 1600, 1920]) {
    const page = await browser.newPage({viewport: {width, height: 860}});
    await page.goto(runtime.url);
    await page.waitForSelector('#estop');
    await page.waitForTimeout(1200);
    const box = await page.locator('#estop').boundingBox();
    const overflow = await page.evaluate(() => document.querySelector('.topbar').scrollWidth - document.querySelector('.topbar').clientWidth);
    const pageWidth = await page.evaluate(() => document.documentElement.scrollWidth);   // no sideways scroll
    const brand = await page.locator('.brand b').isVisible();
    const ok = box && box.x >= 0 && box.x + box.width <= width && overflow <= 0 && pageWidth <= width;
    console.log(`${ok ? 'PASS' : 'FAIL'} ${width}px: E-STOP ${box ? Math.round(box.x) + '..' + Math.round(box.x + box.width) : 'missing'}, top bar overflow ${overflow}px, page ${pageWidth}px, brand name ${brand ? 'shown' : 'hidden'}`);
    if (!ok) failed++;
    await page.close();
  }
} finally { await browser.close(); }
console.log(failed ? `${failed} failed` : 'all passed');
process.exit(failed ? 1 : 0);

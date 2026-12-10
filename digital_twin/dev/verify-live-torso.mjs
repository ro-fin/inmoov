// Read-only live check: no servo, enable, calibration or autonomy action is sent.
import {chromium,expect} from '@playwright/test';
import {readFileSync,mkdirSync} from 'node:fs';
const runtime=JSON.parse(readFileSync(new URL('../../studio_runtime.json',import.meta.url),'utf8'));
const browser=await chromium.launch({headless:true,executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',args:['--enable-unsafe-swiftshader']});
try {
  const page=await browser.newPage({viewport:{width:1440,height:1000}}),errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.goto(runtime.url+'&tab=robot');
  await page.waitForFunction(()=>window.studioDebug?.ready,{timeout:30000});
  await expect(page.locator('#rbAutonomyState')).toContainText('On · Robot');
  const samples=[];
  for(let i=0;i<24;i++) {
    samples.push(await page.evaluate(()=>({on:studioDebug.state.autonomy.on,
      outputs:studioDebug.state.enabled.flatMap((v,i)=>v?[i]:[]),
      lean:studioDebug.targets.lean,waist:studioDebug.targets.waist,
      ack:[studioDebug.state.acknowledged[8],studioDebug.state.acknowledged[9]]})));
    await page.waitForTimeout(650);
    if(samples.length>=6&&new Set(samples.map(s=>s.ack.join(','))).size>1&&
      new Set(samples.map(s=>s.lean+','+s.waist)).size>1) break;
  }
  expect(samples.every(s=>s.on)).toBe(true);
  expect(samples.every(s=>s.outputs.includes(8)&&s.outputs.includes(9))).toBe(true);
  expect(new Set(samples.map(s=>s.ack.join(','))).size).toBeGreaterThan(1);
  expect(new Set(samples.map(s=>s.lean+','+s.waist)).size).toBeGreaterThan(1);
  mkdirSync('C:/tmp/inmoov-twin-autonomy',{recursive:true});
  await page.locator('#rbAutonomyState').scrollIntoViewIfNeeded();
  await page.screenshot({path:'C:/tmp/inmoov-twin-autonomy/live-robot-autonomy.png'});
  expect(errors).toEqual([]);
  console.log(JSON.stringify({result:'PASS',samples,errors}));
} finally {await browser.close();}

import {chromium,expect} from '@playwright/test';
import {spawn} from 'node:child_process';
import {mkdirSync} from 'node:fs';

const fixture=spawn('D:/inmoov/Python311/python.exe',['digital_twin/dev/studio_test_fixture.py'],{
  cwd:new URL('../..',import.meta.url),windowsHide:true,env:{...process.env,PYTHONPATH:'.runtime-packages'},stdio:['ignore','pipe','pipe']});
let browser;
const out='C:/tmp/inmoov-twin-autonomy';mkdirSync(out,{recursive:true});
try {
  await new Promise((resolve,reject)=>{
    const timer=setTimeout(()=>reject(Error('Fixture startup timed out')),15000);
    fixture.stdout.on('data',data=>{if(String(data).includes('fixture ready')){clearTimeout(timer);resolve();}});
    fixture.once('error',reject);fixture.once('exit',code=>{clearTimeout(timer);reject(Error(`Fixture exited ${code}`));});
  });
  browser=await chromium.launch({headless:true,executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',args:['--enable-unsafe-swiftshader']});
  const page=await browser.newPage({viewport:{width:1440,height:1000}}),errors=[];
  page.on('pageerror',error=>errors.push(error.message));
  await page.goto('http://127.0.0.1:8799/#token=fixture-token&tab=robot');
  await page.waitForFunction(()=>window.studioDebug?.ready,{timeout:30000});
  await expect(page.locator('#rbAutonomyTwin')).toHaveAttribute('aria-pressed','true');
  const before=await page.evaluate(()=>['i01.torso.topStom','i01.torso.midStom'].map(n=>studioDebug.twin.node(n).quaternion.toArray()));
  await page.locator('#rbAutonomy').check();
  await expect(page.locator('#rbAutonomyState')).toContainText('On · Twin only');
  await page.waitForFunction(()=>Math.abs(studioDebug.targets.waist)>0.5&&Math.abs(studioDebug.targets.lean)>0.1);
  const moving=await page.evaluate(()=>({targets:{waist:studioDebug.targets.waist,lean:studioDebug.targets.lean},
    q:['i01.torso.topStom','i01.torso.midStom'].map(n=>studioDebug.twin.node(n).quaternion.toArray())}));
  expect(moving.q).not.toEqual(before);
  await page.screenshot({path:out+'/autonomy-desktop.png'});
  await page.setViewportSize({width:390,height:844});
  await page.locator('#viewport').screenshot({path:out+'/autonomy-mobile-scene.png'});
  await page.locator('#rbAutonomyState').scrollIntoViewIfNeeded();
  await page.screenshot({path:out+'/autonomy-mobile-controls.png'});
  const pixels=await page.evaluate(()=>{
    const {stage}=studioDebug,r=stage.renderer,gl=r.getContext();r.render(stage.scene,stage.camera);
    const data=new Uint8Array(gl.drawingBufferWidth*gl.drawingBufferHeight*4);
    gl.readPixels(0,0,gl.drawingBufferWidth,gl.drawingBufferHeight,gl.RGBA,gl.UNSIGNED_BYTE,data);
    const colors=new Set();for(let i=0;i<data.length;i+=164)colors.add(data.slice(i,i+3).join(','));
    return {width:gl.drawingBufferWidth,height:gl.drawingBufferHeight,colors:colors.size};
  });
  expect(pixels.colors).toBeGreaterThan(20);
  await page.locator('#rbAutonomy').uncheck();
  await expect(page.locator('#rbAutonomyState')).toContainText('Off');
  await page.setViewportSize({width:1440,height:1000});

  const state=await (await page.request.get('http://127.0.0.1:8799/api/state',{headers:{'X-Studio-Token':'fixture-token'}})).json();
  state.busy=true;state.ready=true;state.profileReady=true;
  state.acknowledged=state.profiles.map(p=>p.restUs);state.positions=[...state.acknowledged];
  await page.route('**/api/state',route=>route.fulfill({json:state}));
  await page.waitForFunction(()=>!studioDebug.preview);
  await page.waitForFunction(()=>Math.abs(studioDebug.targets.rightBicep)<0.01&&Math.abs(studioDebug.targets.rightShoulder)<0.01);
  state.acknowledged[3]=state.positions[3]=1304;
  state.acknowledged[7]=state.positions[7]=1696;
  await page.waitForFunction(()=>Math.abs(studioDebug.targets.leftBicep-47.5)<0.1&&Math.abs(studioDebug.targets.rightBicep-47.5)<0.1);
  const stopBox=await page.locator('#estop').boundingBox();
  expect(stopBox.x+stopBox.width).toBeLessThanOrEqual(1440);
  await page.screenshot({path:out+'/acknowledged-arm-replica.png'});
  await page.locator('#modePreview').click();
  await page.waitForTimeout(1800);
  expect(await page.evaluate(()=>studioDebug.preview)).toBe(true);
  expect(errors).toEqual([]);
  console.log(JSON.stringify({result:'PASS',moving: moving.targets,pixels,checks:['torso pivots moving','autonomy twin only','mirrored acknowledged arms','preview survives connected polling','desktop/mobile render'],errors}));
} finally {
  await browser?.close();fixture.kill();
  await new Promise(resolve=>fixture.exitCode!==null?resolve():fixture.once('exit',resolve));
}

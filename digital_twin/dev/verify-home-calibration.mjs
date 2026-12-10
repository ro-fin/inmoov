import {chromium, expect} from '@playwright/test';
import {spawn} from 'node:child_process';
import {mkdirSync} from 'node:fs';

const fixture = spawn('D:/inmoov/Python311/python.exe', ['digital_twin/dev/studio_test_fixture.py'], {
  cwd: new URL('../..', import.meta.url), windowsHide:true,
  env:{...process.env, PYTHONPATH:'.runtime-packages'}, stdio:['ignore','pipe','pipe'],
});
let browser;
try {
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(Error('Fixture startup timed out')), 15000);
    fixture.stdout.on('data', data => {
      if (String(data).includes('fixture ready')) {clearTimeout(timer); resolve();}
    });
    fixture.once('exit', code => {clearTimeout(timer); reject(Error(`Fixture exited ${code}`));});
    fixture.once('error', reject);
  });
  browser = await chromium.launch({headless:true,
    executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
    args:['--enable-unsafe-swiftshader']});
  const page = await browser.newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  mkdirSync('C:/tmp/inmoov-home-check', {recursive:true});
  await page.goto('http://127.0.0.1:8799/#token=fixture-token&tab=control');
  await expect(page.locator('#mcJoint option')).toHaveCount(40);
  await expect(page.locator('#mcRobotHome')).toBeDisabled();
  await page.locator('#mcRestoreSaved').click();
  await expect(page.locator('#mcFeedback')).toContainText('calibration restored');
  await page.selectOption('#mcJoint','leftOmoplate');
  await expect(page.locator('#mcMin')).toHaveValue('1389');
  await expect(page.locator('#mcHome')).toHaveValue('1600');
  await expect(page.locator('#mcMax')).toHaveValue('1604');
  await page.selectOption('#mcJoint','eyeLeftX');
  await expect(page.locator('#mcMin')).toHaveValue('1072');
  await expect(page.locator('#mcHome')).toHaveValue('1412');
  await expect(page.locator('#mcMax')).toHaveValue('1877');
  const state = await (await page.request.get('http://127.0.0.1:8799/api/robot', {
    headers:{'X-Studio-Token':'fixture-token'}})).json();
  state.firmware='MEGA'; state.profileReady=true; state.channelSupported=true; state.boards.body.ready=true;
  for (const j of state.joints.filter(j=>j.armControl)) {
    j.enabled=true; j.confirmedEnabled=true; j.commandUs=j.homeUs; j.ackUs=j.homeUs;
  }
  const commands=[];
  await page.route('**/api/robot', route=>route.fulfill({json:state}));
  await page.route('**/api/action', route=>{
    commands.push(route.request().postDataJSON());
    return route.fulfill({json:{queued:true}});
  });
  for (const [id,index,pulse] of [['leftBicep',3,1304],['rightBicep',7,1696]]) {
    await page.selectOption('#mcJoint',id);
    await expect(page.locator('#mcSlider')).toBeEnabled();
    await expect(page.locator('#mcSlider')).toHaveAttribute('min','0');
    await expect(page.locator('#mcSlider')).toHaveAttribute('max','90');
    await expect(page.locator('#mcValue')).toHaveText('0 InMoov');
    await page.locator('#mcSlider').evaluate(node=>{node.value='45';node.dispatchEvent(new Event('input'));});
    await expect.poll(()=>commands.some(c=>c.action==='cal_body_move'&&c.index===index&&c.us===pulse)).toBe(true);
  }
  await page.selectOption('#mcJoint','leftBicep');
  for (const [label,width,height] of [['desktop',1440,1000],['mobile',390,844]]) {
    await page.setViewportSize({width,height});
    await page.locator('#mcRobotHome').scrollIntoViewIfNeeded();
    for (const id of ['mcRobotHome','mcRestoreSaved']) {
      const box = await page.locator('#'+id).boundingBox();
      if (!box || box.x < 0 || box.x + box.width > width) throw Error(`${id} clipped at ${label}`);
    }
    await page.screenshot({path:`C:/tmp/inmoov-home-check/${label}.png`});
  }
  expect(errors).toEqual([]);
  console.log('PASS: saved calibration; mirrored left/right bicep midpoint commands; exact homes; desktop/mobile fit. Hardware requests intercepted.');
} finally {
  await browser?.close();
  fixture.kill();
  await new Promise(resolve => fixture.exitCode !== null ? resolve() : fixture.once('exit', resolve));
}

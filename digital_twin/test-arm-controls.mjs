import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {armPulse, armValue} from './arm-controls.js';

const profiles = JSON.parse(readFileSync(new URL('../arm_desktop_session.json',import.meta.url),'utf8')).servos;
const scales = [[10,10,80],[40,90,180],[0,30,180],[0,0,90]];
const controls = profiles.slice(0,8).map((p,i) => ({min:scales[i%4][0],home:scales[i%4][1],max:scales[i%4][2],
  direction:[-1,1,-1,-1][i%4]*(p.reversed?-1:1),minUs:p.minUs,homeUs:p.restUs,maxUs:p.maxUs}));
for (let slot=0;slot<4;slot++) {
  const left=controls[slot], right=controls[slot+4];
  for (let value=left.min;value<=left.max;value++) {
    const a=armPulse(left,value), b=armPulse(right,value);
    assert.ok(a>=left.minUs&&a<=left.maxUs);
    assert.ok(b>=right.minUs&&b<=right.maxUs);
    assert.ok(Math.abs(a+b-3000)<=1, `Mirror mismatch slot ${slot}, command ${value}`);
    assert.ok(Math.abs(armValue(left,a)-value)<0.5);
    assert.ok(Math.abs(armValue(right,b)-value)<0.5);
  }
  assert.equal(armPulse(left,left.home),left.homeUs);
  assert.equal(armPulse(right,right.home),right.homeUs);
  for (const bad of [left.min-1,left.max+1,NaN,Infinity]) assert.throws(()=>armPulse(left,bad));
}
console.log('PASS: all eight arms use matching InMoov ratios, mirrored pulses, exact homes and calibrated bounds.');

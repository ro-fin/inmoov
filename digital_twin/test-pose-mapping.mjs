import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {armPulseToVisual,armVisualToPulse} from './pose-mapping.js';
const profiles=JSON.parse(readFileSync(new URL('../arm_desktop_session.json',import.meta.url),'utf8')).servos;
const ranges=[[80,0],[70,-70],[150,-30],[95,0]];
for(let i=0;i<4;i++) {
  const left=profiles[i],right=profiles[i+4],range=ranges[i];
  assert.equal(armPulseToVisual(left,left.restUs,range),0);
  assert.equal(armPulseToVisual(right,right.restUs,range),0);
  for(let ratio=0;ratio<=1;ratio+=0.05) {
    for(const angle of [range[0]*ratio,range[1]*ratio]) {
      const a=armVisualToPulse(left,angle,range),b=armVisualToPulse(right,angle,range);
      assert.ok(Math.abs(a+b-3000)<0.001);
      assert.ok(Math.abs(armPulseToVisual(left,a,range)-angle)<0.001);
      assert.ok(Math.abs(armPulseToVisual(right,b,range)-angle)<0.001);
    }
  }
}
console.log('PASS: all mirrored arm homes are neutral and visual travel follows calibrated pulses.');

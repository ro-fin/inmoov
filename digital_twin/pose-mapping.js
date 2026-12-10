// Joint display angles are anchored at the measured home, including mirrored arms.
export function armPulseToVisual(profile, pulse, range) {
  const mirrored = !!profile.reversed;
  const delta = (pulse-profile.restUs)*(mirrored ? -1 : 1);
  const span = delta <= 0 ? (mirrored ? profile.maxUs-profile.restUs : profile.restUs-profile.minUs) :
    (mirrored ? profile.restUs-profile.minUs : profile.maxUs-profile.restUs);
  return span > 0 ? Math.min(1, Math.abs(delta)/span)*range[delta <= 0 ? 0 : 1] : 0;
}

export function armVisualToPulse(profile, angle, range) {
  const first = angle >= 0;
  const end = range[first ? 0 : 1];
  if (!end) return profile.restUs;
  const pulseEnd = first === !!profile.reversed ? profile.maxUs : profile.minUs;
  return profile.restUs + Math.max(0,Math.min(1,angle/end))*(pulseEnd-profile.restUs);
}

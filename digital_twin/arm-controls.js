// Map the shared InMoov coordinates through measured home and pulse endpoints.
export function armPulse(control, value) {
  if (!Number.isFinite(value) || value < control.min || value > control.max) throw Error('Arm command outside calibrated scale.');
  if (value === control.home) return control.homeUs;
  const upper = value > control.home;
  const end = upper ? control.max : control.min;
  const pulseEnd = upper === (control.direction > 0) ? control.maxUs : control.minUs;
  return Math.round(control.homeUs + (value-control.home)/(end-control.home)*(pulseEnd-control.homeUs));
}

export function armValue(control, pulse) {
  pulse = Math.max(control.minUs, Math.min(control.maxUs, pulse));
  if (pulse === control.homeUs) return control.home;
  const upper = (pulse > control.homeUs) === (control.direction > 0);
  const end = upper ? control.max : control.min;
  const pulseEnd = upper === (control.direction > 0) ? control.maxUs : control.minUs;
  if (end === control.home || pulseEnd === control.homeUs) return control.home;
  return control.home + (pulse-control.homeUs)/(pulseEnd-control.homeUs)*(end-control.home);
}

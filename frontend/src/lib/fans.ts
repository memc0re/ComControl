import type { FanState } from './api.ts';

type Fan = Pick<FanState, 'usage' | 'detected_mode' | 'rpm'>;

/** The controller reports a DC or PWM connector mode. */
export const hasMode = (f: Fan) => f.detected_mode === 'dc' || f.detected_mode === 'pwm';

/**
 * The controller reports DC/PWM but measures 0 RPM. A mode stored in the
 * controller is reported even without a fan, so the mode alone proves nothing.
 * A missing or stale speed is unknown, not "no signal".
 */
export const noSpeedSignal = (f: Fan) => hasMode(f) && f.rpm.value === 0;

/** Shown by default: expected channels always, others only with sign of a fan. */
export const inUse = (f: Fan) => f.usage === 'expected' || (hasMode(f) && !noSpeedSignal(f));

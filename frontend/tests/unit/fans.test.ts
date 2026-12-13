// Which fan channels the dashboard and history show by default.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { inUse, noSpeedSignal } from '../../src/lib/fans.ts';

type Fan = Parameters<typeof inUse>[0];
const fan = (usage: Fan['usage'], detected_mode: Fan['detected_mode'], value: number | null) =>
	({ usage, detected_mode, rpm: { value } }) as Fan;

test('a stored mode without speed does not make an unused channel visible', () => {
	assert.equal(inUse(fan('unused', 'pwm', 0)), false);
	assert.equal(inUse(fan('unused', 'dc', 0)), false);
	assert.equal(inUse(fan('unused', 'pwm', 1480)), true);
	assert.equal(inUse(fan('unused', 'disconnected', null)), false);
	assert.equal(inUse(fan('unused', 'detecting', null)), false);
});

test('a missing speed is no proof of an empty connector', () => {
	assert.equal(noSpeedSignal(fan('unused', 'pwm', null)), false);
	assert.equal(inUse(fan('unused', 'pwm', null)), true);
});

test('expected channels are never hidden', () => {
	assert.equal(inUse(fan('expected', 'pwm', 0)), true);
	assert.equal(inUse(fan('expected', 'disconnected', null)), true);
	assert.equal(inUse(fan('expected', null, null)), true);
});

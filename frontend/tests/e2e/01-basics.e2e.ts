import { expect, test } from '@playwright/test';
import pkg from '../../package.json' with { type: 'json' };
import { login, setLanguage, simulate } from './helpers.ts';

test('redirects to login and rejects wrong password', async ({ page }) => {
	await page.goto('/');
	await expect(page).toHaveURL(/\/login$/);
	await setLanguage(page, 'en');
	await page.locator('#password').fill('wrong');
	await page.locator('form button[type=submit]').click();
	await expect(page.getByTestId('error-alert')).toContainText('User name or password is wrong');
});

test('dashboard shows live simulated values that update', async ({ page }) => {
	await login(page);
	await setLanguage(page, 'en');
	await expect(page.getByTestId('simulation-banner')).toBeVisible();
	await expect(page.getByTestId('app-version')).toHaveText(`ComControl version ${pkg.version}`);
	await expect(page.getByTestId('connection')).toContainText('Connected');
	// detected but unused channels are visible with live values
	const temp = page.getByTestId('sensor-temp1').getByTestId('temp-value');
	await expect(temp).toHaveText(/\d+\.\d °C/);
	await expect(page.getByTestId('fan-fan1').getByTestId('rpm-value')).toHaveText(/[1-9][\d,]* RPM/);
	// not connected channels are gaps, not zero
	await page.getByLabel('Show unused channels').check();
	await expect(page.getByTestId('sensor-temp2').getByTestId('temp-value')).toHaveText('–');
	await expect(page.getByTestId('sensor-temp2')).toContainText('Not connected');
	// the data age is refreshed by the 5 s polling
	const age = page.getByTestId('data-age');
	await expect(age).toHaveText(/\d+ s/);
	await expect(page.getByTestId('no-channels')).toBeVisible();
	// the +3.3 V rail is not shown in the overview
	await expect(page.getByText('+12 V')).toBeVisible();
	await expect(page.getByText('+3.3 V')).toHaveCount(0);
});

test('the host temperature is shown only if there is one', async ({ page }) => {
	await login(page);
	await setLanguage(page, 'en');
	const card = page.getByTestId('host-temperature');
	await expect(card).toContainText('CPU temperature');
	await expect(card).toContainText('48.3 °C');
	await expect(card).toContainText('not simulated');
	await page.route('**/api/v1/state', async (route) => {
		const response = await route.fetch();
		await route.fulfill({ response, json: { ...(await response.json()), host_temperature: null } });
	});
	await expect(card).toHaveCount(0, { timeout: 12_000 });
	await expect(page.getByTestId('connection')).toContainText('Connected');
	await page.unrouteAll({ behavior: 'ignoreErrors' });
});

test('a mode stored in the controller does not make an empty connector look populated', async ({ page }) => {
	await login(page);
	await setLanguage(page, 'en');
	await simulate(page, { fans_stored_mode: { fan2: 'pwm' } });
	// wait until the stored mode has reached the UI, then check that it stays hidden
	await page.goto('/channels');
	const ch = page.getByTestId('ch-fan2');
	await expect(ch.getByTestId('mode')).toContainText('PWM – no speed signal');
	await page.goto('/');
	await expect(page.getByTestId('fan-fan1')).toBeVisible();
	await expect(page.getByTestId('fan-fan2')).toHaveCount(0);
	await page.getByLabel('Show unused channels').check();
	await expect(page.getByTestId('fan-fan2')).toContainText('no speed signal');

	await page.goto('/channels');
	await ch.getByLabel('Name').fill('not saved');
	await ch.getByRole('button', { name: 'Detect automatically' }).click();
	await expect(ch.getByRole('status')).toContainText('Detection started.');
	await expect(ch.getByTestId('mode')).toContainText('detection in progress');
	await expect(ch.getByTestId('mode')).toContainText('not detected', { timeout: 25_000 });
	await expect(ch.getByLabel('Name')).toHaveValue('not saved');
});

test('language and theme switches', async ({ page }) => {
	await login(page);
	await setLanguage(page, 'de');
	await expect(page.getByRole('heading', { level: 1 })).toHaveText('Übersicht');
	await expect(page.locator('html')).toHaveAttribute('lang', 'de');
	await setLanguage(page, 'en');
	await expect(page.getByRole('heading', { level: 1 })).toHaveText('Dashboard');
	const dark = await page.locator('html').evaluate((el) => el.classList.contains('dark'));
	await page.getByTestId('theme-toggle').click();
	await expect(page.locator('html')).toHaveClass(dark ? /^(?!.*dark)/ : /dark/);
	// preference survives a reload (language and theme only; no credentials in storage)
	await page.reload();
	await expect(page.getByRole('heading', { level: 1 })).toHaveText('Dashboard');
	const keys = await page.evaluate(() => Object.keys(localStorage));
	expect(keys.sort()).toEqual(['comcontrol.lang', 'comcontrol.theme']);
});

test('unknown routes are real errors, not the app', async ({ request }) => {
	const api = await request.get('/api/v1/nothing');
	expect(api.status()).toBe(404);
	expect(api.headers()['content-type']).toContain('application/json');
	const asset = await request.get('/_app/missing.js');
	expect(asset.status()).toBe(404);
	const page = await request.get('/does-not-exist');
	expect(page.status()).toBe(404);
	const known = await request.get('/history');
	expect(known.status()).toBe(200);
});

test('backend loss is shown', async ({ page }) => {
	await login(page);
	await setLanguage(page, 'en');
	await page.route('**/api/v1/state', (route) => route.abort());
	await expect(page.getByTestId('backend-lost')).toBeVisible({ timeout: 12_000 });
	await page.unroute('**/api/v1/state');
	await expect(page.getByTestId('backend-lost')).toBeHidden({ timeout: 12_000 });
});

import { expect, test } from '@playwright/test';
import { login, setLanguage } from './helpers.ts';

test('disclaimer and limits are shown in both languages', async ({ page }) => {
	await login(page);
	await setLanguage(page, 'de');
	await page.goto('/settings');
	await expect(page.getByTestId('disclaimer')).toContainText('Nutzung auf eigene Gefahr');
	await expect(page.getByText('Es gibt keinen unabhängigen Wächter')).toBeVisible();
	await setLanguage(page, 'en');
	await expect(page.getByTestId('disclaimer')).toContainText('Use at your own risk');
});

test('password change and login with the new password', async ({ page }) => {
	await login(page);
	await setLanguage(page, 'en');
	await expect(page.getByText('The default password is still active')).toBeVisible();
	await page.goto('/settings');
	await page.locator('#pw-current').fill('admin');
	await page.locator('#pw-new').fill('e2e-secret-1');
	await page.locator('#pw-repeat').fill('e2e-secret-2');
	await page.getByRole('button', { name: 'Change password' }).click();
	await expect(page.getByTestId('error-alert')).toContainText('do not match');
	await page.locator('#pw-repeat').fill('e2e-secret-1');
	await page.getByRole('button', { name: 'Change password' }).click();
	await expect(page.getByText('Password changed')).toBeVisible();
	await expect(page.getByText('The default password is still active')).toBeHidden();
	await page.getByTestId('logout').click();
	await expect(page).toHaveURL(/\/login$/);
	await login(page, 'e2e-secret-1');
});

// The simulator has no USB devices to choose from, so the device API is mocked.
test('controller assignment by serial number', async ({ page }) => {
	const candidates = [
		{ usb_path: '1-4.2', serial: 'AAAA1111', product: 'Commander PRO', duplicate_serial: false },
		{ usb_path: '1-5', serial: 'BBBB2222', product: 'Commander PRO', duplicate_serial: false },
		{ usb_path: '1-6', serial: null, product: null, duplicate_serial: false },
		{ usb_path: '1-7', serial: 'CCCC3333', product: 'Commander PRO', duplicate_serial: true }
	];
	const device = {
		simulated: false, connection: 'connected', error_code: null, error_details: {}, since: null,
		usb_path: '1-4.2', serial: 'AAAA1111', assigned_serial: 'AAAA1111' as string | null,
		assigned_usb_path: null as string | null, firmware: '0.9.212', bootloader: '0.5'
	};
	const sent: Record<string, unknown>[] = [];
	await page.route('**/api/v1/device', (r) => r.fulfill({ json: device }));
	await page.route('**/api/v1/device/candidates', (r) => r.fulfill({ json: { devices: candidates } }));
	await page.route('**/api/v1/device/assign', async (r) => {
		const body = r.request().postDataJSON();
		sent.push(body);
		device.assigned_serial = body.serial;
		device.assigned_usb_path = body.serial ? null : body.usb_path;
		await r.fulfill({ json: { revision: body.revision + 1 } });
	});

	await login(page, 'e2e-secret-1');
	await setLanguage(page, 'en');
	await page.goto('/settings');
	await expect(page.getByTestId('assigned-serial')).toHaveText('AAAA1111');
	await expect(page.getByTestId('assigned-by-port')).toHaveCount(0);
	const rows = page.getByTestId('candidate');
	await expect(rows).toHaveCount(4);
	await expect(rows.nth(0).getByRole('button')).toHaveCount(0); // already assigned
	await expect(rows.nth(3).getByRole('button')).toHaveCount(0); // ambiguous
	await expect(rows.nth(3)).toContainText('same serial number');

	await rows.nth(1).getByRole('button').click();
	await expect(page.getByTestId('assigned-serial')).toHaveText('BBBB2222');
	expect(sent[0]).toMatchObject({ usb_path: '1-5', serial: 'BBBB2222' });

	await rows.nth(2).getByRole('button').click();
	await expect(page.getByTestId('assigned-by-port')).toContainText('1-6');
	expect(sent[1]).toMatchObject({ usb_path: '1-6', serial: null });
	await page.goto('/');
	await expect(page.getByTestId('assigned-by-port')).toContainText('1-6'); // permanently visible
});

import { expect, test } from '@playwright/test';

test('resumes, edits, confirms and retrieves a simulated booking', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('wayfare.session', 'browser-review'));
  await page.goto('/');

  const options = page.getByRole('region', { name: 'Available travel options' });
  await options.getByRole('button', { name: /^Select / }).first().click();
  await expect(page.getByRole('region', { name: 'Selected trip' })).toBeVisible();

  const composer = page.getByRole('textbox', { name: 'Message your travel assistant' });
  await composer.fill('Alex Demo, 30');
  await composer.press('Enter');
  const review = page.getByRole('region', { name: 'Booking review' });
  await expect(review.getByText('Alex Demo, 30')).toBeVisible();
  await review.getByRole('button', { name: 'Edit passengers' }).click();
  await composer.fill('Casey Demo, 27');
  await page.getByRole('button', { name: 'Send message' }).click();
  await expect(review.getByText('Casey Demo, 27')).toBeVisible();
  await expect(review.getByText('Alex Demo, 30')).toHaveCount(0);
  await review.getByRole('button', { name: 'Confirm booking' }).click();

  const confirmation = page.getByRole('article', { name: 'Confirmed booking' });
  const bookingId = await confirmation.getByText(/^BK[0-9A-F]{12}$/).textContent();
  await composer.fill('Confirm booking');
  const repeat = page.waitForResponse((response) =>
    new URL(response.url()).pathname === '/api/chat' && response.request().method() === 'POST',
  );
  await composer.press('Enter');
  const response = await repeat;
  expect(response.ok()).toBe(true);
  expect((await response.json()).booking_confirmation.booking_id).toBe(bookingId);
  await expect(confirmation.getByText(bookingId, { exact: true })).toBeVisible();

  await page.reload();
  await expect(confirmation.getByText(bookingId, { exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'My bookings' }).click();
  const dialog = page.getByRole('dialog', { name: 'My bookings' });
  await dialog.getByRole('button', { name: bookingId }).click();
  await expect(dialog.getByText('Booking confirmed')).toBeVisible();
});

test('mobile layout lets the user recover their prompt when extraction is unavailable', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/');
  await expect(page.getByRole('heading', { name: /The journey starts here/ })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);

  await page.getByRole('button', { name: /Find a train from Jaipur to Delhi/ }).click();
  const composer = page.getByRole('textbox', { name: 'Message your travel assistant' });
  const prompt = await composer.inputValue();
  await page.getByRole('button', { name: 'Send message' }).click();
  await expect(page.getByRole('alert')).toContainText('LLM_API_KEY is not set');
  await expect(composer).toHaveValue(prompt);
  await expect(page.getByRole('button', { name: 'Send message' })).toBeEnabled();
});

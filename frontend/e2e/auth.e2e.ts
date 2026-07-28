import { expect, test } from '@playwright/test'

const appUrl = process.env.TEST_BASE_URL || 'http://localhost:3000'

test('protects the application and supports sign in and sign out', async ({ page }) => {
  await page.goto(appUrl)
  await expect(page).toHaveURL(/\/login$/)
  await expect(page.getByRole('heading', { name: 'Sign in to TRACE' })).toBeVisible()

  await page.locator('#username').fill('wrong')
  await page.locator('#password').fill('wrong')
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await expect(page.getByText('Invalid username or password.')).toBeVisible()

  await page.locator('#username').fill('Treasury26')
  await page.locator('#password').fill('Treasury26')
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await expect(page).toHaveURL(/\/$/)
  await expect(page.getByRole('heading', { name: 'TRACE' })).toBeVisible()

  const sessionCookie = (await page.context().cookies()).find((cookie) => cookie.name === 'trace_session')
  expect(sessionCookie?.httpOnly).toBe(true)
  expect(sessionCookie?.sameSite).toBe('Strict')

  await page.getByRole('button', { name: 'Sign out' }).click()
  await expect(page).toHaveURL(/\/login$/)
})
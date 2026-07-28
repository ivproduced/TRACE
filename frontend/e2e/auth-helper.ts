import { expect, type Page } from '@playwright/test'

export async function authenticate(page: Page, appUrl: string) {
  const response = await page.request.post(`${appUrl}/api/auth/login`, {
    data: { username: 'Treasury26', password: 'Treasury26' },
  })
  expect(response.ok()).toBe(true)
}
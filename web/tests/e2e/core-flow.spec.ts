import { expect, test } from '@playwright/test'

test('search, inspect company, and view evaluation evidence', async ({ page }) => {
  await page.goto('/search')
  await expect(page.getByText('Development environment')).toBeVisible()
  await page.getByRole('checkbox', { name: 'Demo data' }).check()
  await page.getByRole('button', { name: 'Search' }).click()
  await expect(page.getByRole('link', { name: 'ACME Bank plc' })).toBeVisible()
  await expect(page.getByText('Search relevance').first()).toBeVisible()
  await expect(page.getByText('Resolution: exact')).toBeVisible()

  await page.getByRole('link', { name: 'ACME Bank plc' }).click()
  await expect(page.getByRole('heading', { name: 'Relationships' })).toBeVisible()
  await expect(page.getByText('Accessible relationship table')).toBeVisible()

  await page.getByRole('link', { name: 'Evaluation' }).click()
  await expect(page.getByRole('heading', { name: 'Evaluation dashboard' })).toBeVisible()
  await expect(page.getByText('Request latency by flow')).toBeVisible()
  await expect(page.getByText('Release gate: pass')).toBeVisible()
})

test('demo flow exposes keyboard and landmark accessibility basics', async ({ page }) => {
  await page.goto('/search')
  await page.keyboard.press('Tab')
  await expect(page.getByRole('link', { name: 'Skip to main content' })).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(page.locator('main')).toBeFocused()
  await expect(page.getByRole('navigation', { name: 'Primary navigation' })).toBeVisible()
  await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
})

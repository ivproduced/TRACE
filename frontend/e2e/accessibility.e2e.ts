import AxeBuilder from '@axe-core/playwright'
import { expect, test, type Page } from '@playwright/test'
import { authenticate } from './auth-helper'

const appUrl = process.env.TEST_BASE_URL || 'http://localhost:3000'

async function expectNoWcagViolations(page: Page) {
  const results = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'])
    .analyze()

  expect(results.violations).toEqual([])
}

test.beforeEach(async ({ page }) => {
  await authenticate(page, appUrl)
  let statusPolls = 0

  await page.route('**/api/control-families', route => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({ families: [] }),
  }))
  await page.route('**/api/predefined-scopes', route => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({ scopes: {} }),
  }))
  await page.route('**/api/estimate-scope', route => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({
      control_count: 139,
      estimated_tokens: 27800,
      estimated_minutes: 1.2,
      estimated_cost_usd: 0.14,
      mode: 'quick',
    }),
  }))
  await page.route('**/api/analyze', route => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({
      session_id: '00000000-0000-4000-8000-000000000001',
      session_token: '00000000-0000-4000-8000-000000000002',
      status: 'processing',
    }),
  }))
  await page.route('**/api/status/**', route => {
    statusPolls += 1
    const complete = statusPolls > 2
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        session_id: '00000000-0000-4000-8000-000000000001',
        stage: complete ? 'complete' : 'analyzing',
        progress: complete ? 100 : 35,
        current_step: complete ? 'Complete' : 'Analyzing evidence',
        message: complete ? 'Analysis complete' : 'Reviewing uploaded evidence',
      }),
    })
  })
  await page.route('**/api/results/**', route => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({
      assessment_scope: { baseline: 'low', mode: 'quick', controls_in_scope: 139 },
      evidence_artifacts: [],
      control_mappings: [],
      control_gaps: [],
      nist_validation_results: [],
      oscal_components: [],
      poam_entries: [],
      remediation_tasks: [],
      implemented_controls: 0,
      gaps_identified: 0,
      overall_compliance_score: 0,
    }),
  }))
})

test('major workflow states meet automated WCAG checks and keyboard expectations', async ({ page }) => {
  await page.goto(appUrl)

  await page.keyboard.press('Tab')
  await expect(page.getByRole('link', { name: 'Skip to main content' })).toBeFocused()
  await expectNoWcagViolations(page)

  await page.getByRole('button', { name: /Use NIST Template/ }).click()
  await expect(page.getByRole('button', { name: /Use NIST Template/ })).toHaveAttribute('aria-pressed', 'true')
  await page.getByRole('button', { name: /Low Impact/ }).click()
  await page.getByRole('button', { name: /Quick Scan/ }).click()
  await expect(page.getByRole('button', { name: /Quick Scan/ })).toHaveAttribute('aria-pressed', 'true')
  const continueButton = page.getByRole('button', { name: 'Continue to File Upload' })
  await expect(continueButton).toBeEnabled()
  await continueButton.click()

  await expectNoWcagViolations(page)
  const fileInput = page.locator('input[type="file"]')
  await fileInput.setInputFiles({
    name: 'firewall-rules.yaml',
    mimeType: 'text/yaml',
    buffer: Buffer.from('firewall_rules:\n  - action: allow\n'),
  })
  await expect(page.getByRole('button', { name: 'Remove firewall-rules.yaml' })).toBeVisible()
  await page.getByRole('button', { name: 'Analyze 1 Document' }).click()

  await expect(page.getByRole('progressbar', { name: 'Analysis progress' })).toBeVisible()
  await expectNoWcagViolations(page)
  await expect(page.getByRole('heading', { name: 'Analysis Complete!' })).toBeVisible()
  await expectNoWcagViolations(page)

  const overviewTab = page.getByRole('tab', { name: 'Overview' })
  await overviewTab.focus()
  await page.keyboard.press('End')
  await expect(page.getByRole('tab', { name: 'Remediation' })).toBeFocused()
  await expect(page.getByRole('tab', { name: 'Remediation' })).toHaveAttribute('aria-selected', 'true')
})

test('scope screen reflows at 320 CSS pixels without horizontal page overflow', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 800 })
  await page.goto(appUrl)

  const dimensions = await page.evaluate(() => ({
    viewportWidth: document.documentElement.clientWidth,
    contentWidth: document.documentElement.scrollWidth,
  }))

  expect(dimensions.contentWidth).toBeLessThanOrEqual(dimensions.viewportWidth)
  await expectNoWcagViolations(page)
})
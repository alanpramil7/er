import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, expect, test } from 'vitest'
import { MemoryRouter } from 'react-router'

import { App } from '../src/App'

function renderApp(path = '/search') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}><App /></MemoryRouter>
    </QueryClientProvider>,
  )
}

beforeEach(() => window.localStorage.clear())

test('shows the development boundary and explicit demo control', () => {
  renderApp()
  expect(screen.getByText('Development environment')).toBeVisible()
  expect(screen.getByRole('checkbox', { name: 'Demo data' })).not.toBeChecked()
  expect(screen.getByRole('heading', { name: 'Find a canonical company' })).toBeVisible()
})

test('searches deterministic demo data and separates relevance from confidence', async () => {
  const user = userEvent.setup()
  renderApp()
  await user.click(screen.getByRole('checkbox', { name: 'Demo data' }))
  await user.click(screen.getByRole('button', { name: 'Search' }))

  expect(await screen.findByRole('link', { name: 'ACME Bank plc' })).toBeVisible()
  expect(screen.getAllByText('Search relevance').length).toBeGreaterThan(0)
  expect(screen.getByText('Resolution: exact')).toBeVisible()
  expect(screen.getByText('Parsed query')).toBeVisible()
})

test('renders an accessible one-hop relationship table in demo mode', async () => {
  window.localStorage.setItem('resolver-demo', 'true')
  renderApp('/companies/018f4db8-8c6a-7ef5-9d7d-19a42ca21691')

  expect(await screen.findByRole('heading', { name: 'Relationships' })).toBeVisible()
  await waitFor(() => expect(screen.getAllByRole('table').length).toBeGreaterThan(0))
  expect(screen.getByText('Accessible relationship table')).toBeVisible()
  expect(screen.getAllByText('ACME Banking Services Ltd').length).toBeGreaterThan(0)
})

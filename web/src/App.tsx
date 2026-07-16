import { createContext, useContext, useEffect, useMemo, useState } from 'react'
import { NavLink, Navigate, Outlet, Route, Routes } from 'react-router'

import type { AuthContextValue, ThemeMode } from './api'
import { CompanyPage, EvaluationPage, OperationsPage, ReviewPage, SearchPage } from './pages'

interface AppContextValue {
  auth: AuthContextValue
  setAuth: (auth: AuthContextValue) => void
  demoMode: boolean
  setDemoMode: (value: boolean) => void
  theme: ThemeMode
  setTheme: (theme: ThemeMode) => void
}

const defaultAuth: AuthContextValue = {
  actorId: 'analyst-1',
  token: '',
  purposeCode: 'CUSTOMER_SERVICE',
  caseId: 'CASE-2026-0716',
  requesterActorId: 'steward-requester-1',
  approverActorId: 'steward-approver-2',
}

const AppContext = createContext<AppContextValue | null>(null)

// eslint-disable-next-line react-refresh/only-export-components
export function useAppContext(): AppContextValue {
  const value = useContext(AppContext)
  if (!value) throw new Error('App context is unavailable')
  return value
}

function readStoredBoolean(key: string): boolean {
  return window.localStorage.getItem(key) === 'true'
}

function readStoredTheme(): ThemeMode {
  return window.localStorage.getItem('resolver-theme') === 'dark' ? 'dark' : 'light'
}

function readStoredAuth(): AuthContextValue {
  try {
    const stored = window.localStorage.getItem('resolver-auth')
    return stored ? { ...defaultAuth, ...(JSON.parse(stored) as Partial<AuthContextValue>) } : defaultAuth
  } catch {
    return defaultAuth
  }
}

function Icon({ name }: { name: 'search' | 'company' | 'review' | 'operation' | 'evaluation' | 'shield' }) {
  const paths = {
    search: <><circle cx="11" cy="11" r="6"/><path d="m16 16 4 4"/></>,
    company: <><path d="M4 21V7l8-4 8 4v14"/><path d="M8 10h.01M12 10h.01M16 10h.01M8 14h.01M12 14h.01M16 14h.01M9 21v-3h6v3"/></>,
    review: <><path d="M9 11l2 2 4-5"/><path d="M5 3h14v18H5z"/></>,
    operation: <><path d="M7 7h10M14 4l3 3-3 3M17 17H7M10 14l-3 3 3 3"/></>,
    evaluation: <><path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/></>,
    shield: <><path d="M12 22s8-3.5 8-10V5l-8-3-8 3v7c0 6.5 8 10 8 10Z"/><path d="m9 12 2 2 4-5"/></>,
  }
  return <svg className="icon" viewBox="0 0 24 24" aria-hidden="true">{paths[name]}</svg>
}

function AppShell() {
  const { auth, setAuth, demoMode, setDemoMode, theme, setTheme } = useAppContext()
  const [authOpen, setAuthOpen] = useState(false)

  const updateAuth = (field: keyof AuthContextValue, value: string) => {
    setAuth({ ...auth, [field]: value })
  }

  return (
    <div className="application">
      <div className="dev-banner" role="status">
        <Icon name="shield" />
        <strong>Development environment</strong>
        <span>Dev-auth headers and tokens are visible. Do not use production credentials.</span>
        <button className="banner-button" type="button" onClick={() => setAuthOpen((open) => !open)} aria-expanded={authOpen}>
          {authOpen ? 'Hide auth panel' : 'Actor & token'}
        </button>
      </div>

      {authOpen && (
        <section className="auth-panel" aria-label="Development authentication settings">
          <div className="auth-grid">
            <label>Actor ID<input value={auth.actorId} onChange={(event) => updateAuth('actorId', event.target.value)} /></label>
            <label>Purpose code<input value={auth.purposeCode} onChange={(event) => updateAuth('purposeCode', event.target.value)} /></label>
            <label>Case ID<input value={auth.caseId} onChange={(event) => updateAuth('caseId', event.target.value)} /></label>
            <label>Requester actor<input value={auth.requesterActorId} onChange={(event) => updateAuth('requesterActorId', event.target.value)} /></label>
            <label>Approver actor<input value={auth.approverActorId} onChange={(event) => updateAuth('approverActorId', event.target.value)} /></label>
            <label className="token-field">Bearer token<textarea rows={2} value={auth.token} onChange={(event) => updateAuth('token', event.target.value)} placeholder="Paste local development JWT" /></label>
          </div>
          {!demoMode && !auth.token && <p className="inline-warning"><span aria-hidden="true">!</span> Real API mode requires a local development token.</p>}
        </section>
      )}

      <header className="site-header">
        <NavLink className="brand" to="/search" aria-label="Company Resolver home">
          <span className="brand-mark">CR</span>
          <span><strong>Company Resolver</strong><small>Identity intelligence</small></span>
        </NavLink>
        <nav className="primary-nav" aria-label="Primary navigation">
          <NavLink to="/search"><Icon name="search" /><span>Search</span></NavLink>
          <NavLink to="/companies/018f4db8-8c6a-7ef5-9d7d-19a42ca21691"><Icon name="company" /><span>Company</span></NavLink>
          <NavLink to="/reviews/review-GB-0042"><Icon name="review" /><span>Evidence</span></NavLink>
          <NavLink to="/operations"><Icon name="operation" /><span>Operations</span></NavLink>
          <NavLink to="/evaluation"><Icon name="evaluation" /><span>Evaluation</span></NavLink>
        </nav>
        <div className="header-controls">
          <label className="demo-toggle" title="Demo data is deterministic and only used when this switch is enabled">
            <input type="checkbox" checked={demoMode} onChange={(event) => setDemoMode(event.target.checked)} />
            <span>Demo data</span>
          </label>
          <div className="theme-switch" role="group" aria-label="Color theme">
            <button type="button" className={theme === 'light' ? 'selected' : ''} aria-pressed={theme === 'light'} onClick={() => setTheme('light')}>Light</button>
            <button type="button" className={theme === 'dark' ? 'selected' : ''} aria-pressed={theme === 'dark'} onClick={() => setTheme('dark')}>Dark</button>
          </div>
        </div>
      </header>

      {demoMode && <div className="demo-notice" role="status"><strong>Deterministic demo data enabled.</strong> Requests are not sent to the backend.</div>}

      <main id="main-content" className="main-content" tabIndex={-1}><Outlet /></main>
      <footer className="site-footer"><span>Company Resolver reference UI</span><span>Search relevance is never identity probability.</span></footer>
    </div>
  )
}

export function App() {
  const [auth, setAuth] = useState<AuthContextValue>(readStoredAuth)
  const [demoMode, setDemoMode] = useState(() => readStoredBoolean('resolver-demo'))
  const [theme, setTheme] = useState<ThemeMode>(readStoredTheme)

  useEffect(() => {
    document.documentElement.dataset.theme = theme
    document.documentElement.style.colorScheme = theme
    window.localStorage.setItem('resolver-theme', theme)
  }, [theme])

  useEffect(() => {
    window.localStorage.setItem('resolver-demo', String(demoMode))
  }, [demoMode])

  useEffect(() => {
    window.localStorage.setItem('resolver-auth', JSON.stringify(auth))
  }, [auth])

  const context = useMemo(() => ({ auth, setAuth, demoMode, setDemoMode, theme, setTheme }), [auth, demoMode, theme])

  return (
    <AppContext.Provider value={context}>
      <a className="skip-link" href="#main-content">Skip to main content</a>
      <Routes>
        <Route element={<AppShell />}>
          <Route index element={<Navigate to="/search" replace />} />
          <Route path="search" element={<SearchPage />} />
          <Route path="companies/:companyId" element={<CompanyPage />} />
          <Route path="reviews/:reviewId" element={<ReviewPage />} />
          <Route path="operations" element={<OperationsPage />} />
          <Route path="evaluation" element={<EvaluationPage />} />
          <Route path="*" element={<Navigate to="/search" replace />} />
        </Route>
      </Routes>
    </AppContext.Provider>
  )
}

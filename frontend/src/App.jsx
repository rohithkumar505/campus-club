import { useCallback, useEffect, useState } from 'react'
import { BrowserRouter, Navigate, Route, Routes, useNavigate } from 'react-router-dom'
import { meRequest, loginRequest, logoutRequest, eventsListRequest } from './api'
import './App.css'

function Login() {
  const nav = useNavigate()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [err, setErr] = useState('')
  const [loading, setLoading] = useState(false)

  const onSubmit = async (e) => {
    e.preventDefault()
    setErr('')
    setLoading(true)
    try {
      await loginRequest(email, password)
      nav('/')
    } catch (e2) {
      setErr(e2.data?.error || e2.message || 'Login failed')
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="cc-shell">
      <div className="cc-card">
        <h1>Campus Club</h1>
        <p className="cc-lead">Sign in to the member portal (React + Flask API).</p>
        <form onSubmit={onSubmit} className="cc-form">
          {err && <p className="cc-error">{err}</p>}
          <label>
            Email
            <input
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              required
              autoComplete="email"
            />
          </label>
          <label>
            Password
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
              minLength={8}
              autoComplete="current-password"
            />
          </label>
          <button type="submit" disabled={loading} className="cc-btn">
            {loading ? 'Signing in…' : 'Log in'}
          </button>
        </form>
        <p className="cc-hint">Flask Jinja app still runs on port 5000; this UI uses the same session via the dev proxy.</p>
      </div>
    </div>
  )
}

function Dashboard() {
  const [user, setUser] = useState(null)
  const [events, setEvents] = useState(null)
  const [err, setErr] = useState('')
  const nav = useNavigate()

  const load = useCallback(async () => {
    setErr('')
    try {
      const m = await meRequest()
      setUser(m.user)
    } catch {
      nav('/login', { replace: true })
    }
  }, [nav])

  const loadEvents = useCallback(async () => {
    try {
      const j = await eventsListRequest()
      setEvents(j.events || [])
    } catch (e) {
      setErr(e.data?.error || e.message)
    }
  }, [])

  useEffect(() => {
    load()
  }, [load])

  useEffect(() => {
    if (user) loadEvents()
  }, [user, loadEvents])

  const onLogout = async () => {
    try {
      await logoutRequest()
    } catch {
      /* still navigate */
    }
    nav('/login', { replace: true })
  }

  if (!user) {
    return <div className="cc-center">Loading…</div>
  }

  return (
    <div className="cc-app">
      <header className="cc-top">
        <strong>Campus Club</strong>
        <span className="cc-user">
          {user.first_name} {user.last_name}
        </span>
        <button type="button" className="cc-btn-ghost" onClick={onLogout}>
          Log out
        </button>
      </header>
      <main className="cc-main">
        <h2>Dashboard</h2>
        <p>Welcome, {user.first_name}. This is the React client; data comes from the Flask <code>/api</code> routes.</p>
        {err && <p className="cc-error">{err}</p>}
        <section>
          <h3>Upcoming & recent events (API)</h3>
          {events == null && <p>Loading events…</p>}
          {events && events.length === 0 && <p>No events returned.</p>}
          {events && events.length > 0 && (
            <ul className="cc-list">
              {events.slice(0, 12).map((ev) => (
                <li key={ev.event_id}>
                  <strong>{ev.event_name}</strong> — {ev.event_date} — {ev.club_name}
                </li>
              ))}
            </ul>
          )}
        </section>
      </main>
    </div>
  )
}

export default function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<Dashboard />} />
        <Route path="/login" element={<Login />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </BrowserRouter>
  )
}

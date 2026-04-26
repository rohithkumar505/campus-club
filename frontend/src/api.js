/**
 * All requests go through the Vite dev proxy to Flask (port 5000) so the session cookie stays on localhost:5173.
 */
export async function api(path, options = {}) {
  const res = await fetch(path, {
    ...options,
    credentials: 'include',
    headers: {
      ...(options.body && typeof options.body === 'string'
        ? { 'Content-Type': 'application/json' }
        : {}),
      ...options.headers,
    },
  })
  const data = res.headers.get('content-type')?.includes('application/json')
    ? await res.json().catch(() => ({}))
    : null
  if (!res.ok) {
    const err = new Error((data && data.error) || res.statusText || 'Request failed')
    err.status = res.status
    err.data = data
    throw err
  }
  return data
}

export function loginRequest(email, password) {
  return api('/api/auth/login', {
    method: 'POST',
    body: JSON.stringify({ email, password }),
  })
}

export function logoutRequest() {
  return api('/api/auth/logout', { method: 'POST' })
}

export function meRequest() {
  return api('/api/auth/me', { method: 'GET' })
}

export function eventsListRequest() {
  return api('/api/events', { method: 'GET' })
}

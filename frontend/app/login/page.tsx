'use client'

import { FormEvent, useState } from 'react'
import Image from 'next/image'
import { Eye, EyeOff, Loader2, LockKeyhole, LogIn, User } from 'lucide-react'

/** Login form that posts credentials to /api/auth/login and redirects to the app on success. */
export default function LoginPage() {
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState('')

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setSubmitting(true)
    setError('')

    try {
      const response = await fetch('/api/auth/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username, password }),
      })
      if (!response.ok) {
        const body = await response.json().catch(() => null)
        setError(body?.detail || 'Unable to sign in.')
        return
      }
      window.location.assign('/')
    } catch {
      setError('Unable to reach the authentication service.')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <main className="trace-login min-h-screen">
      <section className="trace-login-panel" aria-labelledby="login-title">
        <div className="trace-login-brand">
          <Image
            src="/brand/trace-mark.png"
            alt=""
            width={388}
            height={388}
            priority
            className="h-full w-full object-contain"
          />
        </div>
        <p className="trace-login-eyebrow">AUTHORIZED ACCESS</p>
        <h1 id="login-title">Sign in to TRACE</h1>
        <p className="trace-login-subtitle">Traceable Risk, Artifact &amp; Control Evaluation</p>

        <form onSubmit={handleSubmit} className="mt-8 space-y-5">
          <div>
            <label htmlFor="username">Username</label>
            <div className="trace-login-field">
              <User aria-hidden="true" />
              <input
                id="username"
                name="username"
                type="text"
                autoComplete="username"
                value={username}
                onChange={(event) => setUsername(event.target.value)}
                required
                autoFocus
              />
            </div>
          </div>

          <div>
            <label htmlFor="password">Password</label>
            <div className="trace-login-field">
              <LockKeyhole aria-hidden="true" />
              <input
                id="password"
                name="password"
                type={showPassword ? 'text' : 'password'}
                autoComplete="current-password"
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                required
              />
              <button
                type="button"
                onClick={() => setShowPassword((visible) => !visible)}
                aria-label={showPassword ? 'Hide password' : 'Show password'}
                className="trace-password-toggle"
              >
                {showPassword ? <EyeOff aria-hidden="true" /> : <Eye aria-hidden="true" />}
              </button>
            </div>
          </div>

          {error && <p role="alert" className="trace-login-error">{error}</p>}

          <button type="submit" disabled={submitting} className="trace-login-submit">
            {submitting ? <Loader2 className="animate-spin" aria-hidden="true" /> : <LogIn aria-hidden="true" />}
            <span>{submitting ? 'Signing in' : 'Sign in'}</span>
          </button>
        </form>
      </section>
    </main>
  )
}
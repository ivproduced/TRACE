'use client'

import { LogOut } from 'lucide-react'

/** Button that clears the session cookie via /api/auth/logout and redirects to the login page. */
export default function LogoutButton() {
  const handleLogout = async () => {
    await fetch('/api/auth/logout', { method: 'POST' })
    window.location.assign('/login')
  }

  return (
    <button type="button" onClick={handleLogout} className="trace-logout" title="Sign out">
      <LogOut aria-hidden="true" />
      <span>Sign out</span>
    </button>
  )
}
import { NextRequest, NextResponse } from 'next/server'
import { authConfig, createSessionToken, verifyCredentials } from '@/lib/auth'

/**
 * Verify submitted username/password against the configured (or dev-default)
 * credentials, then set a signed, httpOnly session cookie on success.
 */
export async function POST(request: NextRequest) {
  let credentials: { username?: unknown; password?: unknown }
  try {
    credentials = await request.json()
  } catch {
    return NextResponse.json({ detail: 'Invalid request.' }, { status: 400 })
  }

  if (typeof credentials.username !== 'string' || typeof credentials.password !== 'string') {
    return NextResponse.json({ detail: 'Username and password are required.' }, { status: 400 })
  }

  if (!await verifyCredentials(credentials.username, credentials.password)) {
    return NextResponse.json({ detail: 'Invalid username or password.' }, { status: 401 })
  }

  try {
    const response = NextResponse.json({ authenticated: true })
    response.cookies.set(authConfig.cookieName, await createSessionToken(), {
      httpOnly: true,
      secure: process.env.NODE_ENV === 'production',
      sameSite: 'strict',
      path: '/',
      maxAge: authConfig.durationSeconds,
    })
    return response
  } catch {
    return NextResponse.json({ detail: 'Authentication is not configured.' }, { status: 503 })
  }
}
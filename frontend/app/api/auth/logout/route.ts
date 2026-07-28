import { NextResponse } from 'next/server'
import { authConfig } from '@/lib/auth'

/** Clear the session cookie (maxAge 0) to log the user out. */
export async function POST() {
  const response = NextResponse.json({ authenticated: false })
  response.cookies.set(authConfig.cookieName, '', {
    httpOnly: true,
    secure: process.env.NODE_ENV === 'production',
    sameSite: 'strict',
    path: '/',
    maxAge: 0,
  })
  return response
}
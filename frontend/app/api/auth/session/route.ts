import { NextRequest, NextResponse } from 'next/server'
import { authConfig, verifySessionToken } from '@/lib/auth'

/** Report whether the request's session cookie is present and still valid, used by client-side auth checks. */
export async function GET(request: NextRequest) {
  const authenticated = await verifySessionToken(request.cookies.get(authConfig.cookieName)?.value)
  return NextResponse.json({ authenticated }, {
    status: authenticated ? 200 : 401,
    headers: { 'Cache-Control': 'no-store' },
  })
}
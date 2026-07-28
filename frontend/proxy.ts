import { NextRequest, NextResponse } from 'next/server'
import { authConfig, verifySessionToken } from '@/lib/auth'

/**
 * Route guard: redirects unauthenticated requests to /login, and redirects
 * already-authenticated users away from /login back to the app. Runs for
 * every route except the auth API, static assets, and brand images (see
 * `config.matcher` below).
 */
export async function proxy(request: NextRequest) {
  const authenticated = await verifySessionToken(request.cookies.get(authConfig.cookieName)?.value)
  const isLogin = request.nextUrl.pathname === '/login'

  if (isLogin && authenticated) {
    return NextResponse.redirect(new URL('/', request.url))
  }
  if (!isLogin && !authenticated) {
    return NextResponse.redirect(new URL('/login', request.url))
  }
  return NextResponse.next()
}

export const config = {
  matcher: ['/((?!api/auth|_next/static|_next/image|brand|favicon.ico).*)'],
}
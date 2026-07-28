/**
 * Lightweight session-cookie authentication for the demo login gate.
 * Sessions are a base64url `payload.signature` token (HMAC-SHA256), verified
 * without any server-side session store. Credentials are checked via a
 * PBKDF2 hash comparison.
 */
const SESSION_COOKIE = 'trace_session'
const SESSION_DURATION_SECONDS = 6 * 60 * 60
const PASSWORD_SALT = 'trace-auth-v1'
const PASSWORD_ITERATIONS = 210_000
// DEV-ONLY DEFAULTS: these are fallbacks used only when TRACE_AUTH_USERNAME /
// TRACE_AUTH_PASSWORD_HASH are not set in the environment. They exist so the
// app is usable out of the box in local development. Production deployments
// MUST override both via environment variables (see getSigningSecret(), which
// also refuses to fall back to a default signing key when NODE_ENV=production).
const DEFAULT_USERNAME = 'Treasury26'
const DEFAULT_PASSWORD_HASH = '57e7e10d40c6698d17e2eb927d4d0c161b9124b12b2f667547e1f9972aed0bf7'

const encoder = new TextEncoder()

// Encode/decode helpers for the URL-safe base64 variant used in session tokens.
function bytesToBase64Url(bytes: Uint8Array): string {
  let binary = ''
  for (const byte of bytes) binary += String.fromCharCode(byte)
  return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
}

function base64UrlToBytes(value: string): Uint8Array {
  const base64 = value.replace(/-/g, '+').replace(/_/g, '/')
  const padded = base64.padEnd(Math.ceil(base64.length / 4) * 4, '=')
  const binary = atob(padded)
  return Uint8Array.from(binary, (character) => character.charCodeAt(0))
}

// Compares two byte arrays in constant time to avoid leaking length/content via timing attacks.
function constantTimeEqual(left: Uint8Array, right: Uint8Array): boolean {
  if (left.length !== right.length) return false
  let difference = 0
  for (let index = 0; index < left.length; index += 1) {
    difference |= left[index] ^ right[index]
  }
  return difference === 0
}

// Returns the HMAC signing key for session tokens. In production, refuses to
// fall back to a hardcoded key — TRACE_AUTH_SECRET must be explicitly set.
function getSigningSecret(): string | null {
  const configured = process.env.TRACE_AUTH_SECRET
  if (configured) return configured
  return process.env.NODE_ENV === 'production'
    ? null
    : 'trace-local-development-signing-key'
}

// HMAC-SHA256 sign `value` with `secret`; used both to sign and to re-verify session tokens.
async function sign(value: string, secret: string): Promise<Uint8Array> {
  const key = await crypto.subtle.importKey(
    'raw',
    encoder.encode(secret),
    { name: 'HMAC', hash: 'SHA-256' },
    false,
    ['sign'],
  )
  return new Uint8Array(await crypto.subtle.sign('HMAC', key, encoder.encode(value)))
}

/**
 * Check a login attempt against the configured (or dev-default) username and
 * PBKDF2 password hash, using constant-time comparisons for both.
 */
export async function verifyCredentials(username: string, password: string): Promise<boolean> {
  const expectedUsername = process.env.TRACE_AUTH_USERNAME || DEFAULT_USERNAME
  const expectedHash = process.env.TRACE_AUTH_PASSWORD_HASH || DEFAULT_PASSWORD_HASH
  const passwordKey = await crypto.subtle.importKey(
    'raw',
    encoder.encode(password),
    'PBKDF2',
    false,
    ['deriveBits'],
  )
  const derived = new Uint8Array(await crypto.subtle.deriveBits(
    {
      name: 'PBKDF2',
      hash: 'SHA-256',
      salt: encoder.encode(PASSWORD_SALT),
      iterations: PASSWORD_ITERATIONS,
    },
    passwordKey,
    256,
  ))
  const expected = Uint8Array.from(expectedHash.match(/.{2}/g) || [], (byte) => parseInt(byte, 16))
  const usernameMatches = constantTimeEqual(encoder.encode(username), encoder.encode(expectedUsername))
  return usernameMatches && constantTimeEqual(derived, expected)
}

/** Create a signed, expiring session token (base64url payload + base64url HMAC signature). */
export async function createSessionToken(): Promise<string> {
  const secret = getSigningSecret()
  if (!secret) throw new Error('Authentication signing key is not configured.')
  const payload = bytesToBase64Url(encoder.encode(JSON.stringify({
    expiresAt: Math.floor(Date.now() / 1000) + SESSION_DURATION_SECONDS,
  })))
  const signature = bytesToBase64Url(await sign(payload, secret))
  return `${payload}.${signature}`
}

/** Verify a session token's signature and check that it hasn't expired. */
export async function verifySessionToken(token: string | undefined): Promise<boolean> {
  if (!token) return false
  const secret = getSigningSecret()
  if (!secret) return false
  const [payload, signature] = token.split('.')
  if (!payload || !signature) return false

  try {
    const expectedSignature = await sign(payload, secret)
    if (!constantTimeEqual(base64UrlToBytes(signature), expectedSignature)) return false
    const session = JSON.parse(new TextDecoder().decode(base64UrlToBytes(payload)))
    return typeof session.expiresAt === 'number' && session.expiresAt > Math.floor(Date.now() / 1000)
  } catch {
    return false
  }
}

export const authConfig = {
  cookieName: SESSION_COOKIE,
  durationSeconds: SESSION_DURATION_SECONDS,
}
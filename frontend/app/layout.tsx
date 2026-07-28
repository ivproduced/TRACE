import type { Metadata } from 'next'
import { Source_Sans_3 } from 'next/font/google'
import './globals.css'

const sourceSans = Source_Sans_3({ subsets: ['latin'] })

export const metadata: Metadata = {
  title: 'TRACE - Traceable Risk, Artifact & Control Evaluation',
  description: 'AI-Powered Compliance Automation using Google Gemini',
  icons: {
    icon: '/brand/trace-mark.png',
    apple: '/brand/trace-mark.png',
  },
}

/** Root HTML shell shared by every route: sets the page font, favicon, and default metadata. */
export default function RootLayout({
  children,
}: {
  children: React.ReactNode
}) {
  return (
    <html lang="en" className="w-full">
      <body className={`${sourceSans.className} w-full`}>{children}</body>
    </html>
  )
}

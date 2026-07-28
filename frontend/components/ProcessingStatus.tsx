'use client'

import { useEffect, useState } from 'react'
import { Loader2, CheckCircle, AlertCircle, Upload, Bot, Target, FileText, Search, Map, ClipboardCheck, ShieldCheck, Wrench, Flag } from 'lucide-react'
import axios from 'axios'

const API_URL = process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000'

interface ProcessingStatusProps {
  sessionId: string
  sessionToken: string
  onComplete: (results: any) => void
}

interface Status {
  session_id: string
  stage: string
  progress: number
  current_step: string
  message: string
  error?: string
}

/**
 * Polls the backend for real-time pipeline progress (uploading -> analyzing
 * -> mapping -> generating -> validating -> planning -> complete) and
 * renders a step-by-step progress UI. Once the session reaches the
 * "complete" stage it fetches the final results and calls `onComplete`.
 */
export default function ProcessingStatus({ sessionId, sessionToken, onComplete }: ProcessingStatusProps) {
  const [status, setStatus] = useState<Status | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let interval: NodeJS.Timeout

    // Set an initial status so the progress UI shows immediately
    setStatus({
      session_id: sessionId,
      stage: 'initializing',
      progress: 1,
      current_step: 'Initializing',
      message: 'Starting AI agent processing pipeline...'
    })

    const pollStatus = async () => {
      // Fetch the latest stage/progress for this session; on completion, fetch
      // and hand off the final results, otherwise keep polling every second.
      try {
        const requestConfig = {
          headers: { 'X-Session-Token': sessionToken }
        }
        const response = await axios.get(`${API_URL}/api/status/${sessionId}`, requestConfig)
        const statusData = response.data

        setStatus(statusData)

        // Check if complete
        if (statusData.stage === 'complete') {
          clearInterval(interval)
          // Fetch results
          const resultsResponse = await axios.get(`${API_URL}/api/results/${sessionId}`, requestConfig)
          onComplete(resultsResponse.data)
        } else if (statusData.stage === 'error') {
          clearInterval(interval)
          setError(statusData.error || 'An error occurred during processing')
        }
      } catch (err: any) {
        console.error('Error polling status:', err)
        if (err?.response?.status === 404) {
          // Session may not be registered yet; keep waiting
          return
        }
        // Don't set error on first few polls, the session might just be starting
        if (status !== null) {
          setError('Failed to get processing status')
        }
      }
    }

    // Poll immediately
    pollStatus()

    // Then poll every 1 second for faster updates
    interval = setInterval(pollStatus, 1000)

    return () => {
      if (interval) clearInterval(interval)
    }
  }, [sessionId, sessionToken, onComplete])

  if (error) {
    return (
      <div className="glass-effect rounded-2xl shadow-2xl border border-white/30 p-12">
        <div className="flex flex-col items-center justify-center">
          <div className="bg-red-100 p-6 rounded-full mb-6">
            <AlertCircle className="w-20 h-20 text-red-600" />
          </div>
          <h2 className="text-3xl font-bold text-center text-gray-900 mb-3">
            Processing Error
          </h2>
          <p className="text-center text-gray-600 mb-8 max-w-md text-lg">{error}</p>
          <button
            onClick={() => window.location.reload()}
            className="bg-gradient-to-r from-red-600 to-pink-600 hover:from-red-700 hover:to-pink-700 text-white font-bold py-4 px-8 rounded-xl transition-all transform hover:scale-105 shadow-lg"
          >
            Try Again
          </button>
        </div>
      </div>
    )
  }

  if (!status) {
    return (
      <div className="glass-effect rounded-2xl shadow-2xl border border-white/30 p-12 text-center">
        <div className="relative inline-block mb-6">
          <div className="absolute inset-0 bg-gradient-to-r from-indigo-500 to-purple-600 rounded-full blur-xl animate-pulse"></div>
          <Loader2 className="relative w-16 h-16 mx-auto text-indigo-600 animate-spin" />
        </div>
        <p className="text-xl text-gray-700 font-medium">Connecting to AI agents...</p>
        <p className="text-sm text-gray-500 mt-2">Starting analysis pipeline</p>
        <div className="mt-4 w-full bg-gray-200 rounded-full h-2 overflow-hidden">
          <div className="bg-indigo-600 h-full rounded-full animate-pulse" style={{ width: '10%' }}></div>
        </div>
      </div>
    )
  }

  const stages = [
    { id: 'uploading', label: 'Uploading files', icon: Upload },
    { id: 'initializing', label: 'Initializing analysis services', icon: Bot },
    { id: 'scoping', label: 'Applying assessment scope', icon: Target },
    { id: 'processing', label: 'Processing documents', icon: FileText },
    { id: 'analyzing', label: 'Analyzing evidence', icon: Search },
    { id: 'mapping', label: 'Mapping controls', icon: Map },
    { id: 'generating', label: 'Generating OSCAL artifacts', icon: ClipboardCheck },
    { id: 'validating_nist', label: 'Validating NIST controls', icon: ShieldCheck },
    { id: 'validating_oscal', label: 'Validating OSCAL output', icon: ClipboardCheck },
    { id: 'planning', label: 'Planning remediation', icon: Wrench },
    { id: 'finalizing', label: 'Finalizing results', icon: Flag },
  ]

  const currentStageIndex = stages.findIndex(s => s.id === status.stage)

  return (
    <div className="federal-processing bg-white border border-slate-300 p-6 sm:p-10" aria-busy="true">
      {/* Header */}
      <div className="text-center mb-10">
        <div className="inline-block mb-5">
          <Loader2 className="w-12 h-12 mx-auto text-blue-700 animate-spin" />
        </div>
        <h2 className="text-2xl font-bold text-slate-900 mb-3">
          Assessment in progress
        </h2>
        <p className="text-slate-600 text-base" role="status" aria-live="polite">{status.message}</p>
      </div>

      {/* Progress Bar */}
      <div className="mb-10">
        <div className="flex justify-between items-center mb-3">
          <span className="text-sm font-bold text-slate-900">Overall progress</span>
          <span className="text-lg font-bold text-blue-800">
            {status.progress}%
          </span>
        </div>
        <div
          className="w-full bg-gray-200 rounded-full h-4 overflow-hidden shadow-inner"
          role="progressbar"
          aria-label="Analysis progress"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={status.progress}
          aria-valuetext={`${status.progress}% complete: ${status.current_step}`}
        >
          <div
            className="bg-blue-700 h-full transition-all duration-500 ease-out"
            style={{ width: `${status.progress}%` }}
          >
          </div>
        </div>
      </div>

      {/* Stage Indicators */}
      <div className="space-y-4">
        {stages.map((stage, index) => {
          const isActive = index === currentStageIndex
          const isComplete = index < currentStageIndex
          const isPending = index > currentStageIndex

          return (
            <div
              key={stage.id}
              className={`
                flex items-center p-4 border-l-4 transition-colors
                ${isActive ? 'border-blue-700 bg-blue-50' : ''}
                ${isComplete ? 'border-green-700 bg-green-50' : ''}
                ${isPending ? 'border-slate-300 bg-slate-50' : ''}
              `}
            >
              <stage.icon className="w-6 h-6 mr-4 text-slate-600" aria-hidden="true" />
              <div className="flex-1">
                <p className="font-bold text-gray-900 text-lg">{stage.label}</p>
                {isActive && (
                  <p className="text-sm text-gray-700 mt-1 font-medium">{status.current_step}</p>
                )}
              </div>
              {isComplete && (
                <CheckCircle className="w-8 h-8 text-green-600" />
              )}
              {isActive && (
                <Loader2 className="w-8 h-8 text-indigo-600 animate-spin" />
              )}
            </div>
          )
        })}
      </div>

      {/* Footer Info */}
      <div className="mt-10 p-5 bg-blue-50 border-l-4 border-blue-700">
        <p className="text-sm text-slate-700 leading-relaxed">
          <strong className="text-slate-900">Automated assessment services:</strong> Four specialized analysis services are evaluating evidence,
          mapping controls to NIST 800-53, generating OSCAL artifacts, and creating actionable remediation plans.
        </p>
      </div>
    </div>
  )
}

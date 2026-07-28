'use client'

import { useState } from 'react'
import Image from 'next/image'
import { FileText, Shield, Sparkles, Zap, Target, Brain } from 'lucide-react'
import FileUpload from '@/components/FileUpload'
import ProcessingStatus from '@/components/ProcessingStatus'
import ResultsDashboard from '@/components/ResultsDashboard'
import ScopeSelector from '@/components/ScopeSelectorNew'
import LogoutButton from '@/components/LogoutButton'

const API_URL = process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000'

interface AssessmentScope {
  baseline: string
  control_families: string[]
  mode: string
  predefined_scope?: string
}

interface ProcessingEstimate {
  control_count: number
  estimated_tokens: number
  estimated_minutes: number
  estimated_cost_usd: number
}

/**
 * Top-level app page: drives the scope -> upload -> processing -> results
 * wizard, holding the shared session/assessment state and rendering the
 * matching child component for the current `stage`.
 */
export default function Home() {
  // Session identifiers returned by /api/analyze once upload starts
  const [sessionId, setSessionId] = useState<string | null>(null)
  const [sessionToken, setSessionToken] = useState<string | null>(null)
  // Simple 4-stage wizard: choose scope -> upload evidence -> watch progress -> view results
  const [stage, setStage] = useState<'scope' | 'upload' | 'processing' | 'results'>('scope')
  const [results, setResults] = useState<any>(null)
  const [assessmentScope, setAssessmentScope] = useState<AssessmentScope | null>(null)
  const [processingEstimate, setProcessingEstimate] = useState<ProcessingEstimate | null>(null)

  const handleScopeChange = (scope: AssessmentScope, estimate: ProcessingEstimate | null) => {
    setAssessmentScope(scope)
    setProcessingEstimate(estimate)
  }

  const handleScopeConfirmed = () => {
    setStage('upload')
  }

  const handleUploadComplete = (id: string, token: string) => {
    setSessionId(id)
    setSessionToken(token)
    setStage('processing')
  }

  const handleProcessingComplete = (analysisResults: any) => {
    setResults(analysisResults)
    setStage('results')
  }

  const handleReset = () => {
    setSessionId(null)
    setSessionToken(null)
    setStage('scope')
    setResults(null)
    setAssessmentScope(null)
    setProcessingEstimate(null)
  }

  return (
    <>
      <a href="#main-content" className="skip-link">Skip to main content</a>
      <main id="main-content" tabIndex={-1} className="federal-app min-h-screen w-full flex flex-col">

      {/* Header */}
      <header className="federal-header relative w-full border-b">
        <div className="w-full max-w-[1400px] mx-auto px-4 sm:px-12 lg:px-16 py-6">
          <div className="flex flex-col items-start gap-4 sm:flex-row sm:items-center sm:justify-between">
            <div className="flex min-w-0 items-center gap-3 sm:gap-4">
              <div className="trace-header-mark">
                <Image
                  src="/brand/trace-mark.png"
                  alt=""
                  width={388}
                  height={388}
                  priority
                  className="h-full w-full object-contain"
                />
              </div>
              <div className="min-w-0">
                <h1 className="text-2xl font-bold leading-none text-white sm:text-3xl">TRACE</h1>
                <p className="mt-1 max-w-[22rem] text-xs font-medium leading-snug text-slate-300 sm:text-sm">
                  Traceable Risk, Artifact &amp; Control Evaluation
                </p>
              </div>
            </div>
            <div className="flex items-center gap-2">
              <div className="federal-program-mark hidden items-center gap-2 border px-4 py-2.5 sm:flex sm:gap-3 sm:px-5">
                <Sparkles className="w-5 h-5" />
                <span className="text-sm font-medium">AI-assisted assessment</span>
                <span className="text-sm font-bold">Google Gemini</span>
              </div>
              <LogoutButton />
            </div>
          </div>
        </div>
      </header>

      {/* Progress Stepper */}
      <nav className="federal-progress relative w-full border-b" aria-label="Assessment progress">
        <div className="w-full max-w-[1400px] mx-auto px-4 sm:px-12 lg:px-16 py-6">
          <ol className="flex items-center justify-between">
            {[
              { key: 'scope', label: 'Define Scope', icon: Target, desc: 'Select assessment parameters' },
              { key: 'upload', label: 'Upload SSP', icon: FileText, desc: 'Provide compliance document' },
              { key: 'processing', label: 'AI Analysis', icon: Brain, desc: 'Automated validation' },
              { key: 'results', label: 'Results', icon: Shield, desc: 'Review findings' }
            ].map((step, index, arr) => {
              const isComplete = ['scope', 'upload', 'processing', 'results'].indexOf(stage) > index
              const isCurrent = ['scope', 'upload', 'processing', 'results'].indexOf(stage) === index
              
              return (
                <li key={step.key} className="flex items-center flex-1" aria-current={isCurrent ? 'step' : undefined}>
                  <div className="flex flex-col items-center flex-1">
                    <div className={`relative flex items-center justify-center w-10 h-10 sm:w-12 sm:h-12 rounded-xl shadow-lg transition-all duration-300 ${
                      isComplete ? 'bg-gradient-to-br from-green-600 to-emerald-600 shadow-green-500/50' :
                      isCurrent ? 'bg-gradient-to-br from-blue-600 to-cyan-600 shadow-blue-500/50 ring-4 ring-blue-500/20' :
                      'bg-slate-800 border-2 border-slate-700'
                    }`}>
                      <step.icon className={`w-6 h-6 ${
                        isComplete || isCurrent ? 'text-white' : 'text-slate-500'
                      }`} />
                    </div>
                    <div className="mt-3 text-center">
                      <div className={`text-xs sm:text-sm font-semibold ${
                        isCurrent ? 'text-white' : isComplete ? 'text-green-700' : 'text-slate-300'
                      }`}>{step.label}</div>
                      <div className="hidden text-xs text-slate-400 mt-0.5 sm:block">{step.desc}</div>
                    </div>
                  </div>
                  {index < arr.length - 1 && (
                    <div className={`flex-1 h-0.5 -mt-12 mx-2 transition-all duration-300 ${
                      isComplete ? 'bg-gradient-to-r from-green-600 to-emerald-600' : 'bg-slate-800'
                    }`}></div>
                  )}
                </li>
              )
            })}
          </ol>
        </div>
      </nav>

      {/* Main Content */}
      <div className="relative w-full max-w-[1400px] mx-auto px-4 sm:px-12 lg:px-16 py-10 flex-1">
        {/* Hero Banner */}
        <div className="federal-intro mb-8 p-6 sm:p-8 border-l-4">
          <div className="flex flex-col items-start gap-5 sm:flex-row sm:gap-6">
            <div>
              <div className="federal-intro-icon h-16 w-16 border p-1.5">
                <Image
                  src="/brand/trace-mark.png"
                  alt=""
                  width={388}
                  height={388}
                  className="h-full w-full object-contain"
                />
              </div>
            </div>
            <div className="flex-1">
              <div className="federal-eyebrow mb-2">NIST SP 800-53 REV. 5</div>
              <h2 className="text-2xl font-bold text-white mb-3">Security Control Assessment Workspace</h2>
              <p className="text-slate-300 text-base leading-relaxed">
                Define the assessment scope, submit supporting evidence, evaluate control implementation, and produce traceable OSCAL-aligned findings for review.
              </p>
            </div>
          </div>
        </div>

        {/* Stage: Scope Configuration */}
        {stage === 'scope' && (
          <div className="space-y-6">
            <ScopeSelector 
              onScopeChange={handleScopeChange}
              apiBaseUrl={API_URL}
            />
            <div className="flex justify-end">
              <button
                onClick={handleScopeConfirmed}
                disabled={!processingEstimate}
                className="px-6 py-3 bg-blue-600 hover:bg-blue-700 disabled:bg-slate-700 disabled:cursor-not-allowed text-white font-semibold rounded-lg transition-colors flex items-center gap-2"
              >
                Continue to File Upload
                <Zap className="w-4 h-4" />
              </button>
            </div>
          </div>
        )}

        {/* Stage: Upload */}
        {stage === 'upload' && (
          <div className="space-y-8">
            {/* Scope Summary */}
            {assessmentScope && processingEstimate && (
              <div className="bg-blue-50 border-l-4 border-blue-700 p-6">
                <h3 className="text-lg font-semibold text-slate-900 mb-3">Assessment Scope Configured</h3>
                <div className="grid grid-cols-2 md:grid-cols-4 gap-4 text-sm">
                  <div>
                    <span className="text-slate-700">Baseline:</span>
                    <span className="ml-2 text-slate-900 font-medium capitalize">{assessmentScope.baseline}</span>
                  </div>
                  <div>
                    <span className="text-slate-700">Mode:</span>
                    <span className="ml-2 text-slate-900 font-medium capitalize">{assessmentScope.mode}</span>
                  </div>
                  <div>
                    <span className="text-slate-700">Controls:</span>
                    <span className="ml-2 text-slate-900 font-medium">{processingEstimate.control_count}</span>
                  </div>
                  <div>
                    <span className="text-slate-700">Est. Time:</span>
                    <span className="ml-2 text-slate-900 font-medium">
                      {processingEstimate.estimated_minutes < 1 ? '<1 min' : `${Math.ceil(processingEstimate.estimated_minutes)} min`}
                    </span>
                  </div>
                </div>
                <button
                  onClick={() => setStage('scope')}
                  className="mt-4 text-sm text-blue-800 hover:text-blue-900 underline"
                >
                  Change scope configuration
                </button>
              </div>
            )}

            <div className="bg-white border border-slate-300 p-6 sm:p-8 shadow-sm">
              <div className="flex items-center justify-between mb-6">
                <div>
                  <h2 className="text-xl font-semibold text-slate-900 mb-2">
                    Upload Evidence Artifacts
                  </h2>
                  <p className="text-slate-600 text-sm">
                    Submit security documentation, screenshots, network diagrams, and configuration files for analysis
                  </p>
                </div>
              </div>
              <div className="mb-5 p-4 bg-slate-50 border border-slate-300">
                <p className="text-xs text-slate-700">
                  <span className="font-semibold text-slate-900">Supported formats:</span> PDF, DOCX, JSON, YAML, TXT, Markdown &nbsp;•&nbsp; <span className="font-semibold text-slate-900">Limits:</span> 50MB per file, 100MB combined
                </p>
              </div>
              <FileUpload 
                onUploadComplete={handleUploadComplete} 
                assessmentScope={assessmentScope}
              />
            </div>

            {/* Features */}
            <div className="grid grid-cols-1 md:grid-cols-3 gap-5">
              <div className="bg-white border border-slate-300 p-6 shadow-sm">
                <div className="bg-blue-600/10 w-12 h-12 rounded-lg flex items-center justify-center mb-4 border border-blue-600/20">
                  <Brain className="w-6 h-6 text-blue-400" />
                </div>
                <h3 className="text-base font-semibold text-slate-900 mb-2">Multimodal AI Analysis</h3>
                <p className="text-slate-600 text-sm leading-relaxed">
                  Advanced AI processes text, images, and diagrams for comprehensive compliance assessment
                </p>
              </div>
              <div className="bg-white border border-slate-300 p-6 shadow-sm">
                <div className="bg-cyan-600/10 w-12 h-12 rounded-lg flex items-center justify-center mb-4 border border-cyan-600/20">
                  <Target className="w-6 h-6 text-cyan-400" />
                </div>
                <h3 className="text-base font-semibold text-slate-900 mb-2">NIST 800-53 Mapping</h3>
                <p className="text-slate-600 text-sm leading-relaxed">
                  Automated control mapping with intelligent gap analysis and risk prioritization
                </p>
              </div>
              <div className="bg-white border border-slate-300 p-6 shadow-sm">
                <div className="bg-emerald-600/10 w-12 h-12 rounded-lg flex items-center justify-center mb-4 border border-emerald-600/20">
                  <FileText className="w-6 h-6 text-emerald-400" />
                </div>
                <h3 className="text-base font-semibold text-slate-900 mb-2">OSCAL Generation</h3>
                <p className="text-slate-600 text-sm leading-relaxed">
                  Generate compliant SSP components and POA&M entries with full evidence traceability
                </p>
              </div>
            </div>
          </div>
        )}

        {/* Stage: Processing */}
        {stage === 'processing' && sessionId && sessionToken && (
          <ProcessingStatus 
            sessionId={sessionId}
            sessionToken={sessionToken}
            onComplete={handleProcessingComplete}
          />
        )}

        {/* Stage: Results */}
        {stage === 'results' && results && (
          <ResultsDashboard 
            results={results} 
            sessionId={sessionId!}
            sessionToken={sessionToken!}
            onReset={handleReset}
          />
        )}
      </div>

      <footer className="trace-footer w-full border-t px-4 py-5 sm:px-12 lg:px-16">
        <Image
          src="/brand/trace-lockup.png"
          alt="TRACE - Traceable Risk, Artifact & Control Evaluation"
          width={1134}
          height={253}
          className="h-auto w-full max-w-[18rem]"
        />
      </footer>
      </main>
    </>
  )
}

'use client'

import { useCallback, useState } from 'react'
import { useDropzone } from 'react-dropzone'
import { Upload, File, X, Loader2, AlertCircle } from 'lucide-react'
import axios from 'axios'

const API_URL = process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000'

interface AssessmentScope {
  baseline: string
  control_families: string[]
  mode: string
  predefined_scope?: string
}

interface FileUploadProps {
  onUploadComplete: (sessionId: string, sessionToken: string) => void
  assessmentScope?: AssessmentScope | null
}

/**
 * Drag-and-drop / click-to-browse file picker for evidence documents.
 * Stages selected files locally, then POSTs them (with the optional
 * assessment scope) to /api/analyze on submit, handing the resulting
 * session id/token back to the parent via `onUploadComplete`.
 */
export default function FileUpload({ onUploadComplete, assessmentScope }: FileUploadProps) {
  // Files staged for upload (before the user clicks "Analyze")
  const [files, setFiles] = useState<File[]>([])
  const [uploading, setUploading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [analysisKey, setAnalysisKey] = useState('')

  const onDrop = useCallback((acceptedFiles: File[]) => {
    setFiles(prev => [...prev, ...acceptedFiles])
    setError(null)
  }, [])

  const { getRootProps, getInputProps, isDragActive } = useDropzone({
    onDrop,
    accept: {
      'application/pdf': ['.pdf'],
      'application/vnd.openxmlformats-officedocument.wordprocessingml.document': ['.docx'],
      'application/json': ['.json'],
      'text/yaml': ['.yaml', '.yml'],
      'text/plain': ['.txt'],
      'text/markdown': ['.md']
    },
    maxSize: 50 * 1024 * 1024 // 50MB
  })

  const removeFile = (index: number) => {
    setFiles(prev => prev.filter((_, i) => i !== index))
  }

  const handleUpload = async () => {
    // Submit the staged files (plus optional assessment scope) to the backend
    // /api/analyze endpoint, kicking off the async 5-agent pipeline. On success
    // the caller navigates to the processing/status view using the returned
    // session_id + session_token.
    if (files.length === 0) {
      setError('Please select at least one file')
      return
    }

    setUploading(true)
    setError(null)

    // Artificial delay for e2e test reliability (500ms)
    await new Promise(resolve => setTimeout(resolve, 500))

    try {
      const formData = new FormData()
      files.forEach(file => {
        formData.append('files', file)
      })

      // Add assessment scope if provided
      if (assessmentScope) {
        formData.append('scope_json', JSON.stringify(assessmentScope))
      }

      const response = await axios.post(`${API_URL}/api/analyze`, formData, {
        headers: {
          'Content-Type': 'multipart/form-data',
          'X-Analysis-Key': analysisKey
        }
      })

      onUploadComplete(response.data.session_id, response.data.session_token)
    } catch (err: any) {
      setError(err.response?.data?.detail || 'Upload failed. Please try again.')
      setUploading(false)
    }
  }

  return (
    <div className="federal-upload space-y-6">
      {/* Dropzone */}
      <div
        {...getRootProps()}
        className={`
          border-2 border-dashed p-8 sm:p-12 text-center cursor-pointer
          transition-colors
          ${isDragActive 
            ? 'border-blue-700 bg-blue-50'
            : 'border-slate-400 hover:border-blue-700 bg-slate-50 hover:bg-blue-50'
          }
        `}
      >
        <input {...getInputProps({ 'aria-label': 'Upload evidence files' })} />
        <div className="inline-flex mb-5 p-3 bg-white border border-slate-300">
          <Upload className="w-9 h-9 text-blue-800" />
        </div>
        <p className="text-xl font-bold text-slate-900 mb-2">
          {isDragActive ? 'Drop evidence files here' : 'Upload evidence files'}
        </p>
        <p className="text-base text-slate-600 mb-5">
          Drag and drop files or select files from your device
        </p>
        <div className="inline-flex items-center px-4 py-2 bg-white border border-slate-300">
          <span className="text-sm font-semibold text-slate-700">
            PDF, DOCX, JSON, YAML, TXT, or Markdown
          </span>
        </div>
        <p className="mt-4 text-sm text-slate-600">Maximum 50 MB per file, 100 MB combined</p>
      </div>

      {/* File List */}
      {files.length > 0 && (
        <div className="bg-slate-900/50 backdrop-blur-sm rounded-xl border border-slate-800 p-6">
          <h3 className="text-sm font-semibold text-white mb-4 flex items-center">
            <span className="bg-blue-600 text-white w-6 h-6 rounded flex items-center justify-center mr-3 text-xs font-bold">
              {files.length}
            </span>
            Selected Files
          </h3>
          <div className="space-y-3">
            {files.map((file, index) => (
              <div
                key={index}
                className="flex items-center justify-between p-4 bg-slate-800/50 rounded-lg border border-slate-700/50 hover:border-slate-600 transition-all"
              >
                <div className="flex items-center space-x-3 flex-1">
                  <div className="bg-blue-600/10 p-2 rounded border border-blue-600/20">
                    <File className="w-5 h-5 text-blue-400" />
                  </div>
                  <div className="flex-1 min-w-0">
                    <p className="text-sm font-medium text-white truncate">{file.name}</p>
                    <p className="text-xs text-slate-400 mt-0.5">
                      {(file.size / 1024 / 1024).toFixed(2)} MB
                    </p>
                  </div>
                </div>
                <button
                  onClick={() => removeFile(index)}
                  disabled={uploading}
                  aria-label={`Remove ${file.name}`}
                  className="flex h-11 w-11 items-center justify-center hover:bg-red-500/10 rounded transition-colors disabled:opacity-50 group"
                >
                  <X className="w-4 h-4 text-slate-400 group-hover:text-red-400" />
                </button>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Error Message */}
      {error && (
        <div role="alert" className="bg-red-50 border-2 border-red-200 rounded-xl p-5 shadow-lg">
          <div className="flex items-start">
            <div className="bg-red-100 p-2 rounded-lg mr-3">
              <AlertCircle className="w-5 h-5 text-red-600" />
            </div>
            <p className="text-sm font-medium text-red-900 flex-1">{error}</p>
          </div>
        </div>
      )}

      <div>
        <label htmlFor="analysis-key" className="mb-2 block text-sm font-semibold text-slate-800">
          Analysis access key
        </label>
        <input
          id="analysis-key"
          type="password"
          value={analysisKey}
          onChange={(event) => setAnalysisKey(event.target.value)}
          autoComplete="off"
          className="w-full border border-slate-400 bg-white px-4 py-3 text-slate-950 focus:border-blue-700 focus:outline-none focus:ring-2 focus:ring-blue-200"
        />
      </div>

      {/* Upload Button */}
      <button
        onClick={handleUpload}
        disabled={files.length === 0 || uploading}
        className="
          w-full bg-blue-700 hover:bg-blue-800
          text-white font-bold text-base py-4 px-8
          disabled:bg-slate-400 disabled:cursor-not-allowed
          transition-colors
          flex items-center justify-center space-x-3
        "
      >
        {uploading ? (
          <>
            <Loader2 className="w-5 h-5 animate-spin" />
            <span>Uploading and processing</span>
          </>
        ) : (
          <>
            <Upload className="w-5 h-5" />
            <span>Analyze {files.length} document{files.length !== 1 ? 's' : ''}</span>
          </>
        )}
      </button>
    </div>
  )
}

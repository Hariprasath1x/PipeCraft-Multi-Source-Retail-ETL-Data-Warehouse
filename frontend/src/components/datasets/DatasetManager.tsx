import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, CheckCircle2, FileSpreadsheet, Upload } from 'lucide-react'
import { useState, type ChangeEvent } from 'react'
import { ApiClientError, datasetsApi } from '../../api/client'
import { useAuth } from '../../context/AuthContext'
import type { Dataset, DatasetType } from '../../types/api'
import { EmptyState, ErrorState, LoadingState } from '../ui/StateViews'

const DATASET_TYPES: { value: DatasetType; label: string }[] = [
  { value: 'products', label: 'Products CSV' },
  { value: 'customers', label: 'Customers CSV' },
  { value: 'orders', label: 'Orders CSV' },
]

export function DatasetManager({ projectId }: { projectId: number }) {
  const { isPreviewMode } = useAuth()
  const queryClient = useQueryClient()
  const [selectedType, setSelectedType] = useState<DatasetType>('customers')
  const [uploadError, setUploadError] = useState<string | null>(null)
  const [activeDatasetId, setActiveDatasetId] = useState<number | null>(null)
  const [mappingDraft, setMappingDraft] = useState<Record<string, string>>({})
  const [mappingMessage, setMappingMessage] = useState<string | null>(null)

  const { data: datasets, isLoading, isError, error } = useQuery({
    queryKey: ['datasets', projectId, isPreviewMode],
    queryFn: async () => {
      if (isPreviewMode) {
        return [] as Dataset[]
      }
      return datasetsApi.list(projectId)
    },
    retry: false,
  })

  const { data: preview, isLoading: previewLoading } = useQuery({
    queryKey: ['dataset-preview', projectId, activeDatasetId],
    queryFn: () => datasetsApi.preview(projectId, activeDatasetId!),
    enabled: activeDatasetId !== null && !isPreviewMode,
  })

  const uploadMutation = useMutation({
    mutationFn: async (file: File) => {
      const target = await datasetsApi.createUploadUrl(projectId, {
        dataset_type: selectedType,
        filename: file.name,
        file_size_bytes: file.size,
      })
      await datasetsApi.uploadFile(target.upload_url, file)
      return datasetsApi.confirmUpload(projectId, {
        upload_token: target.upload_token,
        dataset_type: selectedType,
        original_filename: file.name,
      })
    },
    onSuccess: (created) => {
      setUploadError(null)
      setActiveDatasetId(created.dataset_id)
      void queryClient.invalidateQueries({ queryKey: ['datasets', projectId] })
    },
    onError: (err) => {
      setUploadError(err instanceof ApiClientError ? err.detail : 'Failed to upload CSV.')
    },
  })

  const mappingMutation = useMutation({
    mutationFn: () => datasetsApi.saveMapping(projectId, activeDatasetId!, mappingDraft),
    onSuccess: (res) => {
      if (res.missing_required_fields.length > 0) {
        setMappingMessage(
          `Missing required fields: ${res.missing_required_fields.join(', ')}`,
        )
      } else {
        setMappingMessage('Column mapping saved and validated.')
      }
      void queryClient.invalidateQueries({ queryKey: ['datasets', projectId] })
      void queryClient.invalidateQueries({ queryKey: ['dataset-preview', projectId, activeDatasetId] })
    },
    onError: (err) => {
      setMappingMessage(err instanceof ApiClientError ? err.detail : 'Mapping validation failed.')
    },
  })

  const handleFileChange = (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    if (!file) return
    setUploadError(null)
    void uploadMutation.mutateAsync(file)
  }

  const openPreview = (ds: Dataset) => {
    setActiveDatasetId(ds.dataset_id)
    setMappingDraft(ds.column_mapping)
    setMappingMessage(null)
  }

  if (isPreviewMode) {
    return (
      <EmptyState
        title="Datasets — Backend API Required"
        description="Sign in against the FastAPI backend to upload CSVs, inspect schemas, and save column mappings."
      />
    )
  }

  return (
    <div className="space-y-6">
      <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div>
            <h2 className="text-sm font-semibold text-white">Upload Retail CSV Dataset</h2>
            <p className="text-xs text-slate-400">
              Select a dataset type and upload a UTF-8 or Latin-1 CSV file (max 10 MB).
            </p>
          </div>
          <select
            aria-label="Dataset type"
            value={selectedType}
            onChange={(e) => setSelectedType(e.target.value as DatasetType)}
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-white"
          >
            {DATASET_TYPES.map((t) => (
              <option key={t.value} value={t.value}>
                {t.label}
              </option>
            ))}
          </select>
        </div>

        <label className="flex cursor-pointer flex-col items-center justify-center rounded-xl border border-dashed border-slate-700 bg-slate-950/60 p-6 hover:border-sky-500/60 transition-colors">
          <Upload className="h-6 w-6 text-sky-400" />
          <span className="mt-2 text-xs font-medium text-slate-200">
            {uploadMutation.isPending ? 'Uploading and inspecting CSV...' : 'Choose CSV file to upload'}
          </span>
          <input
            type="file"
            accept=".csv,text/csv"
            onChange={handleFileChange}
            disabled={uploadMutation.isPending}
            className="hidden"
          />
        </label>

        {uploadError && <ErrorState title="Upload failed" message={uploadError} />}
      </div>

      {isLoading && <LoadingState label="Loading project datasets..." />}
      {isError && (
        <ErrorState
          message={error instanceof Error ? error.message : 'Unable to load datasets.'}
        />
      )}

      {datasets && datasets.length > 0 && (
        <div className="space-y-3">
          <h3 className="text-sm font-semibold text-white">Uploaded Datasets</h3>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {datasets.map((ds) => (
              <button
                key={ds.dataset_id}
                type="button"
                onClick={() => openPreview(ds)}
                className={`rounded-xl border p-4 text-left transition-colors ${
                  activeDatasetId === ds.dataset_id
                    ? 'border-sky-500 bg-sky-500/10'
                    : 'border-slate-800 bg-slate-900/60 hover:border-slate-700'
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="inline-flex items-center gap-1.5 text-xs font-semibold uppercase text-sky-300">
                    <FileSpreadsheet className="h-4 w-4" />
                    {ds.dataset_type}
                  </span>
                  <span className="rounded bg-slate-800 px-2 py-0.5 text-[11px] capitalize text-slate-300">
                    {ds.status}
                  </span>
                </div>
                <p className="mt-2 truncate text-sm font-medium text-white">
                  {ds.original_filename}
                </p>
                <p className="mt-1 text-xs text-slate-400">
                  {ds.row_count} rows • {ds.detected_columns.length} columns
                </p>
              </button>
            ))}
          </div>
        </div>
      )}

      {activeDatasetId !== null && (
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5 space-y-5">
          {previewLoading || !preview ? (
            <LoadingState label="Loading dataset preview..." />
          ) : (
            <>
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <h3 className="text-base font-semibold text-white">
                    {preview.original_filename} ({preview.total_row_count} rows)
                  </h3>
                  <p className="text-xs text-slate-400">
                    Map uploaded CSV columns to the canonical PipeCraft {preview.dataset_type} contract.
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => setMappingDraft(preview.suggested_mapping)}
                  className="rounded-lg border border-slate-700 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800"
                >
                  Apply Suggested Mapping
                </button>
              </div>

              {preview.duplicate_columns.length > 0 && (
                <div className="flex items-center gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-200">
                  <AlertTriangle className="h-4 w-4 shrink-0 text-amber-400" />
                  <span>
                    Duplicate columns detected: {preview.duplicate_columns.join(', ')}
                  </span>
                </div>
              )}

              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                {preview.canonical_fields.map((field) => (
                  <div key={field.field_name} className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
                    <div className="flex items-center justify-between">
                      <span className="font-mono text-xs font-semibold text-slate-200">
                        {field.field_name}
                      </span>
                      <span
                        className={`text-[10px] font-medium ${
                          field.required ? 'text-rose-300' : 'text-slate-400'
                        }`}
                      >
                        {field.required ? 'Required' : 'Optional'} ({field.expected_type})
                      </span>
                    </div>
                    <select
                      aria-label={`Map ${field.field_name}`}
                      value={mappingDraft[field.field_name] ?? ''}
                      onChange={(e) =>
                        setMappingDraft((prev) => {
                          const next = { ...prev }
                          if (e.target.value) {
                            next[field.field_name] = e.target.value
                          } else {
                            delete next[field.field_name]
                          }
                          return next
                        })
                      }
                      className="mt-2 w-full rounded border border-slate-700 bg-slate-900 px-2 py-1.5 text-xs text-white"
                    >
                      <option value="">-- Unmapped --</option>
                      {preview.detected_columns.map((col) => (
                        <option key={col.name} value={col.name}>
                          {col.name} ({col.detected_type}, {col.empty_count} empty)
                        </option>
                      ))}
                    </select>
                  </div>
                ))}
              </div>

              {mappingMessage && (
                <div className="flex items-center gap-2 rounded-lg border border-sky-500/30 bg-sky-500/10 p-3 text-xs text-sky-200">
                  <CheckCircle2 className="h-4 w-4 shrink-0 text-sky-400" />
                  <span>{mappingMessage}</span>
                </div>
              )}

              <div className="flex justify-end">
                <button
                  type="button"
                  onClick={() => void mappingMutation.mutateAsync()}
                  disabled={mappingMutation.isPending}
                  className="rounded-lg bg-sky-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-sky-400 disabled:opacity-50"
                >
                  {mappingMutation.isPending ? 'Saving...' : 'Save Column Mapping'}
                </button>
              </div>
            </>
          )}
        </div>
      )}
    </div>
  )
}

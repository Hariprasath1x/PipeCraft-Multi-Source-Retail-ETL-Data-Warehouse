import { zodResolver } from '@hookform/resolvers/zod'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { FolderPlus, Trash2 } from 'lucide-react'
import { useState } from 'react'
import { useForm } from 'react-hook-form'
import { Link } from 'react-router-dom'
import { z } from 'zod'
import { ApiClientError, projectsApi } from '../api/client'
import { DEV_PREVIEW_PROJECTS } from '../api/fixtures'
import { DataTable, type DataTableColumn } from '../components/ui/DataTable'
import { ErrorState, PreviewNoticeBanner } from '../components/ui/StateViews'
import { StatusBadge } from '../components/ui/StatusBadge'
import { useAuth } from '../context/AuthContext'
import type { Project } from '../types/api'

const createProjectSchema = z.object({
  name: z.string().min(3, 'Project name must be at least 3 characters').max(100),
  description: z.string().max(300).optional(),
})

type CreateProjectValues = z.infer<typeof createProjectSchema>

export function ProjectsPage() {
  const { isPreviewMode } = useAuth()
  const queryClient = useQueryClient()
  const [showCreate, setShowCreate] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)

  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: ['projects', isPreviewMode],
    queryFn: async () => {
      if (isPreviewMode) {
        return DEV_PREVIEW_PROJECTS
      }
      return projectsApi.list()
    },
    retry: false,
  })

  const createMutation = useMutation({
    mutationFn: async (values: CreateProjectValues) => {
      if (isPreviewMode) {
        const next: Project = {
          project_id: Date.now(),
          workspace_id: 1,
          name: values.name,
          description: values.description || null,
          dataset_count: 0,
          last_run_status: null,
          last_run_at: null,
          created_at: new Date().toISOString(),
        }
        return next
      }
      return projectsApi.create(values)
    },
    onSuccess: (created) => {
      setShowCreate(false)
      reset()
      if (isPreviewMode) {
        queryClient.setQueryData<Project[]>(['projects', true], (old = DEV_PREVIEW_PROJECTS) => [
          created,
          ...old,
        ])
      } else {
        void queryClient.invalidateQueries({ queryKey: ['projects'] })
      }
    },
    onError: (err) => {
      setActionError(err instanceof ApiClientError ? err.detail : 'Failed to create project.')
    },
  })

  const deleteMutation = useMutation({
    mutationFn: async (projectId: number) => {
      if (isPreviewMode) {
        return projectId
      }
      await projectsApi.remove(projectId)
      return projectId
    },
    onSuccess: (deletedId) => {
      if (isPreviewMode) {
        queryClient.setQueryData<Project[]>(['projects', true], (old = DEV_PREVIEW_PROJECTS) =>
          old.filter((p) => p.project_id !== deletedId),
        )
      } else {
        void queryClient.invalidateQueries({ queryKey: ['projects'] })
      }
    },
    onError: (err) => {
      setActionError(err instanceof ApiClientError ? err.detail : 'Failed to delete project.')
    },
  })

  const {
    register,
    handleSubmit,
    reset,
    formState: { errors, isSubmitting },
  } = useForm<CreateProjectValues>({
    resolver: zodResolver(createProjectSchema),
  })

  const handleDelete = (project: Project) => {
    if (window.confirm(`Delete project "${project.name}"? This action cannot be undone.`)) {
      void deleteMutation.mutateAsync(project.project_id)
    }
  }

  const columns: DataTableColumn<Project>[] = [
    {
      key: 'name',
      header: 'Project Name',
      render: (p) => (
        <Link to={`/projects/${p.project_id}`} className="font-medium text-sky-400 hover:text-sky-300">
          {p.name}
        </Link>
      ),
    },
    {
      key: 'description',
      header: 'Description',
      render: (p) => (
        <span className="max-w-xs truncate block text-slate-400">{p.description ?? '—'}</span>
      ),
    },
    {
      key: 'datasets',
      header: 'Datasets',
      render: (p) => <span className="text-slate-300">{p.dataset_count}</span>,
    },
    {
      key: 'status',
      header: 'Last Run',
      render: (p) => <StatusBadge status={p.last_run_status} />,
    },
    {
      key: 'actions',
      header: '',
      className: 'text-right',
      render: (p) => (
        <button
          type="button"
          aria-label={`Delete ${p.name}`}
          onClick={() => handleDelete(p)}
          className="rounded p-1.5 text-slate-400 hover:bg-rose-500/15 hover:text-rose-300"
        >
          <Trash2 className="h-4 w-4" />
        </button>
      ),
    },
  ]

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold text-white">Retail ETL Projects</h1>
          <p className="mt-1 text-sm text-slate-400">
            Organize uploaded datasets, column mappings, and warehouse loads per project.
          </p>
        </div>
        <button
          type="button"
          onClick={() => setShowCreate((prev) => !prev)}
          className="inline-flex items-center gap-2 rounded-lg bg-sky-500 px-4 py-2 text-sm font-semibold text-slate-950 hover:bg-sky-400 transition-colors"
        >
          <FolderPlus className="h-4 w-4" />
          <span>New Project</span>
        </button>
      </div>

      {isPreviewMode && (
        <PreviewNoticeBanner detail="Preview Mode: Creating or deleting projects updates local browser state only until Phase 2 backend APIs are connected." />
      )}

      {actionError && <ErrorState message={actionError} />}

      {showCreate && (
        <form
          onSubmit={handleSubmit((vals) => createMutation.mutateAsync(vals))}
          className="rounded-xl border border-slate-800 bg-slate-900/80 p-5 space-y-4"
        >
          <h2 className="text-sm font-semibold text-white">Create Retail ETL Project</h2>
          <div className="grid gap-4 sm:grid-cols-2">
            <div>
              <label htmlFor="project-name" className="block text-xs font-medium text-slate-300">
                Project Name
              </label>
              <input
                id="project-name"
                type="text"
                {...register('name')}
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white focus:border-sky-500 focus:outline-none"
                placeholder="e.g. Q1 Omnichannel Retail ETL"
              />
              {errors.name && <p className="mt-1 text-xs text-rose-400">{errors.name.message}</p>}
            </div>
            <div>
              <label htmlFor="project-desc" className="block text-xs font-medium text-slate-300">
                Description (optional)
              </label>
              <input
                id="project-desc"
                type="text"
                {...register('description')}
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white focus:border-sky-500 focus:outline-none"
                placeholder="Products, customers, and order line items"
              />
            </div>
          </div>
          <div className="flex items-center justify-end gap-2">
            <button
              type="button"
              onClick={() => setShowCreate(false)}
              className="rounded-lg border border-slate-700 px-3 py-1.5 text-xs font-medium text-slate-300 hover:bg-slate-800"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={isSubmitting || createMutation.isPending}
              className="rounded-lg bg-sky-500 px-4 py-1.5 text-xs font-semibold text-slate-950 hover:bg-sky-400 disabled:opacity-50"
            >
              Create Project
            </button>
          </div>
        </form>
      )}

      {isError && !isPreviewMode ? (
        <ErrorState
          message={error instanceof Error ? error.message : 'Unable to load projects.'}
          onRetry={() => void refetch()}
        />
      ) : (
        <DataTable
          columns={columns}
          rows={data ?? []}
          getRowKey={(p) => p.project_id}
          isLoading={isLoading}
          emptyTitle="No projects created yet"
          emptyDescription="Create your first retail ETL project to upload datasets and run pipelines."
        />
      )}
    </div>
  )
}

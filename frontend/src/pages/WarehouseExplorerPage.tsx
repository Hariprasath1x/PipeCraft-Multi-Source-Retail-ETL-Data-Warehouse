import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { Database, FolderKanban } from 'lucide-react'
import { projectsApi } from '../api/client'
import { WarehouseExplorerPanel } from '../components/warehouse/WarehouseExplorerPanel'

export function WarehouseExplorerPage() {
  const [selectedProjectId, setSelectedProjectId] = useState<number | null>(null)

  const {
    data: projects,
    isLoading,
    isError,
    error,
    refetch,
  } = useQuery({
    queryKey: ['projects'],
    queryFn: () => projectsApi.list(),
  })

  useEffect(() => {
    if (projects && projects.length > 0 && selectedProjectId === null) {
      setSelectedProjectId(projects[0].project_id)
    }
  }, [projects, selectedProjectId])

  const activeProject =
    projects?.find((p) => p.project_id === selectedProjectId) ?? projects?.[0] ?? null

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-white">Warehouse Explorer</h1>
        <p className="mt-1 text-sm text-slate-400">
          Browse persisted dimension and fact tables across your projects.
        </p>
      </div>

      {isLoading ? (
        <div className="rounded-xl border border-[var(--border-default)] bg-[var(--bg-surface)] p-6 text-sm text-[var(--text-muted)]">
          Loading projects...
        </div>
      ) : isError ? (
        <div className="rounded-xl border border-rose-200 bg-rose-50 p-6 text-sm text-rose-700">
          <p className="font-medium">Failed to load projects</p>
          <p className="mt-1 text-rose-600">
            {error instanceof Error ? error.message : 'Unable to fetch projects.'}
          </p>
          <button
            type="button"
            onClick={() => refetch()}
            className="mt-3 rounded-lg bg-rose-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-rose-700"
          >
            Retry
          </button>
        </div>
      ) : !projects || projects.length === 0 ? (
        <div className="rounded-xl border border-[var(--border-default)] bg-[var(--bg-surface)] p-8 text-center">
          <FolderKanban className="mx-auto h-8 w-8 text-[var(--text-muted)]" />
          <h2 className="mt-3 text-base font-semibold text-[var(--text-primary)]">No projects yet</h2>
          <p className="mt-1 text-sm text-[var(--text-muted)]">
            Create a project and run an ETL job before exploring warehouse tables.
          </p>
          <Link
            to="/projects"
            className="mt-4 inline-flex items-center rounded-lg bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800"
          >
            Go to Projects
          </Link>
        </div>
      ) : (
        <div className="space-y-6">
          <div className="flex flex-col gap-3 rounded-xl border border-[var(--border-default)] bg-[var(--bg-surface)] p-4 sm:flex-row sm:items-center sm:justify-between">
            <div className="flex items-center gap-2 text-sm font-medium text-[var(--text-secondary)]">
              <Database className="h-4 w-4 text-[var(--text-muted)]" />
              <span>Project</span>
            </div>
            <div className="flex items-center gap-3">
              <select
                aria-label="Select project"
                value={activeProject?.project_id ?? ''}
                onChange={(e) => setSelectedProjectId(Number(e.target.value))}
                className="rounded-lg border border-[var(--border-default)] bg-[var(--bg-surface-secondary)] px-3 py-1.5 text-sm text-[var(--text-primary)] focus:border-[var(--accent-primary)] focus:outline-none"
              >
                {projects.map((project) => (
                  <option key={project.project_id} value={project.project_id}>
                    {project.name}
                  </option>
                ))}
              </select>
              {activeProject && (
                <Link
                  to={`/projects/${activeProject.project_id}`}
                  className="text-xs font-medium text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                >
                  Open Project
                </Link>
              )}
            </div>
          </div>

          {activeProject && <WarehouseExplorerPanel projectId={activeProject.project_id} />}
        </div>
      )}
    </div>
  )
}

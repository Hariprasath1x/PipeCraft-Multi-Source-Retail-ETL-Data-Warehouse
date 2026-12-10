import { useQuery } from '@tanstack/react-query'
import { Activity, ArrowLeft, BarChart3, Database, FileSpreadsheet, ShieldCheck } from 'lucide-react'
import { useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { projectsApi } from '../api/client'
import { DEV_PREVIEW_PROJECTS } from '../api/fixtures'
import { AnalyticsDashboardPanel } from '../components/analytics/AnalyticsDashboardPanel'
import { DatasetManager } from '../components/datasets/DatasetManager'
import { JobRunsPanel } from '../components/jobs/JobRunsPanel'
import { DataQualityPanel } from '../components/quality/DataQualityPanel'
import { WarehouseExplorerPanel } from '../components/warehouse/WarehouseExplorerPanel'
import { EmptyState, ErrorState, LoadingState, PreviewNoticeBanner } from '../components/ui/StateViews'
import { StatusBadge } from '../components/ui/StatusBadge'
import { useAuth } from '../context/AuthContext'

type ProjectTab = 'datasets' | 'runs' | 'quality' | 'warehouse' | 'analytics'

const TABS: { id: ProjectTab; label: string; icon: typeof FileSpreadsheet; phaseNote: string }[] = [
  {
    id: 'datasets',
    label: 'Datasets',
    icon: FileSpreadsheet,
    phaseNote: 'Phase 2 connects CSV upload, preview, and canonical column mapping here.',
  },
  {
    id: 'runs',
    label: 'Pipeline Runs',
    icon: Activity,
    phaseNote: 'Phase 3 connects asynchronous job triggering and live stage monitoring here.',
  },
  {
    id: 'quality',
    label: 'Data Quality',
    icon: ShieldCheck,
    phaseNote: 'Phase 4 connects accepted/rejected counts, rejection reasons, and quarantine CSV downloads here.',
  },
  {
    id: 'warehouse',
    label: 'Warehouse',
    icon: Database,
    phaseNote: 'Phase 4 connects paginated dim_products, dim_customers, and fact_sales exploration here.',
  },
  {
    id: 'analytics',
    label: 'Analytics',
    icon: BarChart3,
    phaseNote: 'Phase 4 connects revenue, category, customer, and monthly trend charts here.',
  },
]

export function ProjectDetailPage() {
  const { projectId } = useParams<{ projectId: string }>()
  const numericId = Number(projectId)
  const { isPreviewMode } = useAuth()
  const [activeTab, setActiveTab] = useState<ProjectTab>('datasets')

  const { data: project, isLoading, isError, error } = useQuery({
    queryKey: ['project', numericId, isPreviewMode],
    queryFn: async () => {
      if (isPreviewMode) {
        return DEV_PREVIEW_PROJECTS.find((p) => p.project_id === numericId) ?? DEV_PREVIEW_PROJECTS[0]
      }
      return projectsApi.get(numericId)
    },
    enabled: Number.isFinite(numericId),
    retry: false,
  })

  if (isLoading) {
    return <LoadingState label="Loading project details..." />
  }

  if (isError || !project) {
    return (
      <ErrorState
        title="Project not found"
        message={error instanceof Error ? error.message : 'Unable to load this project.'}
      />
    )
  }

  const currentTab = TABS.find((t) => t.id === activeTab)!

  return (
    <div className="space-y-6">
      <div>
        <Link
          to="/projects"
          className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-400 hover:text-slate-200"
        >
          <ArrowLeft className="h-3.5 w-3.5" />
          <span>Back to Projects</span>
        </Link>
        <div className="mt-3 flex flex-wrap items-center justify-between gap-4">
          <div>
            <h1 className="text-2xl font-bold text-white">{project.name}</h1>
            <p className="mt-1 text-sm text-slate-400">
              {project.description ?? 'No project description provided.'}
            </p>
          </div>
          <StatusBadge status={project.last_run_status} />
        </div>
      </div>

      {isPreviewMode && <PreviewNoticeBanner />}

      <div className="border-b border-slate-800">
        <nav className="-mb-px flex flex-wrap gap-2" aria-label="Project sections">
          {TABS.map(({ id, label, icon: Icon }) => {
            const selected = activeTab === id
            return (
              <button
                key={id}
                type="button"
                onClick={() => setActiveTab(id)}
                className={`inline-flex items-center gap-2 border-b-2 px-3 py-2.5 text-sm font-medium transition-colors ${
                  selected
                    ? 'border-sky-400 text-sky-300'
                    : 'border-transparent text-slate-400 hover:border-slate-700 hover:text-slate-200'
                }`}
              >
                <Icon className="h-4 w-4" />
                <span>{label}</span>
              </button>
            )
          })}
        </nav>
      </div>

      {activeTab === 'datasets' ? (
        <DatasetManager projectId={project.project_id} />
      ) : activeTab === 'runs' ? (
        <JobRunsPanel projectId={project.project_id} />
      ) : activeTab === 'quality' ? (
        <DataQualityPanel projectId={project.project_id} />
      ) : activeTab === 'warehouse' ? (
        <WarehouseExplorerPanel projectId={project.project_id} />
      ) : activeTab === 'analytics' ? (
        <AnalyticsDashboardPanel projectId={project.project_id} />
      ) : (
        <EmptyState
          title={`${currentTab.label} — Ready for Backend Integration`}
          description={currentTab.phaseNote}
        />
      )}
    </div>
  )
}

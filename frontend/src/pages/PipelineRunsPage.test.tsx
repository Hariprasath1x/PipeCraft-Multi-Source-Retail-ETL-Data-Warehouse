import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { PipelineRunsPage } from './PipelineRunsPage'
import { jobsApi, projectsApi } from '../api/client'

vi.mock('../context/AuthContext', () => ({
  useAuth: () => ({
    user: {
      user_id: 1,
      email: 'ui01@example.com',
      full_name: 'UI01 Tester',
      workspace_id: 2,
      workspace_name: 'UI01 Workspace',
      created_at: '2026-12-14T00:00:00Z',
    },
    isLoading: false,
    isPreviewMode: false,
    logout: vi.fn(),
  }),
}))

function renderPage() {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={['/runs']}>
        <PipelineRunsPage />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('PipelineRunsPage', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  it('renders empty state when no projects exist', async () => {
    vi.spyOn(projectsApi, 'list').mockResolvedValue([])
    renderPage()
    await waitFor(() => {
      expect(screen.getByText('No projects yet')).toBeInTheDocument()
    })
  })

  it('renders error state when project loading fails', async () => {
    vi.spyOn(projectsApi, 'list').mockRejectedValue(new Error('Network down'))
    renderPage()
    await waitFor(() => {
      expect(screen.getByText('Failed to load projects')).toBeInTheDocument()
      expect(screen.getByText('Network down')).toBeInTheDocument()
    })
  })

  it('loads projects and renders JobRunsPanel for the selected project', async () => {
    vi.spyOn(projectsApi, 'list').mockResolvedValue([
      {
        project_id: 2,
        workspace_id: 2,
        name: 'ui01-auth-proj',
        description: 'UI01 project',
        dataset_count: 3,
        last_run_status: null,
        last_run_at: null,
        created_at: '2026-12-14T00:00:00Z',
      },
    ])
    vi.spyOn(jobsApi, 'list').mockResolvedValue([
      {
        job_id: 1,
        workspace_id: 2,
        project_id: 2,
        run_id: 1,
        execution_mode: 'full',
        status: 'completed',
        current_stage: 'completed',
        records_processed: 3,
        records_accepted: 3,
        records_rejected: 0,
        error_message: null,
        attempt_count: 1,
        max_attempts: 3,
        worker_heartbeat_at: '2026-12-14T18:00:00Z',
        started_at: '2026-12-14T18:00:00Z',
        finished_at: '2026-12-14T18:00:01Z',
        created_at: '2026-12-14T18:00:00Z',
      },
    ])

    renderPage()
    await waitFor(() => {
      expect(screen.getByDisplayValue('ui01-auth-proj')).toBeInTheDocument()
      expect(screen.getAllByText(/completed/i).length).toBeGreaterThan(0)
      expect(screen.queryByRole('navigation', { name: 'Main navigation' })).not.toBeInTheDocument()
    })
  })
})

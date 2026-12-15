import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { DataQualityPage } from './DataQualityPage'
import { projectsApi, qualityApi } from '../api/client'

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
      <MemoryRouter initialEntries={['/quality']}>
        <DataQualityPage />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('DataQualityPage', () => {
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

  it('loads projects and renders DataQualityPanel without duplicate navigation', async () => {
    vi.spyOn(projectsApi, 'list').mockResolvedValue([
      {
        project_id: 2,
        workspace_id: 2,
        name: 'ui01-auth-proj',
        description: 'UI01 project',
        dataset_count: 3,
        last_run_status: 'completed',
        last_run_at: '2026-12-14T18:00:01Z',
        created_at: '2026-12-14T00:00:00Z',
      },
    ])
    vi.spyOn(qualityApi, 'listRuns').mockResolvedValue([
      {
        run_id: 1,
        run_code: 'run_20261214_175212_afc42f',
        run_mode: 'full',
        status: 'success',
        started_at: '2026-12-14T18:00:00Z',
        finished_at: '2026-12-14T18:00:01Z',
        records_extracted: 3,
        records_loaded: 3,
        records_rejected: 0,
        error_message: null,
        sources: [
          {
            source_name: 'customers',
            input_count: 1,
            valid_count: 1,
            rejected_count: 0,
            rejection_rate_pct: 0,
            rejection_summary: {},
            has_artifact: false,
          },
          {
            source_name: 'products',
            input_count: 1,
            valid_count: 1,
            rejected_count: 0,
            rejection_rate_pct: 0,
            rejection_summary: {},
            has_artifact: false,
          },
          {
            source_name: 'orders',
            input_count: 1,
            valid_count: 1,
            rejected_count: 0,
            rejection_rate_pct: 0,
            rejection_summary: {},
            has_artifact: false,
          },
        ],
      },
    ])
    vi.spyOn(qualityApi, 'listRejected').mockResolvedValue({
      items: [],
      total: 0,
      page: 1,
      page_size: 25,
      total_pages: 0,
    })

    renderPage()
    await waitFor(() => {
      expect(screen.getByDisplayValue('ui01-auth-proj')).toBeInTheDocument()
      expect(screen.queryByRole('navigation', { name: 'Main navigation' })).not.toBeInTheDocument()
    })
  })
})

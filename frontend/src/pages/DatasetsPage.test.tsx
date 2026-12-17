import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { DatasetsPage } from './DatasetsPage'
import { datasetsApi, projectsApi } from '../api/client'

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
      <MemoryRouter initialEntries={['/datasets']}>
        <DatasetsPage />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('DatasetsPage', () => {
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

  it('loads projects and renders DatasetManager without duplicate navigation', async () => {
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
    vi.spyOn(datasetsApi, 'list').mockResolvedValue([])

    renderPage()
    await waitFor(() => {
      expect(screen.getByDisplayValue('ui01-auth-proj')).toBeInTheDocument()
      expect(screen.queryByRole('navigation', { name: 'Main navigation' })).not.toBeInTheDocument()
    })
  })
})

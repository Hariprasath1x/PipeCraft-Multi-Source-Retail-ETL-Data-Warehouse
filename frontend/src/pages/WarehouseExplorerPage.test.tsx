import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { WarehouseExplorerPage } from './WarehouseExplorerPage'
import { projectsApi, warehouseApi } from '../api/client'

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
      <MemoryRouter initialEntries={['/warehouse']}>
        <WarehouseExplorerPage />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('WarehouseExplorerPage', () => {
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

  it('loads projects and renders WarehouseExplorerPanel without duplicate navigation', async () => {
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
    vi.spyOn(warehouseApi, 'products').mockResolvedValue({
      items: [
        {
          product_id: 1,
          title: 'Starter Widget',
          category: 'General',
          brand: '',
          unit_price: 10.0,
          stock: 10,
          sku: 'SKU-1',
          discount_percentage: 0,
          rating: 5,
          availability_status: 'in_stock',
          updated_at: '2026-12-14T18:00:00Z',
        },
      ],
      total: 1,
      page: 1,
      page_size: 25,
      total_pages: 1,
    })

    renderPage()
    await waitFor(() => {
      expect(screen.getByDisplayValue('ui01-auth-proj')).toBeInTheDocument()
      expect(screen.getByText('Starter Widget')).toBeInTheDocument()
      expect(screen.queryByRole('navigation', { name: 'Main navigation' })).not.toBeInTheDocument()
    })
  })
})

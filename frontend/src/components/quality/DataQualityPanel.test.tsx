import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiClientError, qualityApi } from '../../api/client'
import { AuthProvider } from '../../context/AuthContext'
import { DataQualityPanel } from './DataQualityPanel'

function renderPanel(projectId = 10) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <AuthProvider>
          <DataQualityPanel projectId={projectId} />
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('DataQualityPanel', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('renders loading then empty state when no runs exist', async () => {
    vi.spyOn(qualityApi, 'listRuns').mockResolvedValue([])
    renderPanel(10)

    expect(screen.getByText(/Loading data quality history/i)).toBeInTheDocument()
    expect(await screen.findByText(/No ETL runs recorded yet/i)).toBeInTheDocument()
  })

  it('renders QUALITY_UNAVAILABLE (503) state cleanly', async () => {
    vi.spyOn(qualityApi, 'listRuns').mockRejectedValue(
      new ApiClientError(
        503,
        'PostgreSQL platform persistence is required to inspect data quality.',
        'QUALITY_UNAVAILABLE',
      ),
    )

    renderPanel(10)
    expect(await screen.findByText(/PostgreSQL Data Quality Unavailable/i)).toBeInTheDocument()
  })

  it('renders error retry and successful run quality details', async () => {
    vi.spyOn(qualityApi, 'listRuns')
      .mockRejectedValueOnce(new Error('DB timeout'))
      .mockResolvedValue([
        {
          run_id: 5,
          run_code: 'run_5',
          run_mode: 'full',
          status: 'success',
          started_at: '2026-01-05T12:00:00Z',
          finished_at: '2026-01-05T12:00:10Z',
          records_extracted: 30,
          records_loaded: 15,
          records_rejected: 2,
          error_message: null,
          sources: [
            {
              source_name: 'customers',
              input_count: 10,
              valid_count: 8,
              rejected_count: 2,
              rejection_rate_pct: 20,
              rejection_summary: { missing_email: 2 },
              has_artifact: true,
            },
            {
              source_name: 'orders',
              input_count: 14,
              valid_count: 14,
              rejected_count: 0,
              rejection_rate_pct: 0,
              rejection_summary: {},
              has_artifact: false,
            },
          ],
        },
      ])
    vi.spyOn(qualityApi, 'listRejected').mockResolvedValue({
      items: [
        {
          rejected_id: 1,
          source_name: 'customers',
          row_number: 4,
          raw_record: { customer_id: '2', full_name: 'Bob' },
          rejection_reasons: ['missing_email'],
          created_at: '2026-01-05T12:00:09Z',
        },
      ],
      total: 1,
      page: 1,
      page_size: 25,
      total_pages: 1,
    })

    renderPanel(10)
    expect(await screen.findByText(/Unable to load data quality/i)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Retry/i }))
    expect(await screen.findByText(/ETL Run Data Quality/i)).toBeInTheDocument()
    expect(screen.getByText('Accepted Records')).toBeInTheDocument()
    expect(screen.getByText('22')).toBeInTheDocument()
    expect(screen.getByText('Warehouse Rows Upserted')).toBeInTheDocument()
    expect(screen.getByText('15')).toBeInTheDocument()
    expect(screen.queryByText('Loaded / Accepted')).not.toBeInTheDocument()
    expect(await screen.findByText(/Download Rejected CSV/i)).toBeInTheDocument()
    expect(await screen.findByText(/#4/i)).toBeInTheDocument()
    expect(await screen.findByText(/Bob/i)).toBeInTheDocument()
  })

  it('handles historical zero-source run metrics safely', async () => {
    vi.spyOn(qualityApi, 'listRuns').mockResolvedValue([
      {
        run_id: 2,
        run_code: 'run_2',
        run_mode: 'incremental',
        status: 'success',
        started_at: '2026-01-02T12:00:00Z',
        finished_at: '2026-01-02T12:00:05Z',
        records_extracted: 20,
        records_loaded: 12,
        records_rejected: 0,
        error_message: null,
        sources: [],
      },
    ])
    vi.spyOn(qualityApi, 'listRejected').mockResolvedValue({
      items: [],
      total: 0,
      page: 1,
      page_size: 25,
      total_pages: 0,
    })

    renderPanel(10)
    expect(await screen.findByText('Accepted Records')).toBeInTheDocument()
    expect(screen.getByText('Warehouse Rows Upserted')).toBeInTheDocument()
    expect(screen.getByText('12')).toBeInTheDocument()
  })
})

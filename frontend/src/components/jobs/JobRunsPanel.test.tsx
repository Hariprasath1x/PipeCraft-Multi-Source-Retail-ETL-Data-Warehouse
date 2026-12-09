import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { jobsApi } from '../../api/client'
import { AuthProvider } from '../../context/AuthContext'
import type { Job } from '../../types/api'
import { JobRunsPanel } from './JobRunsPanel'

function renderPanel(projectId = 10) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <AuthProvider>
          <JobRunsPanel projectId={projectId} />
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

function makeJob(overrides: Partial<Job> = {}): Job {
  return {
    job_id: 1,
    workspace_id: 2,
    project_id: 10,
    run_id: null,
    execution_mode: 'incremental',
    status: 'queued',
    current_stage: 'queued',
    records_processed: 0,
    records_accepted: 0,
    records_rejected: 0,
    error_message: null,
    attempt_count: 0,
    max_attempts: 3,
    worker_heartbeat_at: null,
    started_at: null,
    finished_at: null,
    created_at: '2026-12-10T00:00:00Z',
    ...overrides,
  }
}

describe('JobRunsPanel', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('renders empty state and submits a new job with selected mode', async () => {
    vi.spyOn(jobsApi, 'list').mockResolvedValue([])
    const submitSpy = vi
      .spyOn(jobsApi, 'submit')
      .mockResolvedValue(makeJob({ job_id: 42, execution_mode: 'full' }))

    renderPanel(10)

    expect(await screen.findByText(/No ETL jobs yet/i)).toBeInTheDocument()

    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'full' } })
    fireEvent.click(screen.getByRole('button', { name: /Run ETL Pipeline/i }))

    await waitFor(() => {
      expect(submitSpy).toHaveBeenCalledWith(10, { execution_mode: 'full' })
    })
    expect(await screen.findByText(/Job #42 queued \(full mode\)/i)).toBeInTheDocument()
  })

  it('disables submission while an active job exists and renders completed/failed jobs', async () => {
    vi.spyOn(jobsApi, 'list').mockResolvedValue([
      makeJob({
        job_id: 7,
        run_id: 99,
        status: 'extracting',
        current_stage: 'extracting',
        attempt_count: 1,
        started_at: '2026-12-10T00:01:00Z',
      }),
      makeJob({
        job_id: 6,
        run_id: 98,
        status: 'failed',
        current_stage: 'failed',
        records_processed: 50,
        records_accepted: 0,
        records_rejected: 5,
        error_message: 'Missing required column',
        attempt_count: 3,
        started_at: '2026-12-10T00:00:00Z',
        finished_at: '2026-12-10T00:00:30Z',
      }),
    ])

    renderPanel(10)

    expect(await screen.findByText(/#7/i)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Job Active/i })).toBeDisabled()
    expect(screen.getByText(/Missing required column/i)).toBeInTheDocument()
  })
})

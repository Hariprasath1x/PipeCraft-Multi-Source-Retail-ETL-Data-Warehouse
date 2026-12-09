import type { DashboardSummary, Project } from '../types/api'

/**
 * Clearly labelled development preview fixtures used ONLY when the Phase 2+
 * FastAPI backend is unavailable. Never presented as live production data.
 */
export const DEV_PREVIEW_PROJECTS: Project[] = [
  {
    project_id: 1,
    workspace_id: 1,
    name: 'Retail Q1 Multi-Source Warehouse',
    description: 'Sample retail catalog, customer profiles, and multi-item order line items.',
    dataset_count: 3,
    last_run_status: 'completed',
    last_run_at: '2026-12-09T16:21:48Z',
    created_at: '2026-12-09T15:00:00Z',
  },
  {
    project_id: 2,
    workspace_id: 1,
    name: 'Holiday Promotions Staging',
    description: 'Preview project awaiting Phase 2 CSV upload and mapping.',
    dataset_count: 0,
    last_run_status: null,
    last_run_at: null,
    created_at: '2026-12-09T18:00:00Z',
  },
]

export const DEV_PREVIEW_DASHBOARD: DashboardSummary = {
  total_runs: 4,
  successful_runs: 3,
  failed_runs: 1,
  total_records_processed: 837,
  total_records_rejected: 30,
  latest_status: 'completed',
  recent_projects: DEV_PREVIEW_PROJECTS,
  recent_runs: [
    {
      run_id: 4,
      run_code: 'preview_run_004',
      project_id: 1,
      project_name: 'Retail Q1 Multi-Source Warehouse',
      execution_mode: 'incremental',
      status: 'completed',
      current_stage: 'completed',
      records_processed: 279,
      records_accepted: 269,
      records_rejected: 10,
      started_at: '2026-12-09T16:21:48Z',
      finished_at: '2026-12-09T16:21:52Z',
      error_message: null,
    },
    {
      run_id: 3,
      run_code: 'preview_run_003',
      project_id: 1,
      project_name: 'Retail Q1 Multi-Source Warehouse',
      execution_mode: 'incremental',
      status: 'failed',
      current_stage: 'loading',
      records_processed: 279,
      records_accepted: 0,
      records_rejected: 10,
      started_at: '2026-12-09T15:53:44Z',
      finished_at: '2026-12-09T15:53:46Z',
      error_message: 'Preview fixture: simulated connection timeout during load stage',
    },
    {
      run_id: 2,
      run_code: 'preview_run_002',
      project_id: 1,
      project_name: 'Retail Q1 Multi-Source Warehouse',
      execution_mode: 'full',
      status: 'completed',
      current_stage: 'completed',
      records_processed: 279,
      records_accepted: 269,
      records_rejected: 10,
      started_at: '2026-12-09T15:44:22Z',
      finished_at: '2026-12-09T15:44:24Z',
      error_message: null,
    },
  ],
}

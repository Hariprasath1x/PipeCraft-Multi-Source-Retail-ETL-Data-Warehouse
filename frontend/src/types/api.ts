export type JobStatus =
  | 'queued'
  | 'validating'
  | 'extracting'
  | 'transforming'
  | 'loading'
  | 'completed'
  | 'failed'

export type ExecutionMode = 'full' | 'incremental'

export type DatasetType = 'products' | 'customers' | 'orders'

export interface User {
  user_id: number
  email: string
  full_name: string
  workspace_id: number
  workspace_name: string
  created_at: string
}

export interface AuthResponse {
  access_token: string
  token_type: string
  user: User
}

export interface LoginRequest {
  email: string
  password: string
}

export interface RegisterRequest {
  email: string
  password: string
  full_name: string
  workspace_name?: string
}

export interface Project {
  project_id: number
  workspace_id: number
  name: string
  description: string | null
  dataset_count: number
  last_run_status: JobStatus | null
  last_run_at: string | null
  created_at: string
}

export interface CreateProjectRequest {
  name: string
  description?: string
}

export interface PipelineRunSummary {
  run_id: number
  run_code: string
  project_id: number
  project_name: string
  execution_mode: ExecutionMode
  status: JobStatus
  current_stage: string | null
  records_processed: number
  records_accepted: number
  records_rejected: number
  started_at: string
  finished_at: string | null
  error_message: string | null
}

export interface DashboardSummary {
  total_runs: number
  successful_runs: number
  failed_runs: number
  total_records_processed: number
  total_records_rejected: number
  latest_status: JobStatus | null
  recent_runs: PipelineRunSummary[]
  recent_projects: Project[]
}

export type DatasetStatus = 'pending_upload' | 'uploaded' | 'mapped' | 'invalid'

export interface ColumnProfile {
  name: string
  detected_type: string
  empty_count: number
}

export interface CanonicalFieldSpec {
  field_name: string
  required: boolean
  expected_type: string
}

export interface UploadUrlResponse {
  upload_token: string
  upload_url: string
  storage_key: string
  expires_in_seconds: number
  max_size_bytes: number
}

export interface Dataset {
  dataset_id: number
  workspace_id: number
  project_id: number
  dataset_type: DatasetType
  original_filename: string
  file_size_bytes: number
  row_count: number
  status: DatasetStatus
  detected_columns: ColumnProfile[]
  duplicate_columns: string[]
  column_mapping: Record<string, string>
  created_at: string
}

export interface DatasetPreview {
  dataset_id: number
  dataset_type: DatasetType
  original_filename: string
  total_row_count: number
  detected_columns: ColumnProfile[]
  duplicate_columns: string[]
  sample_records: Record<string, unknown>[]
  canonical_fields: CanonicalFieldSpec[]
  suggested_mapping: Record<string, string>
  current_mapping: Record<string, string>
}

export interface ColumnMappingResponse {
  dataset_id: number
  status: DatasetStatus
  mapping: Record<string, string>
  missing_required_fields: string[]
  warnings: string[]
}

export interface Job {
  job_id: number
  workspace_id: number
  project_id: number
  run_id: number | null
  execution_mode: ExecutionMode
  status: JobStatus
  current_stage: string
  records_processed: number
  records_accepted: number
  records_rejected: number
  error_message: string | null
  attempt_count: number
  max_attempts: number
  worker_heartbeat_at: string | null
  started_at: string | null
  finished_at: string | null
  created_at: string
}

export interface CreateJobRequest {
  execution_mode: ExecutionMode
}

export type SortDir = 'asc' | 'desc'

export interface PaginatedWarehouseResponse<T> {
  items: T[]
  total: number
  page: number
  page_size: number
  total_pages: number
}

export interface WarehouseProduct {
  product_id: number
  title: string
  category: string
  brand: string
  sku: string | null
  unit_price: number
  discount_percentage: number
  rating: number | null
  stock: number
  availability_status: string | null
  updated_at: string
}

export interface WarehouseCustomer {
  customer_id: string
  full_name: string
  email: string
  city: string | null
  country: string | null
  segment: string | null
  signup_date: string | null
  updated_at: string
}

export interface WarehouseSale {
  order_id: string
  order_item_id: number
  order_date: string
  product_id: number
  product_title: string
  product_category: string
  customer_id: string
  customer_name: string
  quantity: number
  unit_price: number
  discount_amount: number
  net_amount: number
  order_status: string
}

export type QualitySourceName = 'products' | 'customers' | 'orders'

export interface QualitySourceSummary {
  source_name: QualitySourceName
  input_count: number
  valid_count: number
  rejected_count: number
  rejection_rate_pct: number
  rejection_summary: Record<string, number>
  has_artifact: boolean
}

export interface QualityRunOverview {
  run_id: number
  run_code: string | null
  run_mode: string
  status: string
  started_at: string
  finished_at: string | null
  records_extracted: number
  records_loaded: number
  records_rejected: number
  error_message: string | null
  sources: QualitySourceSummary[]
}

export interface RejectedRecordItem {
  rejected_id: number
  source_name: QualitySourceName
  row_number: number
  raw_record: Record<string, unknown>
  rejection_reasons: string[]
  created_at: string
}

export interface PaginatedRejectedRecords {
  items: RejectedRecordItem[]
  total: number
  page: number
  page_size: number
  total_pages: number
}

export interface AnalyticsKpis {
  total_orders: number
  total_order_items: number
  total_units_sold: number
  gross_revenue: number
  total_discounts: number
  total_net_revenue: number
  avg_order_value: number
}

export interface MonthlyTrendPoint {
  sales_month: string
  total_orders: number
  total_order_items: number
  total_units_sold: number
  monthly_net_revenue: number
  monthly_discounts: number
}

export interface TopProductAnalytics {
  product_id: number
  title: string
  category: string
  brand: string
  order_count: number
  units_sold: number
  net_revenue: number
  avg_selling_price: number
}

export interface CategoryPerformanceItem {
  category: string
  products_with_sales: number
  total_orders: number
  total_units_sold: number
  total_discounts: number
  net_revenue: number
  revenue_share_pct: number
}

export interface CustomerSegmentItem {
  segment: string
  customers_with_orders: number
  total_orders: number
  total_units_sold: number
  net_revenue: number
  avg_order_value: number
}

export interface AnalyticsOverviewResponse {
  kpis: AnalyticsKpis
  monthly_trend: MonthlyTrendPoint[]
  top_products: TopProductAnalytics[]
  category_performance: CategoryPerformanceItem[]
  customer_segments: CustomerSegmentItem[]
}

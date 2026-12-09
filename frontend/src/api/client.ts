import type {
  AuthResponse,
  ColumnMappingResponse,
  CreateProjectRequest,
  CreateJobRequest,
  DashboardSummary,
  Dataset,
  DatasetPreview,
  DatasetType,
  Job,
  LoginRequest,
  Project,
  RegisterRequest,
  UploadUrlResponse,
  User,
} from '../types/api'

const DEFAULT_API_BASE_URL = 'http://localhost:8000/api/v1'
const TOKEN_STORAGE_KEY = 'pipecraft_access_token'

export const API_BASE_URL: string =
  (import.meta.env.VITE_API_BASE_URL as string | undefined)?.replace(/\/+$/, '') ||
  DEFAULT_API_BASE_URL

export class ApiClientError extends Error {
  status: number
  detail: string

  constructor(status: number, detail: string) {
    super(detail)
    this.name = 'ApiClientError'
    this.status = status
    this.detail = detail
  }
}

export function getStoredToken(): string | null {
  if (typeof window === 'undefined' || !window.localStorage?.getItem) {
    return null
  }
  return window.localStorage.getItem(TOKEN_STORAGE_KEY)
}

export function setStoredToken(token: string | null): void {
  if (typeof window === 'undefined' || !window.localStorage?.setItem) {
    return
  }
  if (token) {
    window.localStorage.setItem(TOKEN_STORAGE_KEY, token)
  } else {
    window.localStorage.removeItem(TOKEN_STORAGE_KEY)
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const token = getStoredToken()
  const headers = new Headers(init.headers)
  if (!headers.has('Content-Type') && init.body) {
    headers.set('Content-Type', 'application/json')
  }
  if (token) {
    headers.set('Authorization', `Bearer ${token}`)
  }

  let response: Response
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      ...init,
      headers,
    })
  } catch {
    throw new ApiClientError(0, `Unable to reach PipeCraft API at ${API_BASE_URL}`)
  }

  if (!response.ok) {
    let detail = `Request failed with status ${response.status}`
    try {
      const body = (await response.json()) as { detail?: string }
      if (body?.detail) {
        detail = body.detail
      }
    } catch {
      // keep fallback detail
    }
    throw new ApiClientError(response.status, detail)
  }

  if (response.status === 204) {
    return undefined as T
  }

  return (await response.json()) as T
}

export const authApi = {
  login: (payload: LoginRequest) =>
    request<AuthResponse>('/auth/login', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  register: (payload: RegisterRequest) =>
    request<AuthResponse>('/auth/register', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  logout: () =>
    request<void>('/auth/logout', {
      method: 'POST',
    }),
  me: () => request<User>('/auth/me'),
}

export const projectsApi = {
  list: () => request<Project[]>('/projects'),
  get: (projectId: number) => request<Project>(`/projects/${projectId}`),
  create: (payload: CreateProjectRequest) =>
    request<Project>('/projects', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  remove: (projectId: number) =>
    request<void>(`/projects/${projectId}`, {
      method: 'DELETE',
    }),
}

export const dashboardApi = {
  summary: () => request<DashboardSummary>('/dashboard/summary'),
}

export const datasetsApi = {
  list: (projectId: number) => request<Dataset[]>(`/projects/${projectId}/datasets`),
  createUploadUrl: (
    projectId: number,
    payload: { dataset_type: DatasetType; filename: string; file_size_bytes: number },
  ) =>
    request<UploadUrlResponse>(`/projects/${projectId}/datasets/upload-url`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  uploadFile: async (uploadUrl: string, file: File): Promise<void> => {
    const token = getStoredToken()
    const formData = new FormData()
    formData.append('file', file)
    const targetUrl = uploadUrl.startsWith('http')
      ? uploadUrl
      : `${API_BASE_URL.replace(/\/api\/v1$/, '')}${uploadUrl}`
    const headers = new Headers()
    if (token) {
      headers.set('Authorization', `Bearer ${token}`)
    }
    const res = await fetch(targetUrl, { method: 'PUT', headers, body: formData })
    if (!res.ok) {
      throw new ApiClientError(res.status, `File upload failed with status ${res.status}`)
    }
  },
  confirmUpload: (
    projectId: number,
    payload: { upload_token: string; dataset_type: DatasetType; original_filename: string },
  ) =>
    request<Dataset>(`/projects/${projectId}/datasets/confirm`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  preview: (projectId: number, datasetId: number) =>
    request<DatasetPreview>(`/projects/${projectId}/datasets/${datasetId}/preview`),
  saveMapping: (projectId: number, datasetId: number, mapping: Record<string, string>) =>
    request<ColumnMappingResponse>(`/projects/${projectId}/datasets/${datasetId}/mapping`, {
      method: 'POST',
      body: JSON.stringify({ mapping }),
    }),
}

export const jobsApi = {
  list: (projectId: number) => request<Job[]>(`/projects/${projectId}/jobs`),
  get: (projectId: number, jobId: number) => request<Job>(`/projects/${projectId}/jobs/${jobId}`),
  submit: (projectId: number, payload: CreateJobRequest) =>
    request<Job>(`/projects/${projectId}/jobs`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
}

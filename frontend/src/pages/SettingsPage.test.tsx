import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { SettingsPage } from './SettingsPage'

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

describe('SettingsPage', () => {
  it('renders workspace profile, account identity, and unsupported notices without duplicate navigation', () => {
    render(<SettingsPage />)
    expect(screen.getByText('Workspace Settings')).toBeInTheDocument()
    expect(screen.getByText('UI01 Workspace')).toBeInTheDocument()
    expect(screen.getByText('UI01 Tester')).toBeInTheDocument()
    expect(screen.getByText('ui01@example.com')).toBeInTheDocument()
    expect(screen.getByText(/API key and credential management is not supported/i)).toBeInTheDocument()
    expect(screen.getByText(/Audit log viewing is not supported/i)).toBeInTheDocument()
    expect(screen.queryByRole('navigation', { name: 'Main navigation' })).not.toBeInTheDocument()
  })
})

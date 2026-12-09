import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { App } from '../App'
import { API_BASE_URL } from '../api/client'
import { AuthProvider } from '../context/AuthContext'

// Mock ResizeObserver for Recharts ResponsiveContainer in jsdom
globalThis.ResizeObserver = class ResizeObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}

function renderApp(initialEntries: string[] = ['/']) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={initialEntries}>
        <AuthProvider>
          <App />
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('PipeCraft 2.0 Frontend Foundation', () => {
  it('uses expected default API base URL', () => {
    expect(API_BASE_URL).toBe('http://localhost:8000/api/v1')
  })

  it('redirects unauthenticated users to /login and validates form input', async () => {
    renderApp(['/'])

    expect(await screen.findByText(/Sign in to your workspace/i)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /^Sign in$/i }))

    expect(await screen.findByText(/Enter a valid email address/i)).toBeInTheDocument()
    expect(await screen.findByText(/Password must be at least 8 characters/i)).toBeInTheDocument()
  })

  it('renders dashboard overview with preview fixture notice when entering preview mode', async () => {
    renderApp(['/login'])

    fireEvent.click(
      await screen.findByRole('button', { name: /Enter Development Preview/i }),
    )

    expect(await screen.findByText(/Workspace Overview/i)).toBeInTheDocument()
    expect(await screen.findByText(/Development Preview Fixture:/i)).toBeInTheDocument()
    expect(screen.getByText(/Total Runs/i)).toBeInTheDocument()
  })

  it('supports projects listing, creation, and project detail tab navigation', async () => {
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    renderApp(['/login'])

    fireEvent.click(
      await screen.findByRole('button', { name: /Enter Development Preview/i }),
    )
    await screen.findByText(/Workspace Overview/i)

    fireEvent.click(screen.getByRole('link', { name: /^Projects$/i }))
    expect(await screen.findByText(/Retail ETL Projects/i)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /New Project/i }))
    fireEvent.change(screen.getByLabelText(/Project Name/i), {
      target: { value: 'New Test Retail Project' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Create Project/i }))

    await waitFor(() => {
      expect(screen.getByText('New Test Retail Project')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole('link', { name: /Retail Q1 Multi-Source Warehouse/i }))
    expect(await screen.findByText(/Datasets — Backend API Required/i)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Warehouse/i }))
    expect(await screen.findByText(/Warehouse — Ready for Backend Integration/i)).toBeInTheDocument()
  })
})

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiClientError, warehouseApi } from '../../api/client'
import { AuthProvider } from '../../context/AuthContext'
import { WarehouseExplorerPanel } from './WarehouseExplorerPanel'

function renderPanel(projectId = 10) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <AuthProvider>
          <WarehouseExplorerPanel projectId={projectId} />
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('WarehouseExplorerPanel', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('renders loading then empty warehouse state and switches tabs', async () => {
    const prodSpy = vi.spyOn(warehouseApi, 'products').mockResolvedValue({
      items: [],
      total: 0,
      page: 1,
      page_size: 25,
      total_pages: 0,
    })
    const custSpy = vi.spyOn(warehouseApi, 'customers').mockResolvedValue({
      items: [
        {
          customer_id: 'C-1',
          full_name: 'Alice Customer',
          email: 'alice@example.com',
          city: 'Mumbai',
          country: 'India',
          segment: 'Consumer',
          signup_date: '2025-05-01',
          updated_at: '2026-01-01T00:00:00Z',
        },
      ],
      total: 1,
      page: 1,
      page_size: 25,
      total_pages: 1,
    })

    renderPanel(10)
    expect(screen.getByText(/Loading warehouse products/i)).toBeInTheDocument()
    expect(await screen.findByText(/Warehouse is empty for this project/i)).toBeInTheDocument()
    expect(prodSpy).toHaveBeenCalledTimes(1)

    fireEvent.click(screen.getByRole('tab', { name: /Customers/i }))
    expect(await screen.findByText(/Alice Customer/i)).toBeInTheDocument()
    expect(custSpy).toHaveBeenCalledTimes(1)
  })

  it('renders WAREHOUSE_UNAVAILABLE (503) state cleanly', async () => {
    vi.spyOn(warehouseApi, 'products').mockRejectedValue(
      new ApiClientError(
        503,
        'PostgreSQL platform persistence is required to explore warehouse data.',
        'WAREHOUSE_UNAVAILABLE',
      ),
    )

    renderPanel(10)
    expect(await screen.findByText(/PostgreSQL Warehouse Unavailable/i)).toBeInTheDocument()
    expect(
      screen.getByText(/PostgreSQL platform persistence is required to explore warehouse data/i),
    ).toBeInTheDocument()
  })

  it('renders generic error state and supports search and pagination', async () => {
    const prodSpy = vi
      .spyOn(warehouseApi, 'products')
      .mockRejectedValueOnce(new Error('Network timeout'))
      .mockResolvedValue({
        items: [
          {
            product_id: 1,
            title: 'Roast Coffee',
            category: 'Groceries',
            brand: 'RoastCo',
            sku: 'SKU-1',
            unit_price: 499,
            discount_percentage: 5,
            rating: 4.5,
            stock: 20,
            availability_status: 'In Stock',
            updated_at: '2026-01-01T00:00:00Z',
          },
        ],
        total: 30,
        page: 1,
        page_size: 25,
        total_pages: 2,
      })

    renderPanel(10)
    expect(await screen.findByText(/Unable to load warehouse products/i)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Retry/i }))
    expect(await screen.findByText(/Roast Coffee/i)).toBeInTheDocument()
    expect(screen.getByText(/30 total records/i)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Next/i }))
    await waitFor(() => {
      expect(prodSpy).toHaveBeenLastCalledWith(
        10,
        expect.objectContaining({ page: 2, page_size: 25 }),
      )
    })

    fireEvent.change(screen.getByPlaceholderText(/Search products/i), {
      target: { value: 'Coffee' },
    })
    await waitFor(() => {
      expect(prodSpy).toHaveBeenLastCalledWith(
        10,
        expect.objectContaining({ page: 1, search: 'Coffee' }),
      )
    })
  })
})

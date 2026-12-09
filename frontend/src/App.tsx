import type { ReactNode } from 'react'
import { Navigate, Route, Routes } from 'react-router-dom'
import { AppShell } from './components/layout/AppShell'
import { LoadingState } from './components/ui/StateViews'
import { useAuth } from './context/AuthContext'
import { DashboardPage } from './pages/DashboardPage'
import { LoginPage } from './pages/LoginPage'
import { ModulePlaceholderPage } from './pages/ModulePlaceholderPage'
import { ProjectDetailPage } from './pages/ProjectDetailPage'
import { ProjectsPage } from './pages/ProjectsPage'
import { RegisterPage } from './pages/RegisterPage'

function ProtectedRoute({ children }: { children: ReactNode }) {
  const { user, isLoading } = useAuth()

  if (isLoading) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-950 p-6">
        <LoadingState label="Checking session..." />
      </div>
    )
  }

  if (!user) {
    return <Navigate to="/login" replace />
  }

  return <AppShell>{children}</AppShell>
}

export function App() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route path="/register" element={<RegisterPage />} />

      <Route
        path="/"
        element={
          <ProtectedRoute>
            <DashboardPage />
          </ProtectedRoute>
        }
      />
      <Route
        path="/projects"
        element={
          <ProtectedRoute>
            <ProjectsPage />
          </ProtectedRoute>
        }
      />
      <Route
        path="/projects/:projectId"
        element={
          <ProtectedRoute>
            <ProjectDetailPage />
          </ProtectedRoute>
        }
      />
      <Route
        path="/datasets"
        element={
          <ProtectedRoute>
            <ModulePlaceholderPage
              title="Datasets"
              subtitle="Upload, preview, and map Products, Customers, and Orders CSV files."
              phaseNote="Dataset upload, preview, and column mapping endpoints will be connected in Phase 2."
            />
          </ProtectedRoute>
        }
      />
      <Route
        path="/runs"
        element={
          <ProtectedRoute>
            <ModulePlaceholderPage
              title="Pipeline Runs"
              subtitle="Track asynchronous worker jobs, stages, and execution logs."
              phaseNote="Worker job management and live polling will be connected in Phase 3 & Phase 4."
            />
          </ProtectedRoute>
        }
      />
      <Route
        path="/quality"
        element={
          <ProtectedRoute>
            <ModulePlaceholderPage
              title="Data Quality"
              subtitle="Inspect validation summaries, rejection reasons, and quarantine CSVs."
              phaseNote="Data quality metrics and quarantine downloads will be connected in Phase 4."
            />
          </ProtectedRoute>
        }
      />
      <Route
        path="/warehouse"
        element={
          <ProtectedRoute>
            <ModulePlaceholderPage
              title="Warehouse Explorer"
              subtitle="Browse workspace-isolated dim_products, dim_customers, and fact_sales."
              phaseNote="Paginated warehouse explorer endpoints will be connected in Phase 4."
            />
          </ProtectedRoute>
        }
      />
      <Route
        path="/analytics"
        element={
          <ProtectedRoute>
            <ModulePlaceholderPage
              title="Analytics"
              subtitle="Explore revenue, discounts, top products, and monthly sales trends."
              phaseNote="Workspace-scoped analytical SQL endpoints will be connected in Phase 4."
            />
          </ProtectedRoute>
        }
      />
      <Route
        path="/settings"
        element={
          <ProtectedRoute>
            <ModulePlaceholderPage
              title="Workspace Settings"
              subtitle="Manage workspace profile and API configuration."
              phaseNote="Workspace settings and audit logs will be expanded in Phase 2–4."
            />
          </ProtectedRoute>
        }
      />
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  )
}

export default App

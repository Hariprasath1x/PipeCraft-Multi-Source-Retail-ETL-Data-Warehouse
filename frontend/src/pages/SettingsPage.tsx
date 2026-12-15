import { Building2, KeyRound, ScrollText, User } from 'lucide-react'
import { useAuth } from '../context/AuthContext'

export function SettingsPage() {
  const { user, isLoading } = useAuth()

  if (isLoading) {
    return (
      <div className="rounded-xl border border-slate-200 bg-white p-6 text-sm text-slate-500">
        Loading workspace settings...
      </div>
    )
  }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-white">Workspace Settings</h1>
        <p className="mt-1 text-sm text-slate-400">
          View your authenticated workspace profile and account details.
        </p>
      </div>

      {!user ? (
        <div className="rounded-xl border border-rose-200 bg-rose-50 p-6 text-sm text-rose-700">
          Unable to load workspace profile for the current session.
        </div>
      ) : (
        <div className="grid gap-6 lg:grid-cols-2">
          <section className="rounded-xl border border-[var(--border-default)] bg-[var(--bg-surface)] p-6 shadow-sm">
            <div className="flex items-center gap-2 border-b border-[var(--border-default)] pb-3">
              <Building2 className="h-5 w-5 text-[var(--text-secondary)]" />
              <h2 className="text-base font-semibold text-[var(--text-primary)]">Workspace Profile</h2>
            </div>
            <dl className="mt-4 space-y-3 text-sm">
              <div className="flex items-center justify-between gap-4">
                <dt className="text-[var(--text-muted)]">Workspace Name</dt>
                <dd className="font-medium text-[var(--text-primary)]">{user.workspace_name}</dd>
              </div>
              <div className="flex items-center justify-between gap-4">
                <dt className="text-[var(--text-muted)]">Workspace ID</dt>
                <dd className="font-mono text-[var(--text-secondary)]">{user.workspace_id}</dd>
              </div>
            </dl>
            <p className="mt-4 rounded-lg bg-[var(--bg-surface-secondary)] p-3 text-xs text-[var(--text-muted)]">
              Workspace profile editing is read-only; no workspace update endpoint is exposed by
              the backend API.
            </p>
          </section>

          <section className="rounded-xl border border-[var(--border-default)] bg-[var(--bg-surface)] p-6 shadow-sm">
            <div className="flex items-center gap-2 border-b border-[var(--border-default)] pb-3">
              <User className="h-5 w-5 text-[var(--text-secondary)]" />
              <h2 className="text-base font-semibold text-[var(--text-primary)]">Account Identity</h2>
            </div>
            <dl className="mt-4 space-y-3 text-sm">
              <div className="flex items-center justify-between gap-4">
                <dt className="text-[var(--text-muted)]">Full Name</dt>
                <dd className="font-medium text-[var(--text-primary)]">{user.full_name}</dd>
              </div>
              <div className="flex items-center justify-between gap-4">
                <dt className="text-[var(--text-muted)]">Email</dt>
                <dd className="font-medium text-[var(--text-primary)]">{user.email}</dd>
              </div>
              <div className="flex items-center justify-between gap-4">
                <dt className="text-[var(--text-muted)]">User ID</dt>
                <dd className="font-mono text-[var(--text-secondary)]">{user.user_id}</dd>
              </div>
            </dl>
          </section>

          <section className="rounded-xl border border-[var(--border-default)] bg-[var(--bg-surface)] p-6 shadow-sm">
            <div className="flex items-center gap-2 border-b border-[var(--border-default)] pb-3">
              <KeyRound className="h-5 w-5 text-[var(--text-secondary)]" />
              <h2 className="text-base font-semibold text-[var(--text-primary)]">API Configuration</h2>
            </div>
            <p className="mt-4 text-sm text-[var(--text-secondary)]">
              Workspace-level API key and credential management is not supported by the current
              backend API.
            </p>
          </section>

          <section className="rounded-xl border border-[var(--border-default)] bg-[var(--bg-surface)] p-6 shadow-sm">
            <div className="flex items-center gap-2 border-b border-[var(--border-default)] pb-3">
              <ScrollText className="h-5 w-5 text-[var(--text-secondary)]" />
              <h2 className="text-base font-semibold text-[var(--text-primary)]">Audit Logs</h2>
            </div>
            <p className="mt-4 text-sm text-[var(--text-secondary)]">
              Audit log viewing is not supported by the current backend API.
            </p>
          </section>
        </div>
      )}
    </div>
  )
}

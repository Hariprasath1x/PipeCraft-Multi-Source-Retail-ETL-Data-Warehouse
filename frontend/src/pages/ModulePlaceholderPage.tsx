import { EmptyState, PreviewNoticeBanner } from '../components/ui/StateViews'
import { useAuth } from '../context/AuthContext'

interface ModulePlaceholderPageProps {
  title: string
  subtitle: string
  phaseNote: string
}

export function ModulePlaceholderPage({
  title,
  subtitle,
  phaseNote,
}: ModulePlaceholderPageProps) {
  const { isPreviewMode } = useAuth()

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-bold text-white">{title}</h1>
        <p className="mt-1 text-sm text-slate-400">{subtitle}</p>
      </div>

      {isPreviewMode && <PreviewNoticeBanner />}

      <EmptyState
        title={`${title} Module`}
        description={phaseNote}
      />
    </div>
  )
}

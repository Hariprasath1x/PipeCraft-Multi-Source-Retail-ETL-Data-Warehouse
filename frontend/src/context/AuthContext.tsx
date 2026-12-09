import { createContext, useContext, useEffect, useState, type ReactNode } from 'react'
import { ApiClientError, authApi, getStoredToken, setStoredToken } from '../api/client'
import type { LoginRequest, RegisterRequest, User } from '../types/api'

interface AuthContextValue {
  user: User | null
  isLoading: boolean
  isPreviewMode: boolean
  login: (payload: LoginRequest) => Promise<void>
  register: (payload: RegisterRequest) => Promise<void>
  logout: () => Promise<void>
  enterPreviewMode: () => void
}

const AuthContext = createContext<AuthContextValue | undefined>(undefined)

const PREVIEW_USER: User = {
  user_id: 0,
  email: 'preview@pipecraft.local',
  full_name: 'Development Preview User',
  workspace_id: 1,
  workspace_name: 'Preview Workspace (Fixture)',
  created_at: '2026-12-09T00:00:00Z',
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null)
  const [isLoading, setIsLoading] = useState<boolean>(true)
  const [isPreviewMode, setIsPreviewMode] = useState<boolean>(false)

  useEffect(() => {
    const token = getStoredToken()
    if (!token) {
      setIsLoading(false)
      return
    }
    authApi
      .me()
      .then((me) => {
        setUser(me)
        setIsPreviewMode(false)
      })
      .catch(() => {
        setStoredToken(null)
        setUser(null)
      })
      .finally(() => setIsLoading(false))
  }, [])

  const login = async (payload: LoginRequest) => {
    const res = await authApi.login(payload)
    setStoredToken(res.access_token)
    setIsPreviewMode(false)
    setUser(res.user)
  }

  const register = async (payload: RegisterRequest) => {
    const res = await authApi.register(payload)
    setStoredToken(res.access_token)
    setIsPreviewMode(false)
    setUser(res.user)
  }

  const logout = async () => {
    if (!isPreviewMode && getStoredToken()) {
      try {
        await authApi.logout()
      } catch (err) {
        if (!(err instanceof ApiClientError)) {
          // ignore offline logout network error
        }
      }
    }
    setStoredToken(null)
    setIsPreviewMode(false)
    setUser(null)
  }

  const enterPreviewMode = () => {
    setStoredToken(null)
    setIsPreviewMode(true)
    setUser(PREVIEW_USER)
  }

  return (
    <AuthContext.Provider
      value={{ user, isLoading, isPreviewMode, login, register, logout, enterPreviewMode }}
    >
      {children}
    </AuthContext.Provider>
  )
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext)
  if (!ctx) {
    throw new Error('useAuth must be used inside AuthProvider')
  }
  return ctx
}

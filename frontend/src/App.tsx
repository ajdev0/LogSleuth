import { useCallback, useEffect, useState } from 'react'
import { BrowserRouter, Route, Routes } from 'react-router'
import { api, whenSignedOut, type Session } from './api'
import Layout from './components/Layout'
import Issues from './pages/Issues'
import LogExplorer from './pages/LogExplorer'
import AskAI from './pages/AskAI'
import PrivacyReport from './pages/PrivacyReport'
import Login from './pages/Login'

export default function App() {
  const [session, setSession] = useState<Session | null>(null)
  const [notice, setNotice] = useState('')

  const load = useCallback(() => {
    api.session()
      .then((s) => { setSession(s); setNotice('') })
      .catch(() => setNotice('LogSleuth is not answering. Is the backend running?'))
  }, [])

  useEffect(() => {
    whenSignedOut(() => {
      setSession((s) => s && { ...s, email: null })
      setNotice('Your session has ended. Please sign in again.')
    })
    load()
  }, [load])

  async function logout() {
    try {
      await api.logout()
      setNotice('You are signed out.')
      setSession((s) => s && { ...s, email: null })
    } catch (e) {
      // Stay on the page: saying "signed out" while the session still works would be worse.
      setNotice(e instanceof Error ? e.message : String(e))
    }
  }

  // Pages exist only while someone is signed in, so no logs stay on screen afterwards.
  if (!session?.email) {
    return <Login session={session} notice={notice} onRetry={load}
                  onLogin={(s) => { setSession(s); setNotice('') }} />
  }
  return (
    <BrowserRouter>
      <Routes>
        <Route element={<Layout email={session.email} projects={session.projects} notice={notice} onLogout={logout} />}>
          <Route index element={<Issues />} />
          <Route path="logs" element={<LogExplorer />} />
          <Route path="ask" element={<AskAI />} />
          <Route path="privacy" element={<PrivacyReport />} />
        </Route>  
      </Routes>
    </BrowserRouter>
  )
}

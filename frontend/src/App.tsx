import { BrowserRouter, Route, Routes } from 'react-router'
import Layout from './components/Layout'
import Issues from './pages/Issues'
import LogExplorer from './pages/LogExplorer'
import AskAI from './pages/AskAI'
import PrivacyReport from './pages/PrivacyReport'
export default function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route element={<Layout />}>
          <Route index element={<Issues />} />
          <Route path="logs" element={<LogExplorer />} />
          <Route path="ask" element={<AskAI />} />
          <Route path="privacy" element={<PrivacyReport />} />
        </Route>  
      </Routes>
    </BrowserRouter>
  )
}

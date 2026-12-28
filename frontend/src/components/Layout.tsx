import { useState } from 'react'
import { NavLink, Outlet } from 'react-router'
import type { Session } from '../api'
import { rememberedProject, rememberProject } from '../project'

const links = [
  { to: '/', label: 'Issues' },
  { to: '/logs', label: 'Log explorer' },
  { to: '/ask', label: 'Ask AI' },
  { to: '/privacy', label: 'Privacy Report' },
]

// Sidebar on desktop; stacks on top on phones (w-full, then md:w-56).
type Props = { email: string; projects: Session['projects']; notice: string; onLogout: () => void }

export default function Layout({ email, projects, notice, onLogout }: Props) {
  const [chosen, setChosen] = useState(rememberedProject)
  // The remembered one may be gone, or belong to someone else who used this browser.
  const project = (projects.find((p) => p.name === chosen) ?? projects[0])?.name

  function choose(name: string) {
    rememberProject(name)
    setChosen(name)
  }

  return (
    <div className="flex min-h-screen flex-wrap bg-[#0F1115] font-sans text-gray-200">
      <nav aria-label="Main"
           className="w-full border-b border-[#232733] bg-[#0B0D11] p-4 md:w-56 md:border-b-0 md:border-r">
        <div className="mb-6 px-2 text-lg font-bold text-white">LogSleuth</div>
        {project && (
          <label className="mb-4 block px-2 text-xs text-gray-400">
            Project
            <select value={project} onChange={(e) => choose(e.target.value)}
                    className="mt-1 h-10 w-full rounded-lg border border-[#2F3542] bg-[#161A22] px-2 text-sm text-gray-100">
              {projects.map((p) => <option key={p.name}>{p.name}</option>)}
            </select>
          </label>
        )}
        <ul className="flex gap-1 md:flex-col">
          {links.map((l) => (
            <li key={l.to}>
              <NavLink to={l.to} end
                className={({ isActive }) =>
                  `block rounded-lg px-3 py-2 text-sm ${isActive
                    ? 'bg-[#1E2330] text-white'
                    : 'text-gray-400 hover:bg-[#161A22] hover:text-white'}`}>
                {l.label}
              </NavLink>
            </li>
          ))}
        </ul>
        <div className="mt-4 border-t border-[#232733] px-3 pt-4 text-sm">
          <div className="truncate text-gray-400" title={email}>{email}</div>
          <button type="button" onClick={onLogout}
                  className="mt-1 py-1 text-gray-200 underline-offset-4 hover:underline">
            Sign out
          </button>
          {notice && <p role="alert" className="mt-2 text-red-300">{notice}</p>}
        </div>
      </nav>
      <main className="min-w-0 flex-1 p-6 md:p-8">
        {/* The key starts each page afresh, so nothing from the previous project stays visible. */}
        {project
          ? <Outlet key={project} context={project} />
          : <p className="text-gray-400">You don't have access to any project yet.</p>}
      </main>
    </div>
  )
}

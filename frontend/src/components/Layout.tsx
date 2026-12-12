import { NavLink, Outlet } from 'react-router'

const links = [
  { to: '/', label: 'Issues' },
  { to: '/logs', label: 'Log explorer' },
  { to: '/ask', label: 'Ask AI' },
  { to: '/privacy', label: 'Privacy Report' },
]

// Sidebar on desktop; stacks on top on phones (w-full, then md:w-56).
export default function Layout() {
  return (
    <div className="flex min-h-screen flex-wrap bg-[#0F1115] font-sans text-gray-200">
      <nav aria-label="Main"
           className="w-full border-b border-[#232733] bg-[#0B0D11] p-4 md:w-56 md:border-b-0 md:border-r">
        <div className="mb-6 px-2 text-lg font-bold text-white">LogSleuth</div>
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
      </nav>
      <main className="min-w-0 flex-1 p-6 md:p-8">
        <Outlet />
      </main>
    </div>
  )
}

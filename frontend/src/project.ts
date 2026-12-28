import { useOutletContext } from 'react-router'

// The project chosen in the sidebar. Pages exist only while there is one.
export const useProject = () => useOutletContext<string>()

const KEY = 'logsleuth.project' // only the name, to come back to the same project

export const rememberedProject = () => localStorage.getItem(KEY) ?? ''
export const rememberProject = (name: string) => localStorage.setItem(KEY, name)

import { createRoot } from 'react-dom/client'
import { ProjectsApp } from './projects'
import { AccountPage } from './account'
import './standalone.css'

createRoot(document.getElementById('root')!).render(
  location.pathname === '/account' ? <AccountPage /> : <ProjectsApp />,
)

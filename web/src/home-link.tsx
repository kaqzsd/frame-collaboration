import { ArrowLeft } from 'lucide-react'
import { siteLinks } from './site-routing'
import './home-link.css'

export function HomeLink({ dark = false }: { dark?: boolean }) {
  return <a className={`site-home-link${dark ? ' site-home-link-dark' : ''}`}
    href={siteLinks(location.hostname).home} aria-label="返回主站" title="返回主站">
    <ArrowLeft size={16} aria-hidden="true"/><span>返回主站</span>
  </a>
}

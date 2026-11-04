type SiteLocation = { hostname: string; pathname: string }

const hosts = ['ai.zuichenji.cn', 'pdl.zuichenji.cn', 'projects.zuichenji.cn']

export function siteSection({ hostname, pathname }: SiteLocation): 'ai' | 'shopping' | 'projects' {
  if (pathname === '/projects' || (pathname === '/' && hostname === hosts[2])) return 'projects'
  if (pathname === '/pangdonglai' || (pathname === '/' && hostname === hosts[1])) return 'shopping'
  return 'ai'
}

export function siteLinks(hostname: string) {
  return hosts.includes(hostname)
    ? { home: 'https://zuichenji.cn/', ai: 'https://ai.zuichenji.cn/', shopping: 'https://pdl.zuichenji.cn/', projects: 'https://projects.zuichenji.cn/' }
    : { home: '/', ai: '/', shopping: '/pangdonglai', projects: '/projects' }
}

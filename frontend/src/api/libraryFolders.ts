import { fetchAPI } from './client'

export interface FolderSettings {
  name: string
  relpath: string
  org_id: number | null
  excludes: string[]
}
export interface LibraryFolder extends FolderSettings {
  id: number
  online: boolean
  warning?: string
}
export interface FolderListing {
  entries: {
    name: string
    path: string
    folder: boolean
    size: number
    mtime_ns: number
    library: { state: 'same' | 'changed'; print_file_id: number; model_id: number | null } | null
  }[]
  total: number
  truncated: boolean
}

export const libraryFolders = {
  list: () => fetchAPI<{ configured: boolean; folders: LibraryFolder[] }>('/library/folders', { quiet: true }),
  create: (settings: FolderSettings) => fetchAPI('/library/folders', { method: 'POST', body: JSON.stringify(settings), quiet: true }),
  update: (id: number, settings: FolderSettings) => fetchAPI(`/library/folders/${id}`, { method: 'PATCH', body: JSON.stringify(settings), quiet: true }),
  remove: (id: number) => fetchAPI(`/library/folders/${id}`, { method: 'DELETE', quiet: true }),
  browse: (id: number, path: string, page: number) =>
    fetchAPI<FolderListing>(`/library/folders/${id}/browse?path=${encodeURIComponent(path)}&page=${page}`, { quiet: true }),
  add: (id: number, path: string) =>
    fetchAPI(`/library/folders/${id}/files`, { method: 'POST', body: JSON.stringify({ path }), quiet: true }),
}

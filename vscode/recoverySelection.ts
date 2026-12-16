import { basename } from 'node:path'

interface Uri {
  scheme: string
  authority: string
  fsPath: string
  query?: string
  fragment?: string
}
interface Token {
  isCancellationRequested: boolean
  onCancellationRequested(fn: () => void): { dispose(): void }
}
interface Host {
  workspace: { isTrusted: boolean, workspaceFolders?: { uri: Uri }[] }
  env: { remoteName?: string, uiKind: number }
  UIKind: { Desktop: number }
  ProgressLocation: { Notification: number }
  window: {
    showOpenDialog(options: object): PromiseLike<Uri[] | undefined>
    withProgress<T>(options: object, run: (progress: unknown, token: Token) => Promise<T>): PromiseLike<T>
  }
}

export function local(uri: Uri) {
  return uri.scheme === 'file' && !uri.authority && !uri.query && !uri.fragment &&
    !/^[\\/]{2}/.test(uri.fsPath)
}

export function trustedDesktop(api: Host) {
  return api.workspace.isTrusted && !api.env.remoteName && api.env.uiKind === api.UIKind.Desktop &&
    (api.workspace.workspaceFolders ?? []).every(folder => local(folder.uri))
}

export async function selectRecovery<T>(api: Host, request: AbortController,
  verify: (folder: string, signal: AbortSignal) => Promise<T>) {
  const current = () => !request.signal.aborted && trustedDesktop(api)
  if (!current()) return
  const selection = await api.window.showOpenDialog({
    title: 'Choose a trusted, stable local recovery ID folder',
    openLabel: 'Verify payload', canSelectFiles: false, canSelectFolders: true, canSelectMany: false
  })
  if (!current() || !selection?.length) return
  const uri = selection[0]
  if (selection.length !== 1 || !local(uri) || !/^[a-f0-9]{32}$/.test(basename(uri.fsPath))) {
    throw new Error('Invalid recovery selection')
  }
  return api.window.withProgress({
    location: api.ProgressLocation.Notification, title: 'Verifying recovery payload', cancellable: true
  }, async (_, token) => {
    const listener = token.onCancellationRequested(() => request.abort())
    try {
      if (token.isCancellationRequested) request.abort()
      if (!current()) return
      const rows = await verify(uri.fsPath, request.signal)
      if (token.isCancellationRequested) request.abort()
      if (current()) return rows
    } finally {
      listener.dispose()
    }
  })
}

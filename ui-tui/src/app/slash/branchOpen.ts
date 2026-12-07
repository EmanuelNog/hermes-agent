import { t } from '../../i18n/runtime.js'
import { looksLikeTmuxPane, openForkWindow } from '../../lib/tmuxWindow.js'
import { getUiState } from '../uiStore.js'

import type { SlashRunCtx } from './types.js'

/**
 * `--here` on `/branch` (and its `/fork` alias): branch, but switch THIS window onto the child
 * instead of opening a tmux window — the same meaning the messaging gateways give the flag.
 */
export function parseBranchArg(arg: string): { here: boolean; name: string } {
  const parts = arg.trim().split(/\s+/).filter(Boolean)

  return { here: parts.includes('--here'), name: parts.filter(part => part !== '--here').join(' ') }
}

/**
 * Land a freshly created branch. Inside tmux the fork opens in its own window and this window
 * stays on the parent (the messaging gateways' new-thread shape); everywhere else — or when the
 * tmux server cannot be reached — the view switches in place, as it always has.
 */
export async function openBranchedSession(
  ctx: SlashRunCtx,
  child: string,
  title: string,
  { checkView = true, here = false }: { checkView?: boolean; here?: boolean } = {}
): Promise<void> {
  const opened = here ? null : await openForkWindow({ cwd: getUiState().info?.cwd, sessionId: child, title })

  if (opened?.ok) {
    if (!ctx.stale()) {
      ctx.transcript.sys(t('slashCmd.session.branch.branchedWindow', title))
    }

    return
  }

  await ctx.session.resumeById(child)

  // The canonical resume repaints the transcript and moves the view: print after it, and only while
  // the child is still the view's session, or a newer reset wipes the line. The legacy
  // `session.branch` reply prints its own confirmation regardless (its contract, main's shape).
  if (checkView && getUiState().sid !== child) {
    return
  }

  ctx.transcript.sys(t('slashCmd.session.branch.branched', title))

  if (!opened) {
    return
  }

  // A tmux pane whose server this process cannot reach (sudo strips $TMUX, or tmux itself failed):
  // say so instead of silently landing the fork here.
  const reason =
    opened.reason === 'failed'
      ? opened.error
      : looksLikeTmuxPane()
        ? '$TMUX is unset — this TUI cannot reach the tmux server'
        : null

  if (reason) {
    ctx.transcript.sys(t('slashCmd.session.branch.tmuxUnavailable', reason))
  }
}

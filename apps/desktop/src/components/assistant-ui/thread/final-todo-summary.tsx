import { useAuiState } from '@assistant-ui/react'
import { useMemo, useState } from 'react'

import { StatusPendingIcon } from '@/components/chat/status-pending-icon'
import { StatusRow } from '@/components/chat/status-row'
import { Codicon } from '@/components/ui/codicon'
import { DisclosureCaret } from '@/components/ui/disclosure-caret'
import { GlyphSpinner } from '@/components/ui/glyph-spinner'
import { useI18n } from '@/i18n'
import { accumulatedSessionTodos, type TodoItem, type TodoStatus, todoTree } from '@/lib/todos'
import { cn } from '@/lib/utils'

// Same glyph language as the composer status stack, so a finished checklist at
// the foot of the transcript reads as the same list the user watched fill in.
const STATUS_GLYPHS: Record<Exclude<TodoStatus, 'in_progress' | 'pending'>, { icon: string; tone: string }> = {
  cancelled: { icon: 'circle-slash', tone: 'text-muted-foreground/45' },
  completed: { icon: 'pass-filled', tone: 'text-emerald-500/80' }
}

function leadingGlyph(status: TodoStatus, runningLabel: string) {
  if (status === 'pending') {
    return <StatusPendingIcon />
  }

  if (status === 'in_progress') {
    return (
      <GlyphSpinner
        ariaLabel={runningLabel}
        className="text-[0.85rem] leading-none text-muted-foreground/80"
        spinner="braille"
      />
    )
  }

  const glyph = STATUS_GLYPHS[status]

  return <Codicon className={glyph.tone} name={glyph.icon} size="0.8rem" />
}

/**
 * A durable copy of the session's task list anchored to the turn that wrote
 * it. The live checklist lives in the composer status stack and is dropped
 * shortly after a turn finishes; this reads the todo tool parts persisted in
 * the transcript instead, so it survives completion and reloads. A later turn
 * added below leaves the card with its own turn, so it moves up with that turn
 * instead of following the tail. Renders nothing until the transcript actually
 * contains a list.
 */
export function FinalTodoSummary() {
  const { t } = useI18n()
  const [collapsed, setCollapsed] = useState(false)

  // Return a stable string from the selector (not a fresh parsed array) so
  // streaming token updates that don't touch the checklist never re-render
  // this card. Accumulate every task the transcript has ever recorded, so a
  // completed item that a later, shorter write drops still stays on the
  // checklist — only its status glyph changes.
  const todosJson = useAuiState(state => {
    const todos = accumulatedSessionTodos(state.thread.messages)

    return todos ? JSON.stringify(todos) : ''
  })

  const todos = useMemo<TodoItem[] | null>(() => (todosJson ? (JSON.parse(todosJson) as TodoItem[]) : null), [todosJson])

  if (!todos || todos.length === 0) {
    return null
  }

  const done = todos.filter(item => item.status === 'completed').length
  const rows = todoTree(todos)
  const progress = t.statusStack.todos(done, todos.length)

  return (
    <div className="my-3 overflow-hidden rounded-lg border border-border/70 bg-background/40" data-slot="aui_final-todos">
      <button
        aria-expanded={!collapsed}
        className="flex w-full items-center gap-1.5 px-2.5 py-1.5 text-left text-xs text-muted-foreground/90 transition-colors hover:text-foreground"
        onClick={() => setCollapsed(value => !value)}
        type="button"
      >
        <DisclosureCaret className="shrink-0" open={!collapsed} size="1em" />
        <Codicon className="shrink-0 text-muted-foreground/70" name="checklist" size="0.9rem" />
        <span className="min-w-0 flex-1 truncate">{progress}</span>
      </button>
      {!collapsed && (
        <div className="border-t border-border/50 px-2 py-1.5">
          {rows.map(([item, depth]) => (
            <StatusRow depth={Math.min(depth, 4)} key={item.id} leading={leadingGlyph(item.status, t.statusStack.running)}>
              <span
                className={cn(
                  'min-w-0 flex-1 truncate text-[0.73rem] leading-5',
                  item.status === 'completed' || item.status === 'cancelled'
                    ? 'text-muted-foreground/75'
                    : 'text-foreground/92'
                )}
              >
                {item.content}
              </span>
            </StatusRow>
          ))}
        </div>
      )}
    </div>
  )
}

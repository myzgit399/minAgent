import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, expect, it } from 'vitest'

import { $backgroundStatusBySession } from '@/store/composer-status'
import { $goalsBySession } from '@/store/goals'
import { $sessionControlBySession } from '@/store/session-control'
import { $subagentsBySession } from '@/store/subagents'
import { $todosBySession, clearSessionTodos } from '@/store/todos'

import { QueuePanel } from '../queue-panel'

import { ComposerStatusStack } from './index'

const noop = () => {}

const queue = (parked: boolean) => (
  <QueuePanel
    busy
    editingId={null}
    entries={[{ attachments: [], id: 'queued', queuedAt: 1, text: 'Queued request' }]}
    onDelete={noop}
    onEdit={noop}
    onResume={noop}
    onSendNow={noop}
    parked={parked}
  />
)

const stack = (parked = false) => (
  <MemoryRouter>
    <ComposerStatusStack queue={queue(parked)} sessionId="owner" />
  </MemoryRouter>
)

afterEach(() => {
  cleanup()
  $backgroundStatusBySession.set({})
  $goalsBySession.set({})
  $sessionControlBySession.set({})
  $subagentsBySession.set({})
  $todosBySession.set({})
  clearSessionTodos('owner')
})

it('does not render a task list from the todo store — those live at the end of the transcript', () => {
  $todosBySession.set({ owner: [{ id: 'todo', content: 'Visible todo', status: 'in_progress' }] })
  render(stack())

  expect(screen.queryByText('Visible todo')).toBeNull()
  expect(screen.queryByRole('button', { name: /Tasks 0\/1/ })).toBeNull()
})

it('starts structured goals collapsed and preserves manual queue expansion when parked', () => {
  $sessionControlBySession.set({
    owner: {
      capability: 'supported',
      error: null,
      loading: false,
      pendingAction: null,
      snapshot: {
        goal: {
          title: 'Structured goal',
          status: 'active',
          max_turns: 20,
          turns_used: 1,
          subgoals: ['Criterion'],
          gates: [],
          contract: { outcome: '', verification: '', boundaries: '', constraints: '', stop_when: '' }
        },
        heartbeat: null,
        loop: null,
        revision: '1',
        updated_at: 1
      }
    }
  })
  const view = render(stack())
  const goal = screen.getByRole('button', { name: /Goal active/ })
  expect(goal.getAttribute('aria-expanded')).toBe('false')
  expect(screen.queryByText('Criterion')).toBeNull()
  fireEvent.click(goal)
  expect(screen.getByText('Criterion')).toBeTruthy()

  const queued = screen.getByRole('button', { name: /1 queued/i })
  fireEvent.click(queued)
  expect(screen.getByText('Queued request')).toBeTruthy()
  view.rerender(stack(true))
  expect(screen.getByText('Queued request')).toBeTruthy()
})

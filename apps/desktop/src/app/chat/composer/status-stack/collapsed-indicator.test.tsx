import { cleanup, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'

import { $todosBySession } from '@/store/todos'

import { ComposerStatusStack } from './index'

describe('ComposerStatusStack no longer mirrors the task list', () => {
  beforeAll(() => {
    vi.stubGlobal(
      'ResizeObserver',
      class {
        disconnect() {}
        observe() {}
      }
    )
  })

  afterEach(() => {
    cleanup()
    $todosBySession.set({})
  })

  it('shows no todo group, label, indicator, or items for a running or finished list', () => {
    for (const status of ['in_progress', 'completed'] as const) {
      $todosBySession.set({
        'session-1': [{ content: 'Wire the status stack', id: '1', status }]
      })

      render(
        <MemoryRouter>
          <ComposerStatusStack queue={null} sessionId="session-1" />
        </MemoryRouter>
      )

      expect(screen.queryByText('Wire the status stack')).toBeNull()
      expect(screen.queryByRole('button', { name: /Tasks 0\/1|Tasks 1\/1/ })).toBeNull()
      expect(screen.queryByRole('status')).toBeNull()

      cleanup()
    }
  })
})

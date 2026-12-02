import { AssistantRuntimeProvider, type ThreadMessage, useExternalStoreRuntime } from '@assistant-ui/react'
import { act, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it } from 'vitest'

import { stubThreadEnvironment, stubThreadViewportSize } from '../test-utils'

import { Thread } from '.'

stubThreadEnvironment()
stubThreadViewportSize()

const createdAt = new Date('2026-08-01T00:00:00.000Z')

function todoToolMessage(todos: { content: string; id: string; status: string }[]): ThreadMessage {
  return {
    id: 'todos',
    role: 'assistant',
    content: [
      {
        type: 'tool-call',
        toolCallId: 'todos-1',
        toolName: 'todo_list',
        args: { todos },
        result: { todos, revision: 1 }
      }
    ],
    status: { type: 'complete', reason: 'stop' },
    createdAt,
    metadata: { unstable_state: null, unstable_annotations: [], unstable_data: [], steps: [], custom: {} }
  } as unknown as ThreadMessage
}

function userMessage(text: string): ThreadMessage {
  return {
    id: `u-${text}`,
    role: 'user',
    content: [{ type: 'text', text }],
    createdAt,
    metadata: { custom: {} }
  } as unknown as ThreadMessage
}

function Harness({ messages }: { messages: ThreadMessage[] }) {
  const runtime = useExternalStoreRuntime<ThreadMessage>({ isRunning: false, messages, onNew: async () => {} })

  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <Thread />
    </AssistantRuntimeProvider>
  )
}

const todos = [
  { content: 'First step', id: 'a', status: 'completed' },
  { content: 'Second step', id: 'b', status: 'in_progress' },
  { content: 'Third step', id: 'c', status: 'pending' }
]

describe('FinalTodoSummary', () => {
  beforeEach(() => window.localStorage.clear())

  it('renders the final task list at the end of the transcript', async () => {
    render(<Harness messages={[userMessage('do things'), todoToolMessage(todos)]} />)

    await waitFor(() => expect(screen.getByText(/Tasks 1\/3/)).toBeTruthy())
    expect(screen.getByText('First step')).toBeTruthy()
    expect(screen.getByText('Second step')).toBeTruthy()
    expect(screen.getByText('Third step')).toBeTruthy()
  })

  it('renders nothing when the transcript has no todo tool parts', async () => {
    const { container } = render(<Harness messages={[userMessage('hello')]} />)

    await act(async () => {
      await new Promise<void>(resolve => window.setTimeout(resolve, 0))
    })

    expect(container.querySelector('[data-slot="aui_final-todos"]')).toBeNull()
  })

  it('shows the last list in the transcript when multiple todo writes exist', async () => {
    const earlier = [{ content: 'Old task', id: 'old', status: 'pending' }]
    const latest = [
      { content: 'Done task', id: 'd', status: 'completed' },
      { content: 'Final task', id: 'e', status: 'completed' }
    ]
    const earlierMessage = { ...todoToolMessage(earlier), id: 'todos-old' } as ThreadMessage

    render(<Harness messages={[earlierMessage, userMessage('more'), todoToolMessage(latest)]} />)

    await waitFor(() => expect(screen.getByText(/Tasks 2\/2/)).toBeTruthy())
    expect(screen.getByText('Done task')).toBeTruthy()
    expect(screen.getByText('Final task')).toBeTruthy()
    expect(screen.queryByText('Old task')).toBeNull()
  })
})

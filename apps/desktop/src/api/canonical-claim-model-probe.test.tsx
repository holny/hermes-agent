// Local investigation of #141027: the actual picker hook through the canonical client adapter.
import { JsonRpcGatewayClient } from '@hermes/shared'
import { QueryClient } from '@tanstack/react-query'
import { act, cleanup, renderHook } from '@testing-library/react'
import { afterEach, expect, test, vi } from 'vitest'

import { useModelControls } from '@/app/session/hooks/use-model-controls'
import { $activeSessionId, $currentModel, $currentProvider, setCurrentModel, setCurrentProvider } from '@/store/session'

import { HermesGateway } from './client'

vi.mock('@/store/confirm', () => ({ confirm: vi.fn() }))
vi.mock('@/store/notifications', () => ({ dismissNotification: vi.fn(), notify: vi.fn(), notifyError: vi.fn() }))
vi.mock('@/hermes', () => ({ getGlobalModelInfo: vi.fn(), setApiRequestProfile: vi.fn(), setGlobalModel: vi.fn() }))

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  $activeSessionId.set(null)
})

test('busy canonical picker paints the queued model without waiting for session.info or turn completion', async () => {
  const sent: Array<{ method: string, params: Record<string, unknown> }> = []
  vi.spyOn(JsonRpcGatewayClient.prototype, 'connect').mockResolvedValue()
  vi.spyOn(JsonRpcGatewayClient.prototype, 'request').mockImplementation(async (method, raw) => {
    const params = raw as Record<string, unknown>
    sent.push({ method, params })
    if (method === 'session.mutate') {
      return { session_id: 's', operation: 'model', status: 'deferred', model: 'picked', revision: 4 } as never
    }
    return { session_id: 's', revision: 3, execution_generation: 2, running: true, messages: [],
      info: { model: 'frozen', provider: 'custom' } } as never
  })
  const client = new HermesGateway()
  const queryClient = new QueryClient()
  const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
  try {
    await client.connect('ws://localhost/api/ws?native_dial=fixture&ticket=fixture')
    await client.request('session.resume', { session_id: 's' })
    sent.length = 0
    $activeSessionId.set('s')
    setCurrentModel('frozen')
    setCurrentProvider('custom')
    const hook = renderHook(() => useModelControls({ queryClient,
      requestGateway: client.request.bind(client) }))
    await act(async () => {
      expect(await hook.result.current.selectModel({ model: 'picked', provider: 'custom' })).toBe(true)
    })
    expect(sent).toEqual([{ method: 'session.mutate', params: expect.objectContaining({
      session_id: 's', operation: 'model', payload: { model: 'picked', provider: 'custom' },
      expected_revision: 3, expected_generation: 2,
    }) }])
    expect($currentModel.get()).toBe('picked')
    expect($currentProvider.get()).toBe('custom')
    expect(invalidate).not.toHaveBeenCalled()
  } finally {
    client.close()
    queryClient.clear()
  }
})

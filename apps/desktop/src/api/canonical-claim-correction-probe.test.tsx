// Local investigation of #149598: real prompt actions -> real canonical client -> control frame.
import { JsonRpcGatewayClient } from '@hermes/shared'
import { cleanup } from '@testing-library/react'
import { afterEach, expect, test, vi } from 'vitest'

import { actRender, Harness, type HarnessHandle } from '@/app/session/hooks/use-prompt-actions/index-test-utils'

import { HermesGateway } from './client'

afterEach(() => { cleanup(); vi.restoreAllMocks() })

test.each([
  ['interrupt', 'session.redirect', 'redirected'],
  ['steer', 'session.steer', 'queued'],
] as const)('the current %s action reaches %s without a FIFO prompt', async (mode, method, status) => {
  const sent: Array<{ method: string, params: Record<string, unknown> }> = []
  vi.spyOn(JsonRpcGatewayClient.prototype, 'connect').mockResolvedValue()
  vi.spyOn(JsonRpcGatewayClient.prototype, 'request').mockImplementation(async (verb, raw) => {
    const params = raw as Record<string, unknown>
    sent.push({ method: verb, params })
    if (verb === method) {
      return { status, text: params.text, execution_generation: 7 } as never
    }
    return { session_id: 's', stored_session_id: 's', revision: 3, execution_generation: 7,
      running: true, messages: [], info: {} } as never
  })
  const client = new HermesGateway()
  try {
    await client.connect('ws://localhost/api/ws?native_dial=fixture&ticket=fixture')
    await client.request('session.resume', { session_id: 's' })
    sent.length = 0
    let handle!: HarnessHandle
    await actRender(<Harness activeSessionId="s" storedSessionId="s"
      onReady={h => { handle = h }} refreshSessions={async () => {}}
      requestGateway={client.request.bind(client)} />)
    const redirect = handle.redirectPrompt as (text: string, mode: 'interrupt' | 'steer') => Promise<boolean>
    expect(await redirect('FOLLOWUP before turn completion', mode)).toBe(true)
    expect(sent).toEqual([{ method, params: {
      session_id: 's', text: 'FOLLOWUP before turn completion', execution_generation: 7,
    } }])
  } finally {
    client.close()
  }
})

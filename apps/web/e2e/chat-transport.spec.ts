import { expect, test } from 'playwright/test'

import { button, send, textbox } from './chat-proof'

const otherId = '22222222-2222-4222-8222-222222222222'
const frame = (kind: string, data: object) =>
  `event: ${kind}\ndata: ${JSON.stringify(data)}\n\n`

for (const fault of [
  'mime suffix',
  'wrong request',
  'wrong reply',
  'wrong exchange',
  'old revision',
  'writing terminal',
  'conflicting terminal',
  'trailing partial frame',
  'missing terminal',
  'delta before accepted',
  'duplicate accepted',
  'old acceptance',
  'skipped acceptance',
  'skipped revision',
  'conflicting delta',
] as const) {
  test(`recovers the saved answer after ${fault}`, async ({
    page,
  }, testInfo) => {
    let snapshot = { revision: 0, exchanges: [] as object[] }
    let reads = 0
    let sends = 0
    await page.route('**/api/chat/current', async (route) => {
      reads += 1
      await route.fulfill({ json: snapshot })
    })
    await page.route('**/api/chat/turns', async (route) => {
      sends += 1
      const command = route.request().postDataJSON()
      const request_id = command.request_id as string
      const exchange = {
        id: request_id,
        message: command.message,
        reply: {
          id: request_id,
          text: 'Recovered Knicks answer.',
          status: 'complete',
        },
      }
      snapshot = { revision: 2, exchanges: [exchange] }
      const accepted = frame('accepted', {
        request_id,
        exchange_id: request_id,
        revision: fault === 'old acceptance' ? 0 : 1,
      })
      const forged = {
        revision: fault === 'old revision' ? 0 : 2,
        exchanges: [
          {
            ...exchange,
            id: fault === 'wrong exchange' ? otherId : request_id,
            reply: {
              id: fault === 'wrong reply' ? otherId : request_id,
              text: 'Untrusted terminal answer.',
              status: fault === 'writing terminal' ? 'writing' : 'complete',
            },
          },
        ],
      }
      let body =
        accepted +
        frame('settled', {
          request_id: fault === 'wrong request' ? otherId : request_id,
          snapshot: forged,
        })
      if (fault === 'conflicting terminal')
        body += frame('recovery', {
          request_id,
          code: 'fenced',
          retryable: false,
        })
      if (fault === 'trailing partial frame') body += 'event: delta\ndata: {'
      if (fault === 'missing terminal') body = accepted
      if (fault === 'delta before accepted')
        body = frame('delta', { request_id, text: 'Wrong order.' }) + body
      if (fault === 'duplicate accepted') body = accepted + body
      if (fault === 'skipped acceptance') {
        body =
          frame('accepted', {
            request_id,
            exchange_id: request_id,
            revision: 3,
          }) +
          frame('settled', { request_id, snapshot: { ...forged, revision: 4 } })
      }
      if (fault === 'skipped revision')
        body =
          accepted +
          frame('settled', {
            request_id,
            snapshot: { ...forged, revision: 4 },
          })
      if (fault === 'conflicting delta')
        body =
          accepted +
          frame('delta', { request_id, text: 'A different answer.' }) +
          frame('settled', { request_id, snapshot: forged })
      await route.fulfill({
        contentType:
          fault === 'mime suffix'
            ? 'text/event-stream-not-really'
            : 'text/event-stream; charset=utf-8',
        body,
      })
    })
    await page.goto('/')
    await send(page, 'Who gives the Knicks an edge?')
    await expect(page.getByText('Recovered Knicks answer.')).toBeVisible()
    await expect(page.getByText('Untrusted terminal answer.')).toHaveCount(0)
    expect(reads).toBeGreaterThan(0)
    await textbox(page).fill('Keep this separate draft')
    await page.reload()
    await expect(page.getByText('Recovered Knicks answer.')).toBeVisible()
    await expect(textbox(page)).toHaveValue('Keep this separate draft')
    expect(sends).toBe(1)
    await button(page, 'New chat').click()
    await expect(page.getByText('Recovered Knicks answer.')).toHaveCount(0)
    await page.screenshot({
      path: testInfo.outputPath('recovered-new-chat.png'),
    })
  })
}

test('accepts a settled replay without an accepted event', async ({ page }) => {
  let reads = 0
  await page.route('**/api/chat/current', async (route) => {
    reads += 1
    await route.abort()
  })
  await page.route('**/api/chat/turns', async (route) => {
    const command = route.request().postDataJSON()
    await route.fulfill({
      contentType: 'Text/Event-Stream; charset=utf-8',
      body: frame('settled', {
        request_id: command.request_id,
        snapshot: {
          revision: 2,
          exchanges: [
            {
              id: command.request_id,
              message: command.message,
              reply: {
                id: command.request_id,
                status: 'complete',
                text: 'A replayed Knicks take.',
              },
            },
          ],
        },
      }),
    })
  })
  await page.goto('/')
  await send(page, 'Give me a Knicks take')
  await expect(page.getByText('A replayed Knicks take.')).toBeVisible()
  expect(reads).toBe(0)
})

import { type Page, expect, test } from 'playwright/test'

const composer = (page: Page) =>
  page.getByRole('textbox', { name: 'Message KnicksIQ' })
const exchanges = (page: Page) =>
  page.getByRole('article', { name: 'Chat exchange', exact: true })

type Command = {
  kind: 'message' | 'retry'
  request_id: string
  exchange_id?: string
}
type Snapshot = {
  revision: number
  exchanges: {
    id: string
    message: string
    reply: { id: string; status: string; text: string; reason?: string }
  }[]
}

test('provider-off chat stays honest through retry, refresh, keyboard, and New chat', async ({
  page,
}, testInfo) => {
  const commands: Command[] = []
  const tokens: string[] = []
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  page.on('request', (request) => {
    if (
      new URL(request.url()).pathname !== '/api/chat/turns' ||
      request.method() !== 'POST'
    )
      return
    commands.push(request.postDataJSON() as Command)
    tokens.push(request.headers()['x-chat-token'])
  })
  await page.goto('/')
  await expect(composer(page)).toBeVisible()
  await expect(
    page.getByRole('button', { name: 'Send message', exact: true })
  ).toBeDisabled()
  await expect(
    page.getByRole('button', {
      name: 'Are we contenders this season?',
      exact: true,
    })
  ).toBeVisible()
  await expect(page.getByRole('navigation')).toHaveCount(0)
  await expect(
    page.getByRole('link', { name: /archive|games|reports|sources|evidence/i })
  ).toHaveCount(0)

  await composer(page).fill('Give me your Knicks take.')
  await composer(page).press('Shift+Enter')
  await composer(page).pressSequentially('What makes you say that?')
  const question = 'Give me your Knicks take.\nWhat makes you say that?'
  await expect(composer(page)).toHaveValue(question)
  expect(commands).toHaveLength(0)
  await composer(page).press('Enter')
  await expect(
    page.getByRole('button', { name: 'Retry reply', exact: true })
  ).toBeVisible()
  await expect(exchanges(page)).toHaveCount(1)
  await expect(exchanges(page)).toContainText(question)
  await expect(exchanges(page)).toContainText(
    'Reply interrupted. You can try again.'
  )
  await expect(composer(page)).toBeFocused()
  expect(commands).toHaveLength(1)
  expect(commands[0].kind).toBe('message')

  const snapshot = async (): Promise<Snapshot> => {
    const response = await page.request.get('/api/chat/current', {
      headers: { 'X-Chat-Token': tokens[tokens.length - 1] },
    })
    expect(response.status()).toBe(200)
    return response.json() as Promise<Snapshot>
  }
  const first = await snapshot()
  expect(first.exchanges).toHaveLength(1)
  expect(first.exchanges[0].reply).toMatchObject({
    status: 'interrupted',
    text: '',
    reason: 'unavailable',
  })
  await expect(page.locator('.assistant-message')).toHaveText('KnicksIQ.')

  await page.getByRole('button', { name: 'Retry reply', exact: true }).focus()
  await page.keyboard.press('Enter')
  await expect.poll(() => commands.length).toBe(2)
  await expect(
    page.getByRole('button', { name: 'Retry reply', exact: true })
  ).toBeVisible()
  const retried = await snapshot()
  expect(commands[1]).toMatchObject({
    kind: 'retry',
    exchange_id: first.exchanges[0].id,
  })
  expect(commands[1].request_id).not.toBe(commands[0].request_id)
  expect(tokens[1]).toBe(tokens[0])
  expect(retried.exchanges).toHaveLength(1)
  expect(retried.exchanges[0].id).toBe(first.exchanges[0].id)
  expect(retried.exchanges[0].reply.id).not.toBe(first.exchanges[0].reply.id)
  expect(retried.exchanges[0].reply).toMatchObject({
    status: 'interrupted',
    text: '',
    reason: 'unavailable',
  })
  expect(retried.revision).toBeGreaterThan(first.revision)
  await expect(exchanges(page)).toHaveCount(1)

  await composer(page).fill('Keep this draft after refresh')
  await page.reload()
  await expect(composer(page)).toHaveValue('Keep this draft after refresh')
  await expect(
    page.getByRole('button', { name: 'Retry reply', exact: true })
  ).toBeVisible()
  await expect(exchanges(page)).toHaveCount(1)
  expect(await snapshot()).toEqual(retried)
  expect(commands).toHaveLength(2)

  await page.getByRole('button', { name: 'More options', exact: true }).focus()
  await page.keyboard.press('Enter')
  await expect(
    page.getByRole('menuitem', { name: 'Privacy', exact: true })
  ).toBeVisible()
  await expect(
    page.getByRole('menuitem', { name: 'Terms', exact: true })
  ).toBeVisible()
  await expect(
    page.getByRole('menuitem', { name: 'Feedback', exact: true })
  ).toBeVisible()
  await page.keyboard.press('Escape')
  await page.getByRole('button', { name: 'New chat', exact: true }).focus()
  await page.keyboard.press('Enter')
  await expect(exchanges(page)).toHaveCount(0)
  await expect(composer(page)).toHaveValue('')
  await expect(composer(page)).toBeFocused()
  await page.reload()
  await expect(
    page.getByRole('heading', {
      name: 'All Knicks. What’s your take?',
      exact: true,
    })
  ).toBeVisible()
  await expect(exchanges(page)).toHaveCount(0)
  await expect(composer(page)).toHaveValue('')
  await composer(page).fill('Who is your favorite Knicks player?')
  await composer(page).press('Enter')
  await expect(
    page.getByRole('button', { name: 'Retry reply', exact: true })
  ).toBeVisible()
  expect(commands).toHaveLength(3)
  expect(commands[2].kind).toBe('message')
  expect(tokens[2]).not.toBe(tokens[0])
  const fresh = await snapshot()
  expect(fresh.exchanges).toHaveLength(1)
  expect(fresh.exchanges[0].message).toBe('Who is your favorite Knicks player?')
  expect(fresh.exchanges[0].id).not.toBe(first.exchanges[0].id)
  expect(fresh.exchanges[0].reply).toMatchObject({
    status: 'interrupted',
    text: '',
    reason: 'unavailable',
  })
  await expect(page.getByText(question, { exact: false })).toHaveCount(0)
  expect(errors).toEqual([])
  await testInfo.attach('provider-off-snapshots', {
    body: JSON.stringify({ first, retried, fresh }, null, 2),
    contentType: 'application/json',
  })
})

test('retired pages return to chat and retired API paths never serve records', async ({
  page,
  request,
}, testInfo) => {
  const archiveRequests: string[] = []
  page.on('request', (request) => {
    const path = new URL(request.url()).pathname
    if (
      ['fetch', 'xhr'].includes(request.resourceType()) &&
      /\/(games|players|teams|reports|analysis|archive|sources)(\/|$)/.test(
        path
      )
    ) {
      archiveRequests.push(path)
    }
  })
  for (const path of [
    '/games',
    '/games/0022500001',
    '/players',
    '/teams',
    '/reports',
    '/reports/example',
    '/analysis',
    '/analyst',
    '/archive',
    '/sources.html',
  ]) {
    await page.goto(path)
    await expect(page).toHaveURL(
      new URL('/', testInfo.project.use.baseURL).href
    )
    await expect(composer(page)).toBeVisible()
    await expect(
      page.getByRole('heading', { name: /archive|reports|sources|evidence/i })
    ).toHaveCount(0)
  }
  expect(archiveRequests).toEqual([])
  const statuses: { origin: string; path: string; status: number }[] = []
  for (const path of [
    '/games',
    '/players',
    '/teams',
    '/reports',
    '/analysis',
    '/api/games',
    '/api/reports',
  ]) {
    for (const [origin, url] of [
      ['direct-api', `${process.env.KNICKSIQ_LIVE_API_URL}${path}`],
      ['nginx-api', new URL(`/api${path}`, testInfo.project.use.baseURL).href],
    ]) {
      const response = await request.get(url, {
        headers: { 'X-Forwarded-Proto': 'https' },
        maxRedirects: 0,
      })
      statuses.push({ origin, path, status: response.status() })
      expect(
        [404, 405, 410],
        `${origin} ${path} must not expose archive records`
      ).toContain(response.status())
      const body = await response.text()
      expect(body).not.toMatch(
        /"(?:game_id|player_id|possessions|reports)"\s*:/
      )
    }
  }
  await testInfo.attach('retired-route-statuses', {
    body: JSON.stringify(statuses, null, 2),
    contentType: 'application/json',
  })
})

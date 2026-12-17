import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { existsSync, mkdtempSync, readFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

const setup = JSON.parse(readFileSync(0, 'utf8'))
const profile = mkdtempSync(join(tmpdir(), 'traveller-recovery-'))
const browser = spawn(setup.chrome, [
  '--headless=new', '--disable-gpu', '--no-first-run', '--remote-debugging-port=0',
  '--user-data-dir=' + profile, 'about:blank',
], { stdio: 'ignore', windowsHide: true })

async function waitFor(probe, label, attempts = 180) {
  for (let attempt = 0; attempt < attempts; attempt++) {
    const result = await probe()
    if (result) return result
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  throw new Error('Browser did not reach ' + label)
}

let socket
try {
  const portFile = join(profile, 'DevToolsActivePort')
  const port = await waitFor(() => existsSync(portFile) && readFileSync(portFile, 'utf8').split('\n')[0], 'DevTools')
  const [page] = await (await fetch('http://127.0.0.1:' + port + '/json/list')).json()
  socket = new WebSocket(page.webSocketDebuggerUrl)
  await new Promise(resolve => socket.addEventListener('open', resolve, { once: true }))
  let sequence = 0
  function command(method, params = {}) {
    return new Promise((resolve, reject) => {
      const id = ++sequence
      const listener = event => {
        const message = JSON.parse(event.data)
        if (message.id !== id) return
        socket.removeEventListener('message', listener)
        if (message.error) reject(message.error)
        else resolve(message.result)
      }
      socket.addEventListener('message', listener)
      socket.send(JSON.stringify({ id, method, params }))
    })
  }
  async function evaluate(expression) {
    const response = await command('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true })
    if (response.exceptionDetails) throw Error(response.exceptionDetails.exception?.description ?? response.exceptionDetails.text)
    return response.result.value
  }
  const pageText = text => waitFor(() => evaluate('document.body?.innerText.includes(' + JSON.stringify(text) + ')'), text)
  const click = label => waitFor(() => evaluate(`(() => {
    const control = Array.from(document.querySelectorAll('button,summary,a')).find(control =>
      (control.getAttribute('aria-label') || control.textContent.trim()) === ${JSON.stringify(label)}
      && control.getClientRects().length && !control.disabled)
    if (!control) return false
    control.click()
    return true
  })()`), label)
  const field = (label, value) => evaluate(`(() => {
    const label = Array.from(document.querySelectorAll('label')).find(label =>
      label.textContent.includes(${JSON.stringify(label)}) && label.getClientRects().length)
    const field = label?.querySelector('input,select')
    if (!field) throw Error('Missing form field')
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(field), 'value').set.call(field, ${JSON.stringify(value)})
    field.dispatchEvent(new Event(field.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true }))
  })()`)
  const posts = []
  socket.addEventListener('message', event => {
    const {method, params} = JSON.parse(event.data)
    if (method === 'Network.requestWillBeSent' && params.request.method === 'POST') {
      posts.push(new URL(params.request.url).pathname)
    }
  })
  await command('Network.enable')
  await command('Network.setBlockedURLs', { urls: ['https://tile.openstreetmap.org/*'] })
  await command('Page.navigate', { url: setup.origin })
  await pageText('Start planning')
  const tripId = () => waitFor(() => evaluate('location.pathname.match(/^[/]trips[/]([a-f0-9-]+)$/)?.[1]'), 'trip URL')
  await click('Start conversation')
  await click('Jaipur by train')
  await click('Send trip idea')
  const conversationTrip = await tripId()
  await pageText('Trip conversation')
  assert(posts.some(path => path.endsWith('/' + conversationTrip + '/messages')))

  await command('Page.navigate', { url: setup.origin })
  await click('Start planning')
  await field('Destination', setup.requirements.destination)
  await click('Open questionnaire')
  const trip = await tripId()
  assert.notEqual(trip, conversationTrip)
  const patched = await evaluate(`fetch('/api/v1/trips/${trip}', {
    method: 'PATCH', headers: {'Content-Type': 'application/json', 'X-Traveller-CSRF': '1'},
    body: JSON.stringify({requirements: ${JSON.stringify(setup.requirements)}})
  }).then(response => response.status)`)
  assert.equal(patched, 200)
  await command('Page.reload')
  await click('Review my trip')
  await click('Confirm my trip')
  await click('Local travel estimates')
  await field('Which public transport service', 'metro')
  await field('Rides per traveller per day', '2')
  await click('Generate itinerary')
  await waitFor(async () => {
    const state = await evaluate('document.body?.innerText')
    if (state?.includes('Generation could not finish')) throw Error(state.slice(-1500))
    return state?.includes('Which destination did you mean?')
  }, 'destination clarification', 550).catch(async error => {
    throw Error(error.message + ': ' + await evaluate('document.body?.innerText.slice(-1500)'))
  })
  const clicked = await evaluate(`(() => {
    const candidate = Array.from(document.querySelectorAll('button.candidate'))
      .find(button => button.textContent.includes('Karnataka'))
    if (!candidate || candidate.disabled) return false
    candidate.click()
    candidate.click()
    return true
  })()`)
  assert(clicked, 'Expected the verified Karnataka alternative to be selectable')

  try {
    await waitFor(async () => {
      const failed = await evaluate('document.body?.innerText.includes("Generation could not finish")')
      if (failed) throw Error(await evaluate('document.body.innerText.slice(-1800)'))
      return evaluate('location.pathname.endsWith("/itinerary")')
    }, 'saved itinerary', 650)
  } catch (error) {
    console.error(await evaluate('document.body?.innerText.slice(-1800)'))
    throw error
  }
  for (const width of [1366, 390]) {
    await command('Emulation.setDeviceMetricsOverride', {width, height: 900, deviceScaleFactor: 1, mobile: width < 500})
    const fit = await evaluate('document.documentElement.scrollWidth <= document.documentElement.clientWidth')
    assert(fit, 'Workspace overflows at ' + width + ' pixels')
    assert.equal(await evaluate('document.body.innerText.includes("\uFFFD")'), false)
  }
  await command('Emulation.clearDeviceMetricsOverride')
  await click('Accommodation')
  await pageText('Your stay')
  await pageText('Sample Hotel')
  await click('Transport')
  await pageText('Your journeys')
  await pageText('Journey there')
  await pageText('Journey back')
  await click('Budget')
  await pageText('Trip budget')
  await pageText('\u20b9160\u2013\u20b9480')
  const latest = () => evaluate(`fetch('/api/v1/trips/${trip}/itineraries').then(response => response.json())`)
  const initial = await latest()
  const initialAndSuccessor = posts.filter(path => path.endsWith('/runs/generation'))
  assert.equal(initialAndSuccessor.length, 2)
  const locationSelection = posts.filter(path => path.includes('/runs/') && /clarif|destination/.test(path))
  assert.equal(locationSelection.length, 1)

  const local = result => result.itinerary.budget.expenses.find(expense => expense.component === 'local_transport')
  assert.equal(initial.version, 1)
  const expense = (result, component) => result.itinerary.budget.expenses.find(item => item.component === component)
  assert.equal(expense(initial, 'outbound_intercity').low, '1400.00')
  assert.equal(expense(initial, 'return_intercity').low, '1900.00')
  assert.ok(initial.itinerary.days.flatMap(day => day.activities).some(activity => activity.attraction?.description))
  assert.equal(initial.itinerary.accommodation, null)
  assert.equal(initial.local_usage.local_rides_per_traveller_per_day, 2)
  assert.equal(local(initial).low, '160.00')
  await click('Transport')
  await click('Change local travel estimates')
  await field('Rides per traveller per day', '3')
  await click('Update local estimate')
  try {
    await waitFor(() => evaluate('document.body?.innerText.includes("Version 2")'), 'Version 2', 450)
  } catch (error) {
    const latestVersion = (await latest()).version
    throw Error('Local usage update did not render. Saved version: ' + latestVersion + '. ' + error.message)
  }
  await click('Budget')
  await pageText('\u20b9240\u2013\u20b9720')
  const revised = await latest()
  assert.equal(local(revised).low, '240.00')
  assert.deepEqual(initial.itinerary.days, revised.itinerary.days)
  const historic = await evaluate(`fetch('/api/v1/trips/${trip}/itineraries/1').then(response => response.json())`)
  assert.deepEqual(initial, historic)
  console.log('Chrome verified guided confirmation, saved itinerary, and local budget refinement.')
} finally {
  socket?.close()
  browser.kill()
}

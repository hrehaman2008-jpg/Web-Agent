// Mock transport and browser fixtures. No real agent backend is used.
const { chromium } = require(process.env.WEB_AGENT_PLAYWRIGHT || 'playwright-core')
const { AxeBuilder } = require(process.env.WEB_AGENT_AXE || '@axe-core/playwright')
const assert = require('node:assert/strict')
const path = require('node:path')
;(async () => {
 const browser = await chromium.launch({ ...(process.env.WEB_AGENT_CHROME ? { executablePath: process.env.WEB_AGENT_CHROME } : { channel: 'chrome' }), headless: true })
 try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } })
  const page = await context.newPage()
  page.setDefaultTimeout(9000)
  const errors = []
  page.on('pageerror', error => errors.push(error.message))
  let createBody
  let taskId = 'task-test'
  let healthStatus = 503
  let healthFixture = { detail: 'Fixture backend warming up' }
  let posts = 0
  let serverStatus = 'queued'
  let snapshotFixture = {}
  const root = path.resolve(__dirname, '../dist')
  await page.route('http://127.0.0.1:5173/**', route => {
    const pathname = new URL(route.request().url()).pathname
    return route.fulfill({ path: path.join(root, pathname === '/' ? 'index.html' : pathname) })
  })
  await page.route('http://127.0.0.1:8000/**', async route => {
    const req = route.request()
    const pathname = new URL(req.url()).pathname
    const headers = { 'Access-Control-Allow-Origin': '*', 'Access-Control-Allow-Methods': 'GET, POST, OPTIONS', 'Access-Control-Allow-Headers': 'content-type' }
    if (req.method() === 'OPTIONS') return route.fulfill({ status: 204, headers })
    if (req.method() === 'POST' && pathname === '/api/tasks') {
      posts++
      createBody = req.postDataJSON()
      return route.fulfill({ headers, json: { taskId, status: serverStatus, ...snapshotFixture } })
    }
    if (pathname === '/api/health') return route.fulfill({ status: healthStatus, headers, json: healthFixture })
    return route.fulfill({ headers, json: { taskId, status: serverStatus, ...snapshotFixture } })
  })
  await page.addInitScript(() => {
    window.mockEvents = []
    window.mockSockets = []
    window.spoken = []
    class Socket {
      static OPEN = 1
      readyState = 0
      constructor(url) {
        this.url = String(url)
        window.mockSockets.push(this)
        setTimeout(() => { if (!this.readyState) { this.readyState = 1; this.onopen?.() } }, 15)
      }
      send(data) { window.mockEvents.push(JSON.parse(data)) }
      close() { if (this.readyState === 3) return; this.readyState = 3; this.onclose?.() }
    }
    window.WebSocket = Socket
    class Recognition {
      start() { window.mockRecognition = this; this.onstart?.() }
      abort() { if (window.mockRecognition === this) window.mockRecognition = null }
    }
    window.SpeechRecognition = Recognition
    window.SpeechSynthesisUtterance = class { constructor(text) { this.text = text } }
    const synth = new EventTarget()
    Object.assign(synth, {
      getVoices: () => [],
      speak(entry) { window.spoken.push(entry.text); this.timer = setTimeout(() => entry.onend?.(), 80) },
      cancel() { clearTimeout(this.timer) }, resume() {}, pause() {},
    })
    Object.defineProperty(window, 'speechSynthesis', { value: synth })
  })
  const emit = async (sequence, type, payload, messageTask = taskId, version = 1) => {
    if (type === 'task.status' && sequence > 0) serverStatus = payload.status
    await page.evaluate(event => window.mockSockets.at(-1).onmessage?.({ data: JSON.stringify(event) }),
      { version, taskId: messageTask, sequence, type, payload, timestamp: new Date(Date.UTC(2026,0,1,12,0,sequence)).toISOString() })
  }
  const button = (name, scope = page) => scope.getByRole('button', { name, exact: true })
  const expectedCommands = type => page.evaluate(type => window.mockEvents.filter(event => event.type === type), type)
  const connected = async () => page.getByText('Connected', {exact:true}).first().waitFor()
  const activateVoice = async () => {
    await page.keyboard.press('Alt+v')
    await page.getByRole('heading', {name:'Assist',exact:true}).waitFor()
    await button('Start listening').click()
  }
  const speak = async text => {
    await page.waitForFunction(() => Boolean(window.mockRecognition))
    await page.evaluate(transcript => window.mockRecognition.onresult({resultIndex:0,results:[{isFinal:true,0:{transcript,confidence:.96}}]}),text)
  }

  await page.goto('http://127.0.0.1:5173/')
  await button('Preferences').click()
  await page.getByRole('checkbox', {name:'Spoken progress announcements'}).check()
  await page.getByRole('checkbox', {name:'Reduce motion'}).check()
  await page.getByRole('checkbox', {name:'High contrast'}).check()
  await page.keyboard.press('Escape')
  await page.getByRole('radio',{name:'Live',exact:true}).focus()
  await page.keyboard.press('Space')
  await page.getByText('Backend starting or temporarily unavailable',{exact:true}).waitFor()
  assert.equal(await button('Start live task').isDisabled(),true)
  await page.unroute('http://127.0.0.1:8000/api/health')
  const failHealth = route => route.abort('failed')
  await page.route('http://127.0.0.1:8000/api/health',failHealth)
  await button('Check backend again').click()
  await page.getByRole('region',{name:'Live readiness'}).getByText('Backend unavailable',{exact:true}).waitFor()
  await page.unroute('http://127.0.0.1:8000/api/health',failHealth)
  healthStatus = 200
  healthFixture = { planner: { configured: false, mode: 'none', reason: 'Fixture AI provider missing' } }
  await button('Check backend again').click()
  await page.getByText(/AI provider unconfigured/).waitFor()
  assert.equal(await button('Start live task').isDisabled(),true)
  assert.equal(posts,0)
  healthFixture = { browser: { available: false } }
  await button('Check backend again').click()
  await page.getByText(/Browser unavailable/).waitFor()
  assert.equal(await button('Start live task').isDisabled(),true)
  healthFixture = { status: 'ok' }
  await button('Check backend again').click()
  await page.getByText(/AI planning unknown/).waitFor()
  await page.getByRole('textbox', {name:'Task instruction'}).fill('Observe an example page')
  await button('Start live task').focus()
  await page.keyboard.press('Enter')
  await connected()
  assert.equal(await page.getByRole('radio',{name:'Demo',exact:true}).isDisabled(),true)
  assert.deepEqual(createBody,{instruction:'Observe an example page',startUrl:null})
  assert.equal(await page.evaluate(() => window.mockSockets[0].url),'ws://127.0.0.1:8000/ws/tasks/task-test')
  assert.equal(await page.locator('.live-route-list li').count(),0)
  await emit(1,'task.status',{status:'running'})
  await emit(2,'action.proposed',{actionId:'a1',operation:'navigate',label:'Open example',description:'Opening the example',url:'https://example.com/'})
  await emit(3,'action.started',{actionId:'a1',operation:'navigate',label:'Open example'})
  await emit(4,'action.completed',{actionId:'a1',operation:'navigate',label:'Open example',result:'Page loaded',evidence:'Example page visible'})
  await emit(5,'action.started',{actionId:'a2',parentActionId:'a1',operation:'inspect',label:'Inspect available events'})
  await emit(6,'action.failed',{actionId:'a3',parentActionId:'a1',operation:'click',label:'Unavailable route',result:'Button disabled'})
  await emit(6,'action.completed',{actionId:'bogus',label:'Duplicate not accepted'})
  await emit(7,'action.completed',{actionId:'bogus',label:'Other task not accepted'},'other-task')
  await page.getByText('Live execution route',{exact:true}).click()
  assert.equal(await page.locator('.live-route-list li').count(),3)
  assert.equal(await page.locator('.live-edges path').count(),2)

  await button('Minimise Observe').click()
  assert.equal(await page.locator('.live-window').count(),0)
  await button('Watch Agent').click()
  assert.equal(posts,1)
  const image = await page.evaluate(() => { const canvas = document.createElement('canvas'); canvas.width = 32; canvas.height = 20; const ctx = canvas.getContext('2d'); ctx.fillStyle = '#29523a'; ctx.fillRect(0,0,32,20); return canvas.toDataURL('image/jpeg').split(',')[1] })
  await emit(7,'browser.frame',{image,mimeType:'image/jpeg',width:1280,height:800,url:'https://example.com/events',title:'Example events',target:{x:120,y:250,width:180,height:48}})
  await page.locator('.live-frame[data-frame=ready]').waitFor()
  const bounds = await page.locator('.frame-image canvas').boundingBox()
  assert.ok(Math.abs(bounds.width / bounds.height - 1.6) < .01)
  assert.equal(await page.locator('.frame-image rect').getAttribute('x'),'120')
  await page.getByText('Target element highlighted',{exact:true}).waitFor()
  const memory = await context.newCDPSession(page)
  await memory.send('Performance.enable')
  await memory.send('HeapProfiler.collectGarbage')
  const liveHeap = async () => (await memory.send('Performance.getMetrics')).metrics.find(item => item.name === 'JSHeapUsedSize').value
  const heapBefore = await liveHeap()
  await page.evaluate(image => {
    const socket = window.mockSockets.at(-1)
    window.layoutChanges = 0
    const route = document.querySelector('.live-route-list')
    window.routeWatch = new MutationObserver(() => window.layoutChanges++)
    window.routeWatch.observe(route,{childList:true,attributes:true,subtree:true})
    for (let i = 0; i < 120; i++) {
      socket.onmessage({data:JSON.stringify({
        version:1,taskId:'task-test',sequence:100+i,timestamp:new Date().toISOString(),type:'browser.frame',
        payload:{image,mimeType:'image/jpeg',width:1280,height:800,url:'https://example.com/events',title:'Example events',target:{x:120+i,y:250,width:180,height:48}}
      })})
    }
  },image)
  await page.waitForFunction(() => document.querySelector('.frame-image rect').getAttribute('x') === '239')
  assert.equal(await page.evaluate(()=>{window.routeWatch.disconnect();return window.layoutChanges}),0)
  await memory.send('HeapProfiler.collectGarbage')
  const heapGrowth = (await liveHeap()) - heapBefore
  assert.ok(heapGrowth < 8 * 1024 * 1024, 'Fixture frame burst retained excessive JavaScript heap')
  console.log('Fixture frame burst JavaScript heap delta:', heapGrowth, 'bytes')
  await memory.detach()
  await emit(220,'browser.frame',{image:null,unavailable:true,reason:'Fixture screenshot unavailable',url:'https://example.com/events',title:'Example events'})
  await page.getByText('Fixture screenshot unavailable',{exact:true}).waitFor()
  await emit(221,'browser.frame',{image,mimeType:'image/jpeg',width:1280,height:800,url:'https://example.com/events',title:'Example events'})
  await page.locator('.live-frame[data-frame=ready]').waitFor()
  assert.ok((await page.locator('.live-window').boundingBox()).width > (await page.locator('.live-observe').boundingBox()).width * .68)
  await page.getByText('Cursor tracking unavailable',{exact:true}).waitFor()
  const capturedAt = '2026-01-01T12:03:42.000Z'
  await emit(222,'browser.frame',{image,mimeType:'image/jpeg',width:1280,height:800,url:'https://example.com/events',title:'Example events',viewportId:'vp',tabId:'first',transport:'screencast',capturedAt})
  await emit(223,'browser.view',{viewportId:'vp',activeTabId:'first',title:'Example events',url:'https://example.com/events',loading:true,tabs:[{id:'first',title:'Example events'},{id:'second',title:'Other authorized page'}]})
  await page.getByText('Loading page',{exact:true}).waitFor()
  await page.getByText('Continuous stream',{exact:true}).waitFor()
  await page.locator('.remote-tabs [aria-current=true]').getByText('Example events',{exact:false}).waitFor()
  await emit(224,'browser.pointer',{viewportId:'vp',tabId:'first',x:320,y:200,visible:true,phase:'click',timestamp:capturedAt})
  await page.locator('.agent-pointer:not([hidden])').waitFor()
  assert.match(await page.locator('.agent-pointer').getAttribute('style'), /left: 25%; top: 25%/)
  const beforeClick = await page.evaluate(() => window.mockEvents.length)
  await page.locator('.live-frame').click()
  assert.equal(await page.evaluate(() => window.mockEvents.length),beforeClick)
  await emit(225,'browser.pointer',{viewportId:'vp',tabId:'first',visible:false,phase:'up',timestamp:capturedAt})
  await page.locator('.agent-pointer[hidden]').waitFor()
  await emit(226,'browser.view',{viewportId:'vp-2',activeTabId:'second',title:'Other authorized page',url:'https://example.com/other',loading:false,tabs:[{id:'first',title:'Example events'},{id:'second',title:'Other authorized page'}]})
  await page.getByText('Waiting for a frame from the active tab.',{exact:true}).waitFor()
  await emit(227,'browser.frame',{image,mimeType:'image/jpeg',width:1280,height:800,url:'https://example.com/other',title:'Other authorized page',viewportId:'vp-2',tabId:'second',transport:'screencast'})
  await page.locator('.live-frame[data-frame=ready]').waitFor()
  if (await page.evaluate(() => document.fullscreenEnabled)) {
    await button('Fullscreen').click()
    await button('Exit fullscreen').waitFor()
    await button('Exit fullscreen').click()
    await button('Fullscreen').waitFor()
  }
  assert.equal(await page.locator('.live-observe').getAttribute('aria-labelledby'),'live-heading')
  assert.equal(await page.locator('.app').evaluate(el=>el.classList.contains('contrast') && el.classList.contains('still')),true)
  await button('Activity Feed').click()
  assert.equal(await page.locator('.live-window').count(),1)
  assert.deepEqual(await page.locator('.live-feed summary strong').allTextContents(),['Task running','Open example','Open example','Open example','Inspect available events','Unavailable route'])
  await page.locator('.live-feed summary').nth(3).click()
  await page.getByText('Example page visible',{exact:false}).waitFor()

  const details={actionId:'a2',operation:'submit',description:'Submit sample registration',destination:'https://example.com/register',risk:'personal_data_submission',dataSummary:'Name and email',consequence:'Creates a registration'}
  await emit(8,'safety.alert',{category:'blocked',actionId:'a2',label:'Navigation blocked',description:'Fixture policy blocked navigation.'})
  await page.getByRole('button',{name:/Inspect available events.*Blocked/}).waitFor()
  await emit(9,'approval.required',{...details,approvalId:'approval-A'})
  await emit(10,'task.status',{status:'awaiting_approval'})
  await button('Review action').click()
  const safety = page.getByRole('region',{name:'Safety Monitor'})
  assert.equal(await page.locator('.live-route-list .gate').count(),1)
  await button('Approve',safety).focus()
  await page.keyboard.press('Enter')
  assert.deepEqual(await expectedCommands('command.approve'),[{type:'command.approve',approvalId:'approval-A'}])
  await button('Approve',safety).isDisabled().then(assert.ok)
  snapshotFixture = {
    pendingApproval: { ...details, approvalId: 'approval-A', expiresAt: '2099-01-01T00:00:00Z' },
    events: [{version:1,taskId,sequence:11,timestamp:'2026-01-01T12:00:11Z',type:'safety.alert',payload:{category:'informational',label:'Recovered from fixture snapshot'}}],
  }
  await page.evaluate(() => window.mockSockets.at(-1).close())
  await page.getByText('Connection lost',{exact:true}).waitFor()
  await connected()
  await safety.getByText('Recovered from fixture snapshot',{exact:true}).waitFor()
  assert.equal(await button('Approve',safety).isDisabled(),true)
  snapshotFixture = {}
  assert.equal((await expectedCommands('command.approve')).length,1)
  await emit(12,'approval.resolved',{approvalId:'approval-A',status:'approved'})
  await emit(13,'approval.required',{...details,approvalId:'approval-B',description:'Submit second proposed action'})
  await button('Reject',safety).click()
  assert.deepEqual(await expectedCommands('command.reject'),[{type:'command.reject',approvalId:'approval-B'}])
  await emit(14,'approval.resolved',{approvalId:'approval-B',status:'rejected'})
  await emit(15,'task.status',{status:'running'})

  await activateVoice()
  await speak('Pause the task')
  assert.equal((await expectedCommands('command.pause')).length,1)
  await emit(16,'task.status',{status:'paused'})
  await speak('Continue')
  assert.equal((await expectedCommands('command.resume')).length,1)
  await emit(17,'task.status',{status:'running'})
  await speak('Where am I?')
  await page.waitForFunction(() => window.spoken.some(text => text.includes('Live task running')))
  await speak('Repeat that')
  await speak('Stop everything')
  assert.equal((await expectedCommands('command.stop')).length,1)
  await button('Return to live execution').click()
  await page.getByText('Stop requested',{exact:true}).waitFor()
  await page.evaluate(() => window.mockSockets.at(-1).close())
  await page.getByText('Stop unconfirmed',{exact:true}).waitFor()
  assert.equal(await page.getByText('Stopped',{exact:true}).count(),0)
  await connected()
  await button('Retry Emergency Stop').click()
  assert.equal((await expectedCommands('command.stop')).length,2)
  await emit(18,'task.status',{status:'stopping'})
  await page.getByText('Stopping',{exact:true}).waitFor()
  await emit(19,'task.status',{status:'stopped'})
  await page.getByText('Stopped',{exact:true}).waitFor()
  await emit(20,'task.result',{ result:{outcome:'partial',summary:'Fixture partial result after Stop',evidence:['Fixture screenshot check'],limitations:['Submission did not run']} })
  await page.getByText('Fixture partial result after Stop',{exact:true}).waitFor()
  await page.getByText('Partial completion',{exact:true}).waitFor()
  assert.equal(await button('Emergency Stop').isDisabled(),true)
  await page.setViewportSize({width:390,height:844})
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true)
  await button('Safety Monitor').click()
  assert.equal(await page.getByRole('radio',{name:'Demo',exact:true}).isDisabled(),false)
  await page.getByRole('radio',{name:'Live',exact:true}).focus()
  await page.keyboard.press('ArrowLeft')
  assert.equal(await page.getByRole('radio',{name:'Demo',exact:true}).isChecked(),true)
  await page.keyboard.press('ArrowRight')
  assert.equal(await page.getByRole('radio',{name:'Live',exact:true}).isChecked(),true)
  const a11y = await new AxeBuilder({page}).withTags(['wcag2a','wcag2aa','wcag21a','wcag21aa','wcag22aa']).analyze()
  assert.deepEqual(a11y.violations.map(v=>[v.id,...v.nodes.map(n=>n.target)]),[])
  await page.setViewportSize({width:1440,height:900})
  await button('Home').click()
  taskId = 'task-test-two'
  serverStatus = 'queued'
  await page.getByRole('textbox',{name:'Task instruction'}).fill('Second mock task')
  await button('Start live task').click()
  await connected()
  await emit(1,'task.status',{status:'running'},taskId,2)
  await page.getByText('Protocol mismatch',{exact:true}).waitFor()
  await button('Reconnect').click()
  await connected()
  await emit(1,'task.status',{status:'planning'})
  await page.locator('.execution-lead').getByText('Planning',{exact:true}).waitFor()
  await emit(2,'task.result',{summary:'Fixture evidence not verified'})
  await page.getByText('Unverified',{exact:true}).waitFor()
  await page.locator('.execution-lead').getByText('Planning',{exact:true}).waitFor()
  await emit(3,'task.status',{status:'completed'})
  await page.locator('.execution-lead').getByText('Completed',{exact:true}).waitFor()
  await button('Home').click()
  taskId = 'task-test-three'
  serverStatus = 'queued'
  await page.getByRole('textbox',{name:'Task instruction'}).fill('Third mock task')
  await button('Start live task').click()
  await connected()
  await emit(1,'task.error',{status:'failed',message:'Fixture task failed'})
  await page.getByRole('alert').getByText('Fixture task failed',{exact:true}).waitFor()
  await page.locator('.execution-lead').getByText('Failed',{exact:true}).waitFor()
  assert.deepEqual(errors,[])
  console.log('PASS: readiness and unavailable capabilities, HTTP and WebSocket protocol, 120-frame burst, unavailable frame, read-only viewport, real-data pointer and tabs fixtures, fullscreen where available, route and blocked action, approval/rejection, reconnect and protocol mismatch, pause/resume/stop, partial/completed/failed results, keyboard, motion, contrast, mobile and automated accessibility.')
 } finally { await browser.close() }
})().catch(error=>{console.error(error);process.exitCode=1})

#!/usr/bin/env node
/**
 * demo-studio recorder — runs a scenario against a webapp and records it.
 *
 * Usage: node record.mjs <scenario.json> --out <dir>
 *
 * Output:
 *   raw.webm        the recording (Playwright's native format; post.py converts)
 *   manifest.json   per-step timings + click coordinates — what makes smart post possible
 *   shots/*.png     screenshots for `screenshot` steps
 *
 * The browser is the system Chrome via playwright-core (channel: 'chrome') — no 120 MB Chromium
 * download. A visible cursor with a click ripple is injected, because real browsers do not
 * render the mouse into recordings and a demo without a cursor is unreadable.
 */
import * as fs from 'node:fs/promises'
import { createRequire } from 'node:module'
import * as path from 'node:path'

const args = process.argv.slice(2)
const scenarioPath = args.find((a) => !a.startsWith('--'))
const outIdx = args.indexOf('--out')
const outDir = outIdx >= 0 ? path.resolve(args[outIdx + 1]) : null
if (!scenarioPath || !outDir) {
	console.error('Usage: record.mjs <scenario.json> --out <dir>')
	process.exit(2)
}

/** Resolve playwright from the cwd upward (agent root), then from this script's location. */
function loadPlaywright() {
	const bases = [
		path.join(process.cwd(), '__resolve__.cjs'),
		new URL(import.meta.url).pathname,
	]
	for (const base of bases) {
		const req = createRequire(base)
		for (const name of ['playwright', 'playwright-core']) {
			try {
				return { pw: req(name), name }
			} catch {
				/* keep looking */
			}
		}
	}
	console.error(
		'Playwright not found. Install it in the agent root:  npm i playwright-core  (uses your installed Chrome, no browser download)',
	)
	process.exit(3)
}

const scenario = JSON.parse(await fs.readFile(path.resolve(scenarioPath), 'utf-8'))
const viewport = scenario.viewport ?? { width: 1280, height: 800 }
const pace = Number.isFinite(scenario.pace) ? scenario.pace : 700
if (!scenario.url) {
	console.error('Scenario needs a "url"')
	process.exit(2)
}

await fs.mkdir(path.join(outDir, 'shots'), { recursive: true })
const videoTmp = path.join(outDir, '.video-tmp')
await fs.mkdir(videoTmp, { recursive: true })

const { pw, name: pwName } = loadPlaywright()

async function launch() {
	// Browser override comes from the SCENARIO ("chrome": "/path/to/binary"), not an env var:
	// skill scripts run with a scoped environment where only declared vars pass, and declaring a
	// var under requires.env makes it a hard activation gate — an optional override there kept
	// the whole skill inactive for anyone who had not set it. (The env var still works when the
	// script is run by hand, outside the skill runner.)
	const attempts = [
		scenario.chrome ? { executablePath: scenario.chrome } : null,
		process.env.DEMO_STUDIO_CHROME
			? { executablePath: process.env.DEMO_STUDIO_CHROME }
			: null,
		{ channel: 'chrome' },
		{ channel: 'msedge' },
		{}, // full playwright's bundled chromium
	].filter(Boolean)
	const errors = []
	for (const opts of attempts) {
		try {
			// --window-size: without it Chrome opens at its default size and the first ~second of
			// the recording shows the page letterboxed on gray until the resize lands.
			const size = `--window-size=${viewport.width},${viewport.height}`
			return await pw.chromium.launch({
				headless: scenario.headed !== true,
				args: [size],
				...opts,
			})
		} catch (err) {
			errors.push(err instanceof Error ? err.message.split('\n')[0] : String(err))
		}
	}
	console.error(`No launchable browser (tried Chrome, Edge, bundled): ${errors.join(' | ')}`)
	process.exit(3)
}

const browser = await launch()
const context = await browser.newContext({
	viewport,
	colorScheme: scenario.colorScheme ?? 'light',
	recordVideo: { dir: videoTmp, size: viewport },
})

// Visible cursor + click ripple. pointer-events:none so it never intercepts the interaction.
await context.addInitScript(() => {
	const style = document.createElement('style')
	style.textContent = `
		#__demo_cursor { position: fixed; z-index: 2147483647; width: 22px; height: 22px;
			border-radius: 50%; background: rgba(255,255,255,.85); border: 2px solid rgba(0,0,0,.55);
			box-shadow: 0 1px 6px rgba(0,0,0,.4); pointer-events: none; margin: -11px 0 0 -11px;
			transition: transform .08s ease; }
		.__demo_ripple { position: fixed; z-index: 2147483646; width: 14px; height: 14px;
			border-radius: 50%; border: 3px solid rgba(80,160,255,.9); pointer-events: none;
			margin: -7px 0 0 -7px; animation: __demo_rip .45s ease-out forwards; }
		@keyframes __demo_rip { to { transform: scale(4); opacity: 0; } }`
	const attach = () => {
		document.head.appendChild(style)
		const dot = document.createElement('div')
		dot.id = '__demo_cursor'
		dot.style.left = '-50px'
		document.body.appendChild(dot)
		window.addEventListener(
			'mousemove',
			(e) => {
				dot.style.left = `${e.clientX}px`
				dot.style.top = `${e.clientY}px`
			},
			true,
		)
		window.addEventListener(
			'mousedown',
			(e) => {
				dot.style.transform = 'scale(.8)'
				const r = document.createElement('div')
				r.className = '__demo_ripple'
				r.style.left = `${e.clientX}px`
				r.style.top = `${e.clientY}px`
				document.body.appendChild(r)
				setTimeout(() => r.remove(), 500)
			},
			true,
		)
		window.addEventListener('mouseup', () => (dot.style.transform = ''), true)
	}
	if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', attach)
	else attach()
})

let page
try {
	page = await context.newPage()
} catch (err) {
	const msg = err instanceof Error ? err.message : String(err)
	if (msg.includes('ffmpeg')) {
		// Playwright muxes recordings with its OWN ffmpeg build — the system one doesn't count.
		console.error(
			'Playwright needs its bundled ffmpeg for video recording (1 MiB). Run:  npx playwright-core install ffmpeg',
		)
		process.exit(3)
	}
	throw err
}
const t0 = Date.now() // video starts ~at page creation; captions tolerate the small skew
const manifest = { title: scenario.title ?? '', viewport, steps: [], durationMs: 0 }
const now = () => Date.now() - t0
const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

/** Glide the injected cursor to an element's center, then click. Teleporting reads terribly. */
async function glideClick(selector, double = false) {
	const loc = page.locator(selector).first()
	await loc.waitFor({ state: 'visible', timeout: 10_000 })
	const box = await loc.boundingBox()
	if (!box) {
		await loc.click({ clickCount: double ? 2 : 1 })
		return null
	}
	const cx = box.x + box.width / 2
	const cy = box.y + box.height / 2
	await page.mouse.move(cx, cy, { steps: 24 })
	await sleep(160)
	await page.mouse.down()
	await sleep(60)
	await page.mouse.up()
	if (double) {
		await sleep(60)
		await page.mouse.down()
		await sleep(60)
		await page.mouse.up()
	}
	return { x: Math.round(cx), y: Math.round(cy) }
}

await page.goto(scenario.url, { waitUntil: 'load' })
await sleep(Math.max(pace, 800)) // let the first paint breathe — demos that start mid-load look broken

let stepIndex = 0
for (const step of scenario.steps ?? []) {
	const entry = { i: stepIndex++, t0: now(), narrate: step.narrate ?? null }
	try {
		if (step.goto) {
			const target = /^[a-z]+:\/\//.test(step.goto)
				? step.goto
				: new URL(step.goto, scenario.url).href
			entry.action = `goto ${step.goto}`
			await page.goto(target, { waitUntil: 'load' })
		} else if (step.click) {
			entry.action = `click ${step.click}`
			entry.click = await glideClick(step.click)
		} else if (step.dblclick) {
			entry.action = `dblclick ${step.dblclick}`
			entry.click = await glideClick(step.dblclick, true)
		} else if (step.hover) {
			entry.action = `hover ${step.hover}`
			const box = await page.locator(step.hover).first().boundingBox()
			if (box)
				await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2, { steps: 24 })
		} else if (step.fill) {
			entry.action = `fill ${step.fill[0]}`
			entry.click = await glideClick(step.fill[0])
			await page.locator(step.fill[0]).first().fill(step.fill[1])
		} else if (step.type) {
			entry.action = `type ${step.type[0]}`
			entry.click = await glideClick(step.type[0])
			await page.locator(step.type[0]).first().pressSequentially(step.type[1], { delay: 45 })
		} else if (step.press) {
			entry.action = `press ${step.press}`
			await page.keyboard.press(step.press)
		} else if (step.waitFor) {
			entry.action = `waitFor ${step.waitFor}`
			await page.locator(step.waitFor).first().waitFor({ state: 'visible', timeout: 15_000 })
		} else if (step.wait) {
			entry.action = `wait ${step.wait}`
			await sleep(step.wait)
		} else if (step.scroll) {
			entry.action = `scroll ${step.scroll}`
			if (typeof step.scroll === 'number') {
				await page.mouse.wheel(0, step.scroll)
			} else {
				await page.locator(step.scroll).first().scrollIntoViewIfNeeded()
			}
		} else if (step.screenshot) {
			entry.action = `screenshot ${step.screenshot}`
			await page.screenshot({
				path: path.join(outDir, 'shots', `${String(step.screenshot).replace(/[^\w-]/g, '_')}.png`),
			})
		} else if (step.narrate) {
			entry.action = 'narrate'
			// A narration beat: hold the frame long enough to read it.
			await sleep(Math.max(1400, step.wait ?? 0))
		} else {
			entry.action = 'noop'
		}
	} catch (err) {
		entry.error = err instanceof Error ? err.message.split('\n')[0] : String(err)
		console.error(`step ${entry.i} (${entry.action ?? JSON.stringify(step)}): ${entry.error}`)
	}
	await sleep(pace)
	entry.t1 = now()
	manifest.steps.push(entry)
}

await sleep(600) // closing tail so the last action isn't clipped
manifest.durationMs = now()
const video = page.video()
await context.close() // finalizes the recording
await browser.close()

const recorded = video ? await video.path() : null
if (recorded) await fs.rename(recorded, path.join(outDir, 'raw.webm'))
await fs.rm(videoTmp, { recursive: true, force: true }).catch(() => {})
await fs.writeFile(path.join(outDir, 'manifest.json'), JSON.stringify(manifest, null, 2))

const failed = manifest.steps.filter((s) => s.error).length
console.log(
	JSON.stringify({
		ok: failed === 0,
		out: outDir,
		engine: pwName,
		durationMs: manifest.durationMs,
		steps: manifest.steps.length,
		failedSteps: failed,
		next: 'run post.py on this directory to produce demo.mp4',
	}),
)
process.exit(failed === 0 ? 0 : 1)

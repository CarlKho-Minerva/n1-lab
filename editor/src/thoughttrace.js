// ThoughtTrace: a black page for the daily dump. The formatting bar stays hidden until the pointer
// reaches the top edge (or the top strip is tapped on a phone), and hides again once writing resumes.
// Saving is quiet when it works and loud when it does not.
import {baseKeymap, setBlockType, toggleMark} from "prosemirror-commands"
import {closeHistory, history, redo, undo} from "prosemirror-history"
import {
  inputRules, textblockTypeInputRule, undoInputRule, wrappingInputRule,
} from "prosemirror-inputrules"
import {keymap} from "prosemirror-keymap"
import {liftListItem, sinkListItem, splitListItem, wrapInList} from "prosemirror-schema-list"
import {EditorState, Plugin, Selection, TextSelection} from "prosemirror-state"
import {Decoration, DecorationSet, EditorView} from "prosemirror-view"
import {parse, schema, serialize} from "./markdown.js"

const S = schema
const el = id => document.getElementById(id)
const REVEAL_PX = 56            // how close to the top edge the pointer must come to show the bar
const PAUSE_MS = 5000           // a gap this long between edits, while writing, counts as a pause
const SAVE_MS = 700
const BACKUP_MS = 300
const PROGRAMMATIC = "thoughttrace-programmatic"
const FADE_IDLE_MS = 5000       // this long without typing at the end of the day ends the thought
const CARET_AT = 0.4            // after a fade, the new line settles this far down the screen

// ---------------------------------------------------------------- commands

function toggleList(type) {
  const attrs = type === S.nodes.ordered_list ? {order: 1, tight: true} : {tight: true}
  return (state, dispatch) => {
    const {$from} = state.selection
    for (let d = $from.depth; d > 0; d--) {
      const node = $from.node(d)
      if (node.type !== S.nodes.bullet_list && node.type !== S.nodes.ordered_list) continue
      if (node.type === type) return liftListItem(S.nodes.list_item)(state, dispatch)
      if (dispatch) dispatch(state.tr.setNodeMarkup($from.before(d), type, {...attrs, tight: node.attrs.tight}))
      return true
    }
    return wrapInList(type, attrs)(state, dispatch)
  }
}

const blockCommand = value => (value === "paragraph"
  ? setBlockType(S.nodes.paragraph)
  : setBlockType(S.nodes.heading, {level: Number(value)}))

const COMMANDS = {
  undo,
  redo,
  bold: toggleMark(S.marks.strong),
  italic: toggleMark(S.marks.em),
  underline: toggleMark(S.marks.underline),
  bullets: toggleList(S.nodes.bullet_list),
  numbers: toggleList(S.nodes.ordered_list),
}
const MARK_OF = {bold: S.marks.strong, italic: S.marks.em, underline: S.marks.underline}

function hardBreak(state, dispatch) {
  if (dispatch) dispatch(state.tr.replaceSelectionWith(S.nodes.hard_break.create()).scrollIntoView())
  return true
}

const keys = {
  "Mod-z": undo, "Mod-y": redo, "Shift-Mod-z": redo, Backspace: undoInputRule,
  "Mod-b": COMMANDS.bold, "Mod-i": COMMANDS.italic, "Mod-u": COMMANDS.underline,
  "Mod-Alt-0": blockCommand("paragraph"), "Mod-Alt-1": blockCommand("1"),
  "Mod-Alt-2": blockCommand("2"), "Mod-Alt-3": blockCommand("3"),
  "Mod-Shift-8": COMMANDS.bullets, "Mod-Shift-7": COMMANDS.numbers,
  "Shift-Enter": hardBreak, "Mod-Enter": hardBreak,
  Enter: splitListItem(S.nodes.list_item),
  Tab: sinkListItem(S.nodes.list_item), "Shift-Tab": liftListItem(S.nodes.list_item),
}

const rules = inputRules({rules: [
  wrappingInputRule(/^\s*([-+*])\s$/, S.nodes.bullet_list, {tight: true}),
  wrappingInputRule(/^(\d+)\.\s$/, S.nodes.ordered_list, m => ({order: Number(m[1]), tight: true}),
    (m, node) => node.childCount + node.attrs.order === Number(m[1])),
  textblockTypeInputRule(/^(#{1,3})\s$/, S.nodes.heading, m => ({level: m[1].length})),
]})

// Fleeting thoughts: the top-level blocks the selection touches are marked "live", and the page's CSS
// slowly blurs out every other one. Only a class changes; the words stay in the document and the saved
// day. Marking just the live blocks keeps each keystroke's cost flat however long the day gets (marking
// every faded block instead cost 6.7 ms a keystroke at 2,000 thoughts).
const fade = new Plugin({
  props: {
    decorations(state) {
      const {$from, $to} = state.selection
      const marks = []
      const last = Math.min($to.index(0), state.doc.childCount - 1)
      for (let i = $from.index(0), at = $from.posAtIndex(i, 0); i <= last; i++) {
        const size = state.doc.child(i).nodeSize
        marks.push(Decoration.node(at, at + size, {class: "live"}))
        at += size
      }
      return DecorationSet.create(state.doc, marks)
    },
  },
})

// While a picture uploads, a placeholder holds its place and moves with the text around it, so the picture
// lands where it was pasted even if writing goes on meanwhile.
const uploads = new Plugin({
  state: {
    init: () => DecorationSet.empty,
    apply(tr, set) {
      set = set.map(tr.mapping, tr.doc)
      const action = tr.getMeta(uploads)
      if (action?.add) {
        const span = document.createElement("span")
        span.className = "uploading"
        span.textContent = "Adding picture…"
        set = set.add(tr.doc, [Decoration.widget(action.add.pos, span, {id: action.add.id})])
      } else if (action?.remove) {
        set = set.remove(set.find(null, null, spec => spec.id === action.remove.id))
      }
      return set
    },
  },
  props: {decorations(state) { return this.getState(state) }},
})

const plugins = [rules, history(), keymap(keys), keymap(baseKeymap), fade, uploads]

// ---------------------------------------------------------------- the entry and its saving

const today = new Intl.DateTimeFormat("en-CA", {
  timeZone: "America/Los_Angeles", year: "numeric", month: "2-digit", day: "2-digit",
}).format(new Date())
const asked = new URLSearchParams(location.search).get("day")
// A real calendar day only: 2026-02-31 has the right shape but would open nothing.
const realDay = s => /^\d{4}-\d{2}-\d{2}$/.test(s || "") && new Date(s + "T12:00:00Z").toISOString().slice(0, 10) === s
const day = realDay(asked) ? asked : today
const key = "thoughttrace.v1." + day
const NAMES = {typed: "Typed insertions", pasted: "Pastes", deletions: "Deletion actions", pauses: "Writing pauses"}

let entry = {day, rev: 0, body: "", metrics: {typed: 0, pasted: 0, deletions: 0, pauses: 0}}
let ready = false, dirty = false, busy = false, conflicting = null
let edit = 0, lastEdit = null, intent = null, saveTimer, backupTimer

function status(text) { el("status").textContent = text }

function warn(text, retry = false) {
  el("warning").querySelector("span").textContent = text
  el("retry").hidden = !retry
  el("warning").hidden = false
  status(text)
}

function clearWarning() { el("warning").hidden = true }

function backup() {
  clearTimeout(backupTimer)
  if (!dirty) return true
  entry.body = serialize(view.state.doc)
  try {
    localStorage.setItem(key, JSON.stringify(entry))
    return true
  } catch {
    warn("This device cannot keep a draft. Keep the tab open until it saves.")
    return false
  }
}

function scheduleSave() {
  clearTimeout(saveTimer)
  saveTimer = setTimeout(save, SAVE_MS)
}

async function fetchEntry() {
  const r = await fetch("/api/thoughttrace?day=" + day, {cache: "no-store"})
  if (!r.ok) throw Error("n1 is unreachable")
  return r.json()
}

async function save() {
  clearTimeout(saveTimer)
  if (!dirty || busy || conflicting) return
  busy = true
  const version = edit
  entry.body = serialize(view.state.doc)
  try {
    const res = await fetch("/api/thoughttrace", {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(entry),
    })
    if (res.status === 409) {
      conflicting = await fetchEntry()
      el("theirs").textContent = conflicting.body
      el("conflict").hidden = false
      clearWarning()                                          // the conflict box says it; one notice at a time
      backup()
      status("Two versions of this day. Your draft is kept on this device.")
      return
    }
    if (!res.ok) {
      throw Error(res.status === 400 || res.status === 413
        ? "n1 refused this entry (too large?). Download a copy from the ··· menu."
        : "n1 is unreachable")
    }
    const saved = await res.json()
    entry.rev = saved.rev
    if (edit === version) {
      dirty = false
      try { localStorage.removeItem(key) } catch { /* the draft only lingers */ }
      status("Saved to private n1")
      clearWarning()
    } else {
      scheduleSave()
    }
  } catch (err) {
    backup()
    warn(err.message + ". Changes are kept on this device and will retry.", true)
  } finally {
    busy = false
  }
}

function noteEdit(tr) {
  const now = performance.now()
  if (lastEdit !== null && now - lastEdit >= PAUSE_MS) entry.metrics.pauses++
  lastEdit = now
  const ui = tr.getMeta("uiEvent")
  if (ui === "paste") entry.metrics.pasted++
  else if (ui === "cut") entry.metrics.deletions++
  else if (intent && now - intent.at < 1000) entry.metrics[intent.kind]++
  intent = null
  dirty = true
  edit++
  clearTimeout(backupTimer)
  backupTimer = setTimeout(backup, BACKUP_MS)
  scheduleSave()
  if (!el("panel").hidden) renderPanel()
}

// ---------------------------------------------------------------- pictures

const UPLOAD_MAX = 10 * 1024 * 1024       // what n1 accepts
const SMALL = 1.5 * 1024 * 1024           // a PNG or GIF this small goes up as it is
const MAX_PIXELS = 2000 * 2000            // bigger pictures are scaled down to about this many pixels
const JPEG_QUALITY = 0.86
const STORED_SRC = /^attachments\/[0-9a-f]{16}\.(?:png|jpg|gif|webp)$/
let uploadCount = 0

// Image files from a paste or a drop. Word and Excel put a picture of the copied text beside the text
// itself; that paste is text, so the picture is ignored when the HTML has words and no image of its own.
function pictureFiles(data, pasted = false) {
  if (!data) return []
  let files = [...(data.files || [])]
  if (!files.length) files = [...(data.items || [])].filter(i => i.kind === "file").map(i => i.getAsFile())
  files = files.filter(f => f && f.type.startsWith("image/"))
  if (pasted && files.length) {
    const html = data.getData("text/html")
    if (html && !/<img[\s>]/i.test(html) && data.getData("text/plain").trim()) return []
  }
  return files
}

// Phone photos are 3 to 12 MB and carry the place they were taken. Drawing the picture onto a canvas and
// saving that leaves the location and camera details behind and brings the size down to a few hundred KB.
// Small PNGs (screenshots) and GIFs (which may move) go up untouched.
async function prepare(file) {
  if (file.type === "image/gif" && file.size <= UPLOAD_MAX) return file
  if (file.type === "image/png" && file.size <= SMALL) return file
  let bitmap
  try {
    bitmap = await createImageBitmap(file, {imageOrientation: "from-image"})
  } catch {
    try { bitmap = await createImageBitmap(file) } catch { bitmap = null }
  }
  if (!bitmap) {
    if (/^image\/(png|jpeg|webp)$/.test(file.type) && file.size <= UPLOAD_MAX) return file
    throw Error("this browser can't read that kind of picture, so save it as a PNG or JPEG first")
  }
  const scale = Math.min(1, Math.sqrt(MAX_PIXELS / (bitmap.width * bitmap.height)))
  const canvas = document.createElement("canvas")
  canvas.width = Math.max(1, Math.round(bitmap.width * scale))
  canvas.height = Math.max(1, Math.round(bitmap.height * scale))
  const ctx = canvas.getContext("2d")
  ctx.imageSmoothingQuality = "high"
  ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height)
  bitmap.close()
  const encode = (type, quality) => new Promise(done => canvas.toBlob(done, type, quality))
  try {
    // A big screenshot stays sharp as a PNG when the smaller copy fits; a photo becomes a JPEG.
    if (file.type === "image/png" || file.type === "image/bmp") {
      const png = await encode("image/png")
      if (png && png.size <= SMALL) return png
    }
    ctx.globalCompositeOperation = "destination-over"      // JPEG has no see-through parts: put white behind
    ctx.fillStyle = "#fff"
    ctx.fillRect(0, 0, canvas.width, canvas.height)
    const jpeg = await encode("image/jpeg", JPEG_QUALITY)
    if (!jpeg) throw Error("the browser ran out of room to shrink it")
    return jpeg
  } finally {
    canvas.width = canvas.height = 0                         // hand the pixels back now, not at the next GC
  }
}

async function upload(blob) {
  if (blob.size > UPLOAD_MAX) throw Error("it is over 10 MB")
  let res
  try {
    res = await fetch("/api/thoughttrace/attachment", {method: "POST", headers: {"Content-Type": blob.type}, body: blob})
  } catch {
    throw Error("n1 is unreachable")
  }
  if (!res.ok) {
    throw Error(res.status === 413 ? "it is over 10 MB"
      : res.status === 415 ? "n1 keeps PNG, JPEG, GIF and WEBP pictures only"
      : res.status === 403 ? "n1 refused it (signed out?)" : "n1 is unreachable")
  }
  const {src} = await res.json()
  if (!STORED_SRC.test(src || "")) throw Error("n1 gave back an odd answer")
  return src
}

function placeholderAt(id) {
  const found = uploads.getState(view.state).find(null, null, spec => spec.id === id)
  return found.length ? found[0].from : null
}

// Each picture gets a placeholder at once; they upload one after another so they land in the order given.
async function addPictures(files, pos, how) {
  const jobs = files.map(file => ({file, id: "upload-" + ++uploadCount}))
  for (const {id} of jobs) view.dispatch(view.state.tr.setMeta(uploads, {add: {id, pos}}))  // one meta each
  for (const {file, id} of jobs) {
    try {
      const src = await upload(await prepare(file))
      const at = placeholderAt(id)
      if (at === null) continue                              // the text around it was deleted meanwhile
      const image = S.nodes.image.create({src})
      const insert = view.state.tr.replaceWith(at, at, image)
      if (!insert.docChanged) {                              // a code block cannot hold a picture: own line after it
        const $at = insert.doc.resolve(at)
        insert.insert($at.depth ? $at.after(1) : at, S.nodes.paragraph.create(null, image))
      }
      insert.setMeta(uploads, {remove: {id}})
      if (how === "paste") insert.setMeta("uiEvent", "paste")
      view.dispatch(insert)
    } catch (err) {
      view.dispatch(view.state.tr.setMeta(uploads, {remove: {id}}))
      warn(`Couldn't add ${file.name || "the picture"}: ${err.message}.`)
    }
  }
}

// ---------------------------------------------------------------- the editor

const view = new EditorView(el("editor"), {
  state: EditorState.create({schema: S, plugins}),
  editable: () => ready,
  attributes: state => {
    const empty = state.doc.childCount === 1 && state.doc.firstChild.isTextblock && !state.doc.firstChild.content.size
    return {
      "aria-label": "Daily writing", "aria-multiline": "true", role: "textbox", spellcheck: "true",
      class: empty ? "empty" : "",
    }
  },
  handleTextInput(v) {
    if (!v.composing) intent = {kind: "typed", at: performance.now()}
    return false
  },
  handleKeyDown(v, event) {
    if ((event.key === "Backspace" || event.key === "Delete") && !event.isComposing) {
      intent = {kind: "deletions", at: performance.now()}
    }
    return false
  },
  handlePaste(v, event) {
    const files = pictureFiles(event.clipboardData, true)
    if (!files.length) return false                             // text and HTML paste as usual
    event.preventDefault()
    if (!v.state.selection.empty) v.dispatch(v.state.tr.deleteSelection())
    addPictures(files, v.state.selection.from, "paste")
    return true
  },
  handleDrop(v, event, slice, moved) {
    const files = moved ? [] : pictureFiles(event.dataTransfer)
    if (!files.length) return false
    event.preventDefault()
    const at = v.posAtCoords({left: event.clientX, top: event.clientY})
    addPictures(files, at ? at.pos : v.state.selection.from, "drop")
    return true
  },
  handleDOMEvents: {
    blur() {
      lastEdit = null
      save()
      return false
    },
  },
  dispatchTransaction(tr) {
    view.updateState(view.state.apply(tr))
    if (tr.docChanged && !tr.getMeta(PROGRAMMATIC)) {
      noteEdit(tr)
      quietDock()
      armFade()
      document.body.classList.remove("peek")                  // typing again: faded thoughts stay faded
    }
    syncToolbar()
  },
})

function load(markdown) {
  const doc = parse(markdown)
  view.updateState(EditorState.create({schema: S, doc, plugins, selection: Selection.atEnd(doc)}))
  syncToolbar()
  // Earlier thoughts open already faded; the slow fade is only for thoughts that end while you watch.
  requestAnimationFrame(() => requestAnimationFrame(() => document.body.classList.add("settled")))
}

// ---------------------------------------------------------------- fleeting thoughts

let fadeOn = true, fadeTimer
try { fadeOn = localStorage.getItem("thoughttrace.fade") !== "off" } catch { /* default on */ }

function armFade() {
  clearTimeout(fadeTimer)
  if (fadeOn) fadeTimer = setTimeout(endThought, FADE_IDLE_MS)
}

// Five seconds without typing, with the cursor at the end of the last thought of the day: open a new
// line below it. The finished thought then fades because the cursor has left it. Editing an older
// thought, a selection, a list or an unfinished word composition never triggers it.
function endThought() {
  const {state} = view
  const {empty, $head} = state.selection
  if (!fadeOn || !ready || conflicting || view.composing || !view.hasFocus() || !empty) return
  const block = $head.parent
  if ($head.depth !== 1 || !block.isTextblock || !block.content.size) return
  if ($head.parentOffset !== block.content.size || $head.index(0) !== state.doc.childCount - 1) return
  const at = $head.after(1)
  const tr = closeHistory(state.tr).insert(at, S.nodes.paragraph.create())
  view.dispatch(tr.setSelection(TextSelection.create(tr.doc, at + 1)).setMeta(PROGRAMMATIC, true))
  settleCaret()
}

// Let the faded thoughts drift up and off the screen, keeping the new line at a steady height.
function settleCaret() {
  const top = view.coordsAtPos(view.state.selection.head).top
  const want = innerHeight * CARET_AT
  if (top > want) {
    scrollBy({top: top - want, behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth"})
  }
}

function paintFade() {
  document.body.classList.toggle("showall", !fadeOn)
  el("fade").setAttribute("aria-pressed", String(fadeOn))
}

el("fade").addEventListener("click", () => {
  fadeOn = !fadeOn
  try { localStorage.setItem("thoughttrace.fade", fadeOn ? "on" : "off") } catch { /* default next time */ }
  if (!fadeOn) clearTimeout(fadeTimer)
  paintFade()
})
paintFade()

// Moving the mouse lets you read a faded thought by pointing at it; a mouse resting where it was left
// while you type does not.
addEventListener("pointermove", event => {
  if (event.pointerType === "mouse") document.body.classList.add("peek")
}, {passive: true})

// ---------------------------------------------------------------- the floating bar

const dock = el("dock"), edge = el("edge"), panel = el("panel")
let hideTimer, pointerNear = false, lastPointer = null   // lastPointer: where the mouse last was

function isOpen() { return dock.classList.contains("open") }

function showDock() {
  clearTimeout(hideTimer)
  if (isOpen()) return
  dock.classList.add("open")
  edge.setAttribute("aria-expanded", "true")
  syncToolbar()
}

function hideDock(force = false) {
  clearTimeout(hideTimer)
  if (!force && (!panel.hidden || pointerNear || dock.contains(document.activeElement))) return
  closePanel()
  dock.classList.remove("open")
  edge.setAttribute("aria-expanded", "false")
}

function hideSoon(ms = 350) {
  clearTimeout(hideTimer)
  hideTimer = setTimeout(() => hideDock(), ms)
}

// Writing again puts the bar away, unless the pointer is resting on it or a menu is open.
function quietDock() {
  if (!isOpen() || !panel.hidden || dock.contains(document.activeElement)) return
  if (lastPointer && overBar(lastPointer)) return
  pointerNear = false
  hideDock()
}

function overBar({x, y}) {
  const r = el("bar").getBoundingClientRect()
  return x >= r.left - 16 && x <= r.right + 16 && y <= r.bottom + 16
}

addEventListener("pointermove", event => {
  if (event.pointerType === "touch") return
  lastPointer = {x: event.clientX, y: event.clientY}
  pointerNear = event.clientY <= REVEAL_PX || (isOpen() && overBar(lastPointer))
  if (event.clientY <= REVEAL_PX) showDock()
  else if (pointerNear) clearTimeout(hideTimer)
  else if (isOpen()) hideSoon()
}, {passive: true})

document.documentElement.addEventListener("mouseleave", () => {
  pointerNear = false
  if (isOpen()) hideSoon(600)
})

edge.addEventListener("click", () => {
  if (isOpen()) {
    hideDock(true)
    view.focus()
    return
  }
  showDock()
  dock.querySelector("button, select").focus()
})
// Only a keyboard focus opens the bar here. A tap focuses the strip just before its click, and opening on
// that focus made the click see an open bar and close it again: on Android the bar never appeared.
edge.addEventListener("focus", () => { if (edge.matches(":focus-visible")) showDock() })

// A tap or click outside the bar closes it on a phone, where there is no hover to end.
document.addEventListener("pointerdown", event => {
  if (isOpen() && !dock.contains(event.target) && event.target !== edge) {
    pointerNear = false
    hideDock(true)
  }
})

dock.addEventListener("focusout", event => {
  if (!dock.contains(event.relatedTarget) && event.relatedTarget !== edge) hideSoon(150)
})

// Buttons act on the editor without taking its focus or selection.
el("bar").addEventListener("mousedown", event => {
  if (event.target.closest("button")) event.preventDefault()
})

el("bar").addEventListener("click", event => {
  const button = event.target.closest("button[data-cmd]")
  if (!button || button.disabled) return
  COMMANDS[button.dataset.cmd](view.state, view.dispatch, view)
  view.focus()
})

el("style").addEventListener("change", event => {
  blockCommand(event.target.value)(view.state, view.dispatch, view)
  view.focus()
})

// On a phone there is nothing to paste or drop from, so the bar opens the photo picker.
el("picture").addEventListener("click", () => { if (ready) el("picker").click() })
el("picker").addEventListener("change", () => {
  const files = [...el("picker").files]
  el("picker").value = ""                                     // the same photo can be picked again
  if (files.length) addPictures(files, view.state.selection.from, "pick")
  view.focus()
})

// A file dropped beside the text, on the bar or the margin, would otherwise open in place of the page.
for (const type of ["dragover", "drop"]) {
  addEventListener(type, event => {
    if (event.dataTransfer?.types.includes("Files")) event.preventDefault()
  })
}

// Arrow keys move along the bar, the usual toolbar pattern.
el("bar").addEventListener("keydown", event => {
  const items = [...el("bar").querySelectorAll("button:not(:disabled), select")]
  const i = items.indexOf(document.activeElement)
  if (i < 0 || event.target.tagName === "SELECT" && (event.key === "ArrowUp" || event.key === "ArrowDown")) return
  const to = {ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: items.length - 1}[event.key]
  if (to === undefined) return
  event.preventDefault()
  items[(to + items.length) % items.length].focus()
})

document.addEventListener("keydown", event => {
  if (event.key === "F10" && event.altKey) {                  // the usual shortcut into an editor toolbar
    event.preventDefault()
    showDock()
    dock.querySelector("button, select").focus()
  } else if (event.key === "Escape" && isOpen()) {
    if (!panel.hidden) {
      closePanel()
      el("more").focus()
    } else {
      hideDock(true)
      view.focus()
    }
  }
})

function markActive(state, type) {
  const {from, to, empty, $from} = state.selection
  return empty ? Boolean(type.isInSet(state.storedMarks || $from.marks())) : state.doc.rangeHasMark(from, to, type)
}

function syncToolbar() {
  if (!isOpen()) return
  const state = view.state
  for (const button of el("bar").querySelectorAll("button[data-cmd]")) {
    const name = button.dataset.cmd
    button.disabled = !ready || !COMMANDS[name](state)
    if (MARK_OF[name]) button.setAttribute("aria-pressed", String(markActive(state, MARK_OF[name])))
  }
  const {$from, $to} = state.selection
  const block = $from.sameParent($to) ? $from.parent : null
  el("style").value = !block ? ""
    : block.type === S.nodes.heading ? String(block.attrs.level)
    : block.type === S.nodes.paragraph ? "paragraph" : ""
  el("style").disabled = !ready
  el("picture").disabled = !ready
}

// ---------------------------------------------------------------- theme and the ··· panel

const root = document.documentElement
function paintTheme() {
  const light = root.dataset.theme === "light"
  el("theme").setAttribute("aria-label", light ? "Switch to black page" : "Switch to white page")
  el("theme").title = el("theme").getAttribute("aria-label")
  document.querySelector('meta[name="theme-color"]').content = light ? "#ffffff" : "#000000"
}
el("theme").addEventListener("click", () => {
  const light = root.dataset.theme !== "light"
  if (light) root.dataset.theme = "light"
  else delete root.dataset.theme
  try { localStorage.setItem("thoughttrace.theme", light ? "light" : "dark") } catch { /* default next time */ }
  paintTheme()
})
paintTheme()

function words() {
  const doc = view.state.doc
  return (doc.textBetween(0, doc.content.size, " ", " ").match(/\S+/gu) || []).length
}

function renderPanel() {
  const n = words()
  el("count").textContent = n === 1 ? "1 word" : n + " words"
  el("metrics").replaceChildren(...Object.entries(NAMES).flatMap(([k, label]) => {
    const dt = document.createElement("dt"), dd = document.createElement("dd")
    dt.textContent = label
    dd.textContent = entry.metrics[k]
    return [dt, dd]
  }))
}

function closePanel() {
  panel.hidden = true
  el("more").setAttribute("aria-expanded", "false")
}

el("more").addEventListener("click", () => {
  if (!panel.hidden) return closePanel()
  renderPanel()
  panel.hidden = false
  el("more").setAttribute("aria-expanded", "true")
  showDock()
})

el("day").value = day
el("day").addEventListener("change", () => {
  if (el("day").value) location.search = "?day=" + el("day").value
})

el("download").addEventListener("click", () => {
  const a = document.createElement("a")
  const url = URL.createObjectURL(new Blob([serialize(view.state.doc)], {type: "text/markdown"}))
  a.href = url
  a.download = day + ".md"
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
})

el("merge").addEventListener("click", () => {
  entry.rev = conflicting.rev
  conflicting = null
  el("conflict").hidden = true
  dirty = true
  backup()
  save()
})

el("retry").addEventListener("click", save)
addEventListener("online", save)
document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    backup()
    save()
  }
})
addEventListener("pagehide", backup)

// ---------------------------------------------------------------- the night's question

// One question a night from the prompts file on n1 (thoughttrace.py). It loads beside the entry, never
// before it, so a slow or missing prompt can't hold up writing. A broken file says so instead of vanishing.
async function showPrompt() {
  const box = el("prompt")
  let p
  try {
    const r = await fetch("/api/thoughttrace/prompt?day=" + day, {cache: "no-store"})
    if (!r.ok) throw Error(String(r.status))
    p = await r.json()
  } catch {
    el("whence").textContent = "This day's question could not load from n1."
    box.hidden = false
    return
  }
  if (!p || typeof p.text !== "string" || !p.text) return
  el("question").textContent = p.text
  el("whence").textContent = `${p.title} · ${p.n} of ${p.of}` + (p.theme ? ` · ${p.theme}` : "")
  box.hidden = false
  document.body.classList.add("prompted")
}
el("prompt").addEventListener("click", () => view.focus())
showPrompt()

// ---------------------------------------------------------------- opening the day

document.title = day === today ? "ThoughtTrace" : "ThoughtTrace · " + day

async function open() {
  let draft
  try {
    const raw = localStorage.getItem(key)
    draft = raw ? JSON.parse(raw) : null
  } catch {
    warn("This device's saved draft could not be read, so the entry stays locked. Reload to try again.")
    return
  }
  try {
    entry = draft || await fetchEntry()
    status("Private n1 notebook")
  } catch {
    if (!draft) {
      warn("Cannot load this day from n1. Reload to try again.")
      return
    }
    entry = draft
    warn("Offline. Your draft from this device is open and will save when n1 answers.", true)
  }
  load(entry.body)
  ready = true
  view.setProps({})                                           // re-evaluate editable
  view.focus()
  if (draft) {
    dirty = true
    save()
  }
}

if (navigator.locks) {
  navigator.locks.request(key, {ifAvailable: true}, async lock => {
    if (!lock) {
      warn("This day is open in another tab. Write there, or close it and reload here.")
      return
    }
    await open()
    await new Promise(() => {})                                 // hold the lock while the page lives
  })
} else {
  warn("This browser cannot lock the entry between tabs, so editing is off here.")
}

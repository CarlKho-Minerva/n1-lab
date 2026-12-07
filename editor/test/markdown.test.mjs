// node --test editor/test   (from the repo root, after npm ci in editor/)
import assert from "node:assert/strict"
import test from "node:test"
import {parse, schema, serialize, shownSrc} from "../src/markdown.js"

const {doc, paragraph, hard_break: br} = schema.nodes
const p = (...parts) => paragraph.create(null, parts.map(x => (typeof x === "string" ? schema.text(x) : x)))
const lines = (...texts) => doc.create(null, p(...texts.flatMap((t, i) => (i ? [br.create(), t] : [t]))))
const roundTrip = node => parse(serialize(node))

test("a typed line that looks like Markdown stays a plain line after a line break", () => {
  for (const tricky of ["- not a list", "+ not a list", "+", "* not a list", "1. not a list", "1) not a list",
    "12.", "# not a heading", "> not a quote", "---", "===", "  - indented", "    four spaces", "```"]) {
    const original = lines("before", tricky, "after")
    const back = roundTrip(original)
    assert.equal(back.childCount, 1, `"${tricky}" split the paragraph: ${JSON.stringify(serialize(original))}`)
    assert.equal(back.firstChild.type, paragraph, `"${tricky}" changed the block type`)
    assert.equal(back.textContent, original.textContent.replace(/(^|before)[ \t]+/, "$1"))
  }
})

test("the same lines are safe at the start of a paragraph", () => {
  for (const tricky of ["- dash", "1) one", "2. two", "# hash", "> quote", "===", "    code?"]) {
    const back = roundTrip(doc.create(null, p(tricky)))
    assert.equal(back.firstChild.type, paragraph, `"${tricky}" changed type`)
    assert.equal(back.textContent, tricky.trimStart())
  }
})

test("one newline is one line break, and the stored text reads naturally in Obsidian", () => {
  const md = "first line\nsecond line\n\nnew paragraph"
  const parsed = parse(md)
  assert.equal(parsed.childCount, 2)
  assert.equal(parsed.firstChild.child(1).type, br)
  assert.equal(serialize(parsed), md)
})

test("underline is stored as <u> and comes back as underline", () => {
  const u = schema.marks.underline.create()
  const original = doc.create(null, p("a ", schema.text("marked", [u]), " word"))
  assert.equal(serialize(original), "a <u>marked</u> word")
  const back = roundTrip(original)
  assert.ok(back.firstChild.child(1).marks.some(m => m.type === schema.marks.underline))
})

test("a literal <u> typed as text stays text", () => {
  for (const text of ["I wrote <u> by hand", "close </u> alone", "<u>both</u> typed"]) {
    const back = roundTrip(doc.create(null, p(text)))
    assert.equal(back.textContent, text)
    back.descendants(n => assert.ok(!n.marks.some(m => m.type === schema.marks.underline), text))
  }
})

test("an unbalanced <u> written elsewhere does not underline the rest of the day", () => {
  const back = parse("start <u>never closed\n\nnext paragraph")
  back.descendants(n => assert.ok(!n.marks.some(m => m.type === schema.marks.underline)))
  assert.match(back.textContent, /<u>never closed/)
})

test("Obsidian tags and wikilinks survive", () => {
  const text = "#idea about [[Reading List]] and #sleep"
  assert.equal(serialize(doc.create(null, p(text))), text)
  assert.equal(roundTrip(doc.create(null, p(text))).textContent, text)
})

test("a wikilink keeps its exact name, even with characters Markdown would escape", () => {
  for (const text of ["see [[_draft notes]] later", "see [[a*b]] later", "see [[x~y]] later"]) {
    const md = serialize(doc.create(null, p(text)))
    assert.equal(md, text)
    assert.equal(serialize(parse(md)), md)
  }
})

test("formatting written with the toolbar is stable across saves", () => {
  const samples = [
    "# Heading\n\nBody with **bold**, *italic* and <u>underline</u>.",
    "## Two\n\n- one\n- two\n\n1. first\n2. second",
    "- outer\n  - nested\n- back",
    "> quoted\n> line",
    "asdfjkl",
  ]
  for (const md of samples) {
    const once = serialize(parse(md))
    assert.equal(serialize(parse(once)), once, md)
  }
})

test("an entry from the first plain-text version opens with its lines intact", () => {
  const old = "The kettle clicked off\nand I kept typing anyway\n\n\nlater * stars * and _under_scores"
  const back = parse(old)
  assert.equal(back.childCount, 2)
  assert.match(back.textContent, /kettle clicked off/)
})

test("a line break inside a quote or a list keeps one marker per line", () => {
  assert.equal(serialize(parse("> quoted\n> line")), "> quoted\n> line")
  assert.equal(serialize(parse("* item\n  continued")), "- item\n  continued")
})

test("the empty line a fade opens never changes the saved day", () => {
  const thought = p("first thought")
  assert.equal(serialize(doc.create(null, [thought, p()])), serialize(doc.create(null, [thought])))
  assert.equal(serialize(doc.create(null, [thought, p("second")])), "first thought\n\nsecond")
})

test("bullets are written with Obsidian's dash", () => {
  assert.equal(serialize(parse("* a\n* b")), "- a\n- b")
})

test("a picture is saved as a Markdown image Obsidian can open", () => {
  const src = "attachments/0123456789abcdef.png"
  for (const md of [`before ![](${src}) after`, `![a cat](${src} "on the sofa")`, `# Title ![](${src})`]) {
    const back = parse(md)
    assert.notEqual(back.firstChild.textContent, md, `"${md}" opened as plain text`)
    let found = null
    back.descendants(n => { if (n.type === schema.nodes.image) found = n })
    assert.equal(found?.attrs.src, src, md)
    assert.equal(serialize(back), md)
  }
})

test("a picture after words stays where it was, whatever came before", () => {
  const img = name => schema.nodes.image.create({src: `attachments/${name}`})
  const a = "0123456789abcdef.png", b = "fedcba9876543210.jpg"
  const cases = [
    [[p("first"), p("Second", img(b), " more")], `first\n\nSecond![](attachments/${b}) more`],
    [[p("here ", img(a)), p("Second", img(b))], `here ![](attachments/${a})\n\nSecond![](attachments/${b})`],
    [[p("a"), schema.nodes.blockquote.create(null, p("quote ", img(a)))], `a\n\n> quote ![](attachments/${a})`],
    [[p("a"), schema.nodes.bullet_list.create({tight: true}, schema.nodes.list_item.create(null, p("item ", img(a))))],
      `a\n\n- item ![](attachments/${a})`],
  ]
  for (const [blocks, md] of cases) {
    const original = doc.create(null, blocks)
    assert.equal(serialize(original), md)
    assert.ok(roundTrip(original).eq(original), md)
  }
})

test("a picture from elsewhere keeps its link, so nothing is lost", () => {
  assert.equal(serialize(parse("![x](https://example.com/a.png)")), "![x](https://example.com/a.png)")
})

test("the page shows n1's own pictures, and only those come in through pasted HTML", () => {
  assert.equal(shownSrc("attachments/0123456789abcdef.jpg"), "/thoughttrace-attachments/0123456789abcdef.jpg")
  assert.equal(shownSrc("https://example.com/a.png"), "https://example.com/a.png")
  const read = src => schema.nodes.image.spec.parseDOM[0].getAttrs({getAttribute: name => (name === "src" ? src : null)})
  assert.deepEqual(read("https://n1.example/thoughttrace-attachments/0123456789abcdef.png"),
    {src: "attachments/0123456789abcdef.png", alt: null, title: null})
  assert.deepEqual(read("/thoughttrace-attachments/0123456789abcdef.gif").src, "attachments/0123456789abcdef.gif")
  assert.equal(read("https://example.com/photo.png"), false)
  assert.equal(read("/thoughttrace-attachments/../app.py"), false)
})

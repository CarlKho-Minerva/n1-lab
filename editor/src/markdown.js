// ThoughtTrace stores each day as Markdown, because the Mac copies the body verbatim into
// Personal/ThoughtTrace/YYYY-MM-DD.md in Obsidian. The editor shows formatting; this file is the
// round trip between the two, and it must never turn a sentence into a list, a heading or a lost line.
import MarkdownIt from "markdown-it"
import {Schema} from "prosemirror-model"
import {
  schema as base, defaultMarkdownParser, defaultMarkdownSerializer, MarkdownParser, MarkdownSerializer,
} from "prosemirror-markdown"

// Pictures are stored on n1 and linked from the day as ![](attachments/<name>), the path Obsidian resolves
// next to the note. The page shows the same file from /thoughttrace-attachments/<name>.
const STORED = /^attachments\/[0-9a-f]{16}\.(?:png|jpg|gif|webp)$/
const SERVED = /^(?:https?:\/\/[^/]+)?\/thoughttrace-attachments\/([0-9a-f]{16}\.(?:png|jpg|gif|webp))$/
export const shownSrc = src => (STORED.test(src || "") ? "/thoughttrace-" + src : src)

export const schema = new Schema({
  nodes: base.spec.nodes.update("image", {
    ...base.spec.nodes.get("image"),
    // Pasted HTML keeps only n1's own pictures (copying one within the page included); a picture from
    // another site would be a broken box here, and an image file in the clipboard is uploaded instead.
    parseDOM: [{tag: "img[src]", getAttrs(dom) {
      const m = SERVED.exec(dom.getAttribute("src") || "")
      return m ? {src: "attachments/" + m[1], alt: dom.getAttribute("alt") || null, title: dom.getAttribute("title") || null} : false
    }}],
    toDOM: node => ["img", {src: shownSrc(node.attrs.src), alt: node.attrs.alt || "", title: node.attrs.title}],
  }),
  marks: base.spec.marks.addToEnd("underline", {
    parseDOM: [
      {tag: "u"},
      // Google Docs pastes underline as a styled span.
      {style: "text-decoration", getAttrs: value => (/(^|\s)underline(\s|$)/.test(value) ? null : false)},
      {style: "text-decoration-line", getAttrs: value => (/(^|\s)underline(\s|$)/.test(value) ? null : false)},
    ],
    toDOM: () => ["u", 0],
  }),
})

// Markdown has no underline, and Obsidian renders <u>…</u>. Raw HTML stays off, so this rule is the only
// tag the tokenizer knows, and only as a balanced pair inside one paragraph.
function underline(md) {
  md.inline.ruler.before("autolink", "underline", (state, silent) => {
    const {src, pos} = state
    if (src.charCodeAt(pos) !== 0x3c) return false
    const open = src.startsWith("<u>", pos)
    if (!open && !src.startsWith("</u>", pos)) return false
    if (open && src.indexOf("</u>", pos + 3) < 0) return false
    if (!open && !silent) {
      let depth = 0
      for (const t of state.tokens) depth += t.type === "underline_open" ? 1 : t.type === "underline_close" ? -1 : 0
      if (depth <= 0) return false
    }
    if (!silent) state.push(open ? "underline_open" : "underline_close", "u", open ? 1 : -1)
    state.pos += open ? 3 : 4
    return true
  })
}

const parser = new MarkdownParser(schema, MarkdownIt("commonmark", {html: false}).use(underline), {
  ...defaultMarkdownParser.tokens,
  // One newline is one line break, the way a daily dump is typed and the way Obsidian shows it.
  softbreak: {node: "hard_break"},
  underline: {mark: "underline"},
})

// Text that starts a line could be read back as syntax. Leading spaces go first: Markdown drops them
// when it reads a line anyway, four of them would start a code block, and they would hide a marker
// from the escaping. The library then escapes "- ", "# " and "1. "; this adds what it misses:
// "1)", a bare "1." or "+", and a setext underline ("===" turns the line above into a heading).
function escapeLineStart(escaped) {
  return escaped
    .replace(/^(\d{1,9})([.)])(?=[ \t]|$)/, "$1\\$2")
    .replace(/^\+$/, "\\+")
    .replace(/^(=+)([ \t]*)$/, "\\$1$2")
}

const LITERAL_U = /<(?=\/?u>)/g                                // typed "<u>" stays text
const WIKILINK = /\\\[\\\[([^\n\\]*(?:\\.[^\n\\]*)*?)\\\]\\\]/g  // keep Obsidian [[links]] working

const serializer = new MarkdownSerializer({
  ...defaultMarkdownSerializer.nodes,
  bullet_list(state, node) {
    state.renderList(node, "  ", () => "- ")                   // Obsidian's own bullet
  },
  image(state, node) {
    // The library's own version calls state.write(), which inside a paragraph drops the blank line owed to
    // the paragraph before into the middle of this one: "a" then "b ![](x)" was saved as "ab\n\n![](x)"
    // (prosemirror-markdown 1.14.1). Plain text goes through the same buffer as the words around it.
    const title = node.attrs.title ? ` "${node.attrs.title.replace(/"/g, '\\"')}"` : ""
    state.text(`![${state.esc(node.attrs.alt || "")}](${node.attrs.src.replace(/[()]/g, "\\$&")}${title})`, false)
  },
  hard_break(state, node, parent, index) {
    for (let i = index + 1; i < parent.childCount; i++) {
      if (parent.child(i).type !== node.type) {
        // Not state.write(): inside a quote it adds the "> " a second time (prosemirror-markdown 1.14.1
        // writes "> > a\\\n> b"). Plain text lets the end of the paragraph prefix every line once.
        state.text("\n", false)
        return
      }
    }
  },
  text(state, node, parent, index) {
    if (state.inAutolink) return state.text(node.text, false)
    const lineStart = index === 0 || parent.child(index - 1).type === schema.nodes.hard_break
    let out = state.esc(lineStart ? node.text.replace(/^[ \t]+/, "") : node.text, lineStart)
    if (lineStart) out = escapeLineStart(out)
    // Inside a link the name must stay exactly as typed, or Obsidian looks for a different note.
    state.text(out.replace(WIKILINK, (_, name) => `[[${name.replace(/\\(.)/g, "$1")}]]`), false)
  },
}, {
  ...defaultMarkdownSerializer.marks,
  underline: {open: "<u>", close: "</u>", mixable: true, expelEnclosingWhitespace: true},
}, {escapeExtraCharacters: LITERAL_U})

export function parse(markdown) {
  try {
    return parser.parse(markdown || "")
  } catch (err) {
    // Never refuse to open a day. Show the stored text as plain paragraphs instead, and say so.
    console.error("ThoughtTrace: Markdown parse failed, opening as plain text", err)
    const paragraphs = String(markdown || "").split(/\n{2,}/).map(block => {
      const content = []
      block.split("\n").forEach((line, i) => {
        if (i) content.push(schema.nodes.hard_break.create())
        if (line) content.push(schema.text(line))
      })
      return schema.nodes.paragraph.create(null, content)
    })
    return schema.nodes.doc.create(null, paragraphs.length ? paragraphs : [schema.nodes.paragraph.create()])
  }
}

export function serialize(doc) {
  // Trailing blank lines carry nothing, and the fade leaves an empty line waiting for the next thought:
  // dropping them keeps the stored day the same whether or not that line is there.
  return serializer.serialize(doc, {tightLists: true}).replace(/\n+$/, "")
}

"""Patch typo fixes into a selection copied as HTML (Teams, Outlook, browsers) without losing its markup."""

import difflib
import html
import re
from dataclasses import dataclass, field

# CF_HTML: a small "Key:value" header, then the document. Offsets are UTF-8 byte offsets.
# https://learn.microsoft.com/windows/win32/dataxchg/html-clipboard-format
_HEADER = "Version:0.9\r\nStartHTML:{:010d}\r\nEndHTML:{:010d}\r\nStartFragment:{:010d}\r\nEndFragment:{:010d}\r\n"
_DEFAULT_CONTEXT = (b"<html>\r\n<body>\r\n<!--StartFragment-->", b"<!--EndFragment-->\r\n</body>\r\n</html>")

_TOKEN = re.compile(
    r"<!--.*?(?:-->|$)"  # comment, including Word's conditional comments
    r"|<[!?][^>]*>"  # doctype, <![if ...]>, processing instructions
    r"|</?[A-Za-z][^\s/>]*(?:[^>\"']|\"[^\"]*\"|'[^']*')*>"  # tag; quoted attributes may contain '>'
    r"|[^<]+|<",  # text; a stray '<' is text too
    re.S,
)
_TAG = re.compile(r"<(/?)([A-Za-z][^\s/>]*)(.*?)(/?)>$", re.S)
_ATTR = re.compile(r"""([^\s=/>"']+)(?:\s*=\s*("[^"]*"|'[^']*'|[^\s>]+))?""")
# One visible character, or an entity, or a run of collapsible whitespace.
_TEXT_UNIT = re.compile(r"&(?:#[0-9]+|#[xX][0-9A-Fa-f]+|[A-Za-z][A-Za-z0-9]*);?|[ \t\r\n\f]+|.", re.S)
_WHITESPACE = re.compile(r"[ \t\r\n\f]+")
# What the model sees for characters it shouldn't have to care about.
_SHOWN_AS = {"\r\n": "\n", "\r": "\n", "\xa0": " "}
_PRE_STYLE = re.compile(r"white-space\s*:\s*(pre|break-spaces)", re.I)

_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
_BLOCK = {
    "address", "article", "aside", "blockquote", "caption", "dd", "div", "dl", "dt", "fieldset", "figcaption",
    "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li", "main", "nav", "ol",
    "p", "pre", "section", "table", "tbody", "tfoot", "thead", "tr", "ul",
}
_CELL = {"td", "th"}
# Never shown to a reader.
_HIDDEN = {"head", "math", "noscript", "script", "style", "svg", "template", "title", "xml"}
# Shown to the model for context but never edited: code, form controls.
_PROTECTED = {"button", "code", "kbd", "listing", "plaintext", "pre", "samp", "select", "textarea", "tt", "var", "xmp"}
_RAW_TEXT = {"listing", "plaintext", "pre", "textarea", "xmp"}


@dataclass
class Patch:
    """The result of `Document.apply`."""

    html: bytes  # CF_HTML, ready for the clipboard
    text: str  # the same content as plain text, for apps that don't take HTML
    dropped: int  # edits skipped because they touched markup that can't be edited


@dataclass
class _Unit:
    src: str  # markup this unit came from, e.g. "&nbsp;" or "\r\n    "
    index: int = -1  # position in Document.text, -1 when a reader doesn't see it


@dataclass
class _TextNode:
    start: int
    end: int
    pre: bool  # whitespace is significant
    units: list[_Unit]


@dataclass
class _Element:
    name: str
    kind: str = ""  # "hidden", "protected", "pre", or "" for plain markup
    override: str | None = None  # text a protected element shows instead of its content
    collected: list[str] = field(default_factory=list)


class _Extractor:
    # Builds the reader-visible text, collapsing whitespace and turning blocks into line breaks.

    def __init__(self) -> None:
        self.chars: list[str] = []
        self.owners: list[_Unit | None] = []  # None: separators and protected text
        self._space: _Unit | None = None
        self._break = ""

    def _push(self, ch: str, unit: _Unit | None) -> None:
        if unit is not None:
            unit.index = len(self.chars)
        self.chars.append(ch)
        self.owners.append(unit)

    def _line_start(self) -> bool:
        return not self.chars or self.chars[-1] in "\n\t"

    def visible(self, ch: str, unit: _Unit | None) -> None:
        if self._break:
            if not self._line_start():
                self._push(self._break, None)
        elif self._space is not None:
            self._push(" ", self._space)
        self._break, self._space = "", None
        self._push(ch, unit)

    def space(self, unit: _Unit) -> None:
        if self._space is None and not self._break and not self._line_start():
            self._space = unit

    def block(self) -> None:
        self._space = None
        if self.chars:
            self._break = "\n"

    def cell(self) -> None:
        self._space = None
        if not self._line_start() and not self._break:
            self._break = "\t"

    def line_break(self) -> None:
        self.visible("\n", None)


class Document:
    """A CF_HTML selection and the text a reader sees in it, with each character mapped to its markup."""

    def __init__(self, data: bytes) -> None:
        self._before, self._after, self._source_url, fragment = _split_cf_html(data)
        self._fragment = _drop_copied_links(fragment)
        self._nodes: list[_TextNode] = []
        ex = _Extractor()
        self._walk(ex)
        self.text = "".join(ex.chars)
        self._owners = ex.owners

    # Parsing

    def _walk(self, ex: _Extractor) -> None:
        stack: list[_Element] = []
        blocker: _Element | None = None  # the hidden or protected element we're inside
        pre_depth = 0

        def close(el: _Element) -> None:
            nonlocal blocker, pre_depth
            if el is blocker:
                blocker = None
                if el.kind == "protected":
                    text = el.override
                    if text is None:
                        text = "".join(el.collected)
                        if el.name not in _RAW_TEXT and not pre_depth:
                            text = _WHITESPACE.sub(" ", text).strip()
                    for ch in text:
                        ex.visible(ch, None)
            elif el.kind == "pre":
                pre_depth -= 1
            if blocker is None and el.name in _BLOCK:
                ex.block()

        for m in _TOKEN.finditer(self._fragment):
            token = m.group()
            tag = _TAG.match(token) if token.startswith("<") else None
            if tag is None:
                if token.startswith(("<!", "<?")):
                    continue
                if blocker is None:
                    self._text_node(ex, m.start(), m.end(), pre_depth > 0)
                elif blocker.kind == "protected":
                    blocker.collected.append(html.unescape(token))
                continue

            closing, name, attr_src, self_closing = tag.groups()
            name = name.lower()
            if closing:
                for i in range(len(stack) - 1, -1, -1):
                    if stack[i].name == name:
                        while len(stack) > i:
                            close(stack.pop())
                        break
                continue

            el = _Element(name)
            if blocker is None:
                attrs = _attrs(attr_src)
                if name in _HIDDEN:
                    el.kind = "hidden"
                    blocker = el
                else:
                    if name in _BLOCK:
                        ex.block()
                    elif name in _CELL:
                        ex.cell()
                    protected, el.override = _protection(name, attrs)
                    if protected:
                        el.kind = "protected"
                        blocker = el
                    elif name == "br":
                        ex.line_break()
                    elif name == "img" and attrs.get("alt", "").strip():
                        for ch in _WHITESPACE.sub(" ", attrs["alt"].strip()):
                            ex.visible(ch, None)
                    elif _PRE_STYLE.search(attrs.get("style", "")):
                        el.kind = "pre"
                        pre_depth += 1
            if name in _VOID or self_closing:
                if el is blocker or el.kind == "pre":
                    close(el)
                elif name in _BLOCK and blocker is None:
                    ex.block()
            else:
                stack.append(el)
        while stack:
            close(stack.pop())

    def _text_node(self, ex: _Extractor, start: int, end: int, pre: bool) -> None:
        node = _TextNode(start, end, pre, [])
        for m in _TEXT_UNIT.finditer(self._fragment, start, end):
            src = m.group()
            decoded = html.unescape(src) if src.startswith("&") else src
            if not pre and _WHITESPACE.fullmatch(decoded):
                unit = _Unit(src)
                node.units.append(unit)
                ex.space(unit)
                continue
            if src[0] in " \t\r\n\f":  # significant whitespace: one unit per character
                pieces = [(piece, piece) for piece in re.findall(r"\r\n|.", src, re.S)]
            else:  # an entity can decode to several characters; the first one owns the markup
                pieces = [(src if i == 0 else "", ch) for i, ch in enumerate(decoded)]
            for piece_src, ch in pieces:
                unit = _Unit(piece_src)
                node.units.append(unit)
                ex.visible(_SHOWN_AS.get(ch, ch), unit)
        self._nodes.append(node)

    # Checking and patching

    def matches(self, plain: str) -> bool:
        """Return whether the HTML holds the same words as the copied plain text."""
        # The plain text may have extras the HTML shows as images or attributes (Teams writes
        # emoji names into it), so only require the HTML's letters to be found in it in order.
        ours, theirs = _letters(self.text), _letters(plain)
        if not ours or len(ours) < 0.6 * len(theirs):
            return False
        blocks = difflib.SequenceMatcher(None, ours, theirs, autojunk=False).get_matching_blocks()
        return sum(b.size for b in blocks) >= 0.95 * len(ours)

    def apply(self, fixed: str) -> Patch:
        """Patch the corrected text `fixed` into the original markup."""
        old, owners = self.text, self._owners
        before: dict[int, list[str]] = {}
        after: dict[int, list[str]] = {}
        deleted: set[int] = set()
        result: list[str] = []
        dropped = 0
        for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old, fixed, autojunk=False).get_opcodes():
            new = fixed[j1:j2]
            if op == "equal":
                result.append(new)
                continue
            if op == "insert":
                # Attach the insertion to the word it touches rather than to a neighbouring space.
                prev_ok = i1 > 0 and owners[i1 - 1] is not None and not old[i1 - 1].isspace()
                next_ok = i1 < len(old) and owners[i1] is not None
                if prev_ok:
                    after.setdefault(i1 - 1, []).append(new)
                elif next_ok:
                    before.setdefault(i1, []).append(new)
                elif i1 > 0 and owners[i1 - 1] is not None:
                    after.setdefault(i1 - 1, []).append(new)
                else:
                    dropped += 1
                    continue
                result.append(new)
                continue
            if all(owners[i] is not None for i in range(i1, i2)):
                deleted.update(range(i1, i2))
                if new:
                    before.setdefault(i1, []).append(new)
                result.append(new)
            else:
                dropped += 1
                result.append(old[i1:i2])

        out: list[str] = []
        pos = 0
        for node in self._nodes:
            out.append(self._fragment[pos:node.start])
            for unit in node.units:
                i = unit.index
                if i < 0:
                    out.append(unit.src)
                    continue
                out.extend(_escape(t, node.pre) for t in before.get(i, ()))
                if i not in deleted:
                    # A stray '<' is text only until a letter is inserted after it.
                    out.append("&lt;" if unit.src == "<" else unit.src)
                out.extend(_escape(t, node.pre) for t in after.get(i, ()))
            pos = node.end
        out.append(self._fragment[pos:])
        return Patch(self._cf_html("".join(out)), "".join(result), dropped)

    def _cf_html(self, fragment: str) -> bytes:
        before, after = self._before, self._after
        body = fragment.encode("utf-8")
        source = b"SourceURL:" + self._source_url + b"\r\n" if self._source_url else b""
        start_html = len(_HEADER.format(0, 0, 0, 0)) + len(source)
        start_fragment = start_html + len(before)
        end_fragment = start_fragment + len(body)
        end_html = end_fragment + len(after)
        header = _HEADER.format(start_html, end_html, start_fragment, end_fragment).encode("ascii")
        return header + source + before + body + after + b"\0"


def parse(data: bytes) -> Document | None:
    """Parse clipboard CF_HTML bytes, or return None if they aren't usable."""
    try:
        doc = Document(data)
    except (ValueError, UnicodeDecodeError):
        return None
    return doc if doc.text.strip() else None


def _split_cf_html(data: bytes) -> tuple[bytes, bytes, bytes, str]:
    data = data.split(b"\0", 1)[0]
    fields: dict[str, bytes] = {}
    pos = 0
    while pos < len(data) and data[pos:pos + 1] != b"<":
        end = data.find(b"\n", pos)
        if end < 0:
            break
        key, sep, value = data[pos:end].rstrip(b"\r").partition(b":")
        if sep:
            fields[key.decode("ascii", "replace").strip()] = value.strip()
        pos = end + 1

    def offset(key: str) -> int:
        return int(fields.get(key, b"-1"))

    start_fragment, end_fragment = offset("StartFragment"), offset("EndFragment")
    if not 0 <= start_fragment <= end_fragment <= len(data):
        raise ValueError("bad fragment offsets")
    start_html, end_html = offset("StartHTML"), offset("EndHTML")
    if 0 <= start_html <= start_fragment and end_fragment <= end_html <= len(data):
        before, after = data[start_html:start_fragment], data[end_fragment:end_html]
    else:
        before, after = _DEFAULT_CONTEXT
    fragment = data[start_fragment:end_fragment].decode("utf-8")
    return before, after, fields.get("SourceURL", b""), fragment


def _drop_copied_links(fragment: str) -> str:
    # Teams' copy wraps the text before a pasted URL in extra links to it, which a paste would keep.
    # Its real links carry the HyperLink itemtype; unwrap plain links to the same href.
    tokens = [(m.group(), _TAG.match(m.group())) for m in _TOKEN.finditer(fragment)]
    real = set()
    for _, tag in tokens:
        if tag and not tag[1] and tag[2].lower() == "a":
            attrs = _attrs(tag[3])
            if attrs.get("itemtype", "").endswith("/HyperLink"):
                real.add(attrs.get("href"))
    if not real:
        return fragment
    out = []
    stray_stack: list[bool] = []
    for token, tag in tokens:
        if tag and tag[2].lower() == "a":
            if tag[1]:
                if stray_stack and stray_stack.pop():
                    continue
            else:
                attrs = _attrs(tag[3])
                stray = "itemtype" not in attrs and attrs.get("href") in real
                stray_stack.append(stray)
                if stray:
                    continue
        out.append(token)
    return "".join(out)


def _attrs(src: str) -> dict[str, str]:
    attrs = {}
    for m in _ATTR.finditer(src):
        value = m.group(2) or ""
        if value[:1] in ("'", '"'):
            value = value[1:-1]
        attrs.setdefault(m.group(1).lower(), html.unescape(value))
    return attrs


def _protection(name: str, attrs: dict[str, str]) -> tuple[bool, str | None]:
    # Whether an element must not be edited, and the text it stands for if not its content.
    itemtype = attrs.get("itemtype", "")
    if itemtype.endswith("/Emoji"):
        # Teams keeps the Unicode emoji in itemscope and shows an image; custom emoji have none.
        emoji = attrs.get("itemscope", "").strip()
        if emoji and not any(c.isalpha() for c in emoji):
            return True, emoji
        label = attrs.get("title") or attrs.get("alt") or "emoji"
        return True, f":{label}:"
    if itemtype or attrs.get("contenteditable", "").lower() == "false":
        return True, None  # Teams mentions, cards, and other widgets
    if name in _PROTECTED:
        return True, None
    if name == "a" and attrs.get("href", "").lower().startswith("mailto:"):
        return True, None  # Outlook mentions
    if any("mention" in cls.lower() for cls in attrs.get("class", "").split()):
        return True, None
    return False, None


def _letters(text: str) -> str:
    return "".join(c for c in text.casefold() if c.isalnum())


def _escape(text: str, pre: bool) -> str:
    text = html.escape(text, quote=False)
    return text if pre else text.replace("\n", "<br>")

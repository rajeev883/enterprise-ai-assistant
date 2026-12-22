import pytest

from app.documents import Document, RawDocument
from app.loaders import UnsupportedFile, load
from tests.pdf import make_pdf


def loaded(name: str, content: str | bytes) -> Document:
    return load(RawDocument(name, content.encode() if isinstance(content, str) else content))


def test_markdown_keeps_headings_and_drops_markup() -> None:
    document = loaded(
        "expenses.md",
        "---\ntitle: Expenses\n---\n\nIntro with a [link](/handbook/x_(y)/).\n\n"
        '## Travel {#travel}\n\n{{% alert title="Note" %}}\nBook early.\n{{% /alert %}}\n\n'
        "### Hotels\n\n- Up to **$200**<br>a night\n\n## Meals\n\nKeep receipts. <!-- hidden -->\n",
    )
    assert document.title == "Expenses"
    assert [(b.section, b.text) for b in document.blocks] == [
        ((), "Intro with a link."),
        (("Travel",), "Note"),
        (("Travel",), "Book early."),
        (("Travel", "Hotels"), "- Up to **$200** a night"),
        (("Meals",), "Keep receipts."),
    ]


def test_markdown_code_is_not_read_as_headings_or_changed() -> None:
    document = loaded("a.md", "# Guide\n\n```\n# not a heading\nx = [a](b)\n```\n")
    assert document.title == "Guide"
    assert document.blocks[0].text == "```\n# not a heading\nx = [a](b)\n```"
    assert document.blocks[0].section == ()


def test_markdown_table_remembers_its_header() -> None:
    [block] = loaded("a.md", "| Type | Limit |\n|---|---|\n| Hotel | $200 |\n").blocks
    assert block.table_header == "| Type | Limit |\n|---|---|"


def test_html_drops_navigation_and_keeps_structure() -> None:
    document = loaded(
        "leave.html",
        """<html><head><title>Leave | Site</title>
        <meta property="article:modified_time" content="2026-02-03T10:00:00Z"></head><body>
        <nav><a href="/">Home</a></nav><main><!-- lint off -->
        <h1>Leave</h1><div>Loose <b>text</b> here.</div>
        <aside>On this page</aside><h2>Sick leave<a href="#sick">#</a></h2>
        <ul><li>Tell your manager<ul><li>by <a>chat</a>.</li></ul></li></ul>
        <table><tr><th>Country</th><th>Days</th></tr><tr><td>India</td><td>12</td></tr></table>
        <div class="td-page-meta">Last modified today</div><script>track()</script></main>
        <footer>Copyright</footer></body></html>""",
    )
    assert (document.title, document.last_updated) == ("Leave", "2026-02-03")
    assert [(b.section, b.text) for b in document.blocks] == [
        ((), "Loose text here."),
        (("Sick leave",), "- Tell your manager\n  - by chat."),
        (("Sick leave",), "| Country | Days |\n| India | 12 |"),
    ]


def test_pdf_keeps_pages_and_drops_running_headers() -> None:
    pages = [
        ["ACME Policy", f"Rule {word} applies to", f"everyone in group {word}.", f"Page {n}"]
        for n, word in enumerate(["one", "two", "three"], start=1)
    ]
    document = loaded("policy.pdf", make_pdf(pages, "Security policy"))
    assert (document.title, document.last_updated) == ("Security policy", "2026-03-04")
    assert [(b.page, b.text) for b in document.blocks] == [
        (1, "Rule one applies to everyone in group one."),
        (2, "Rule two applies to everyone in group two."),
        (3, "Rule three applies to everyone in group three."),
    ]


@pytest.mark.parametrize(
    ("name", "content"),
    [("a.docx", b"x"), ("a.pdf", b"not a pdf"), ("a.md", b"---\ntitle: Empty\n---\n")],
)
def test_unreadable_files_are_reported(name: str, content: bytes) -> None:
    with pytest.raises(UnsupportedFile, match=name):
        loaded(name, content)

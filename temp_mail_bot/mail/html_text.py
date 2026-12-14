from html.parser import HTMLParser


def html_to_text(html: str) -> str:
    parser = _EmailHTML()
    parser.feed(html)
    parser.close()
    return "".join(parser.parts).strip()


class _EmailHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = None
        self.link = None

    def handle_starttag(self, tag, attrs):
        if self.hidden:
            return
        if tag in ("head", "script", "style"):
            self.hidden = tag
        elif tag in ("br", "p", "div", "li", "tr"):
            self.parts.append("\n")
        elif tag == "a":
            href = dict(attrs).get("href") or ""
            if href.startswith(("https://", "http://")):
                self.link = href

    def handle_endtag(self, tag):
        if tag == self.hidden:
            self.hidden = None
        if not self.hidden and tag == "a" and self.link:
            self.parts.append(f" ({self.link})")
            self.link = None

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)

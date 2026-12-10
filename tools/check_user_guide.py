"""Verify the beginner guide's media, links, stable URLs, and interface labels."""
import argparse
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
import re
import subprocess
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "docs/site"
URLS = SITE / "urls.txt"

# Stable IDs use the public controls' names. Labels live in the shipped forms.
DESKTOP = {
    "studio": "nav-studio",
    "history": "nav-history",
    "new-splat": "New splat",
    "choose-files": "Choose files",
    "remove-file": "Remove ",
    "formats": "Supported formats",
    "quality": "Standard",
    "create-preview": "Create preview",
    "create-splat": "Create splat",
    "comparison": "Capture example",
    "cancel-job": "Cancel job",
    "retry": '"Retry"',
    "open-in-blender": "Open in Blender",
    "choose-blender-location": "Choose Blender location",
    "show-output": "Show output",
    "add-more-views": "Add more views",
    "refresh-history": "Refresh history",
}
BLENDER = {
    "add-photos-or-videos": "Add Photos or Videos",
    "clear-media": "Clear Selection",
    "reconstruct": "Reconstruct",
    "studio-jobs": "Studio Jobs",
    "import-splat": "Import Gaussian Splat",
}


class Guide(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = Counter()
        self.links = []
        self.entries = Counter()
        self.entry_anchors = {}
        self.entry = None
        self.entry_concepts = {}
        self.headings = {}
        self.heading = None
        self.controls = []
        self.moves = {}

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        identifier = attrs.get("id")
        if identifier:
            self.ids[identifier] += 1
        if tag == "article" and "data-entry" in attrs:
            self.entry = attrs["data-entry"]
            self.entries[self.entry] += 1
        if tag == "h3" and self.entry:
            self.entry_anchors[self.entry] = identifier
            self.heading = self.entry
            self.headings[self.entry] = ""
        if "data-moved" in attrs:
            if tag != "a" or not identifier or not attrs.get("href"):
                raise SystemExit("Each old anchor needs a link to its new page")
            self.moves[identifier] = attrs["href"]
        if "data-control" in attrs:
            self.controls.append((attrs["data-control"], attrs.get("href")))
        for key in ("href", "src", "poster"):
            if attrs.get(key):
                self.links.append(attrs[key])
        if self.entry and attrs.get("href"):
            self.entry_concepts.setdefault(self.entry, []).append(attrs["href"])

    def handle_data(self, data):
        if self.heading:
            self.headings[self.heading] += data

    def handle_endtag(self, tag):
        if tag == "h3":
            self.heading = None
        if tag == "article":
            self.entry = None


def local_target(page, value, pages):
    link = urlsplit(value)
    if link.scheme or link.netloc:
        return None
    target = (page.parent / unquote(link.path)).resolve() if link.path else page
    if target.is_dir():
        target = target / "index.html"
    fragment = unquote(link.fragment)
    if not target.is_relative_to(SITE) or not target.is_file():
        raise SystemExit(f"{page.relative_to(ROOT)}: missing local target {value}")
    if fragment and target.suffix == ".html":
        if target not in pages or fragment not in pages[target].ids:
            raise SystemExit(f"{page.relative_to(ROOT)}: missing anchor {value}")
    return target, fragment


def check_links(pages):
    for page, guide in pages.items():
        for value in guide.links:
            local_target(page, value, pages)
        for value in guide.moves.values():
            dest = local_target(page, value, pages)
            if dest is None or dest[0] not in pages or dest[1] in pages[dest[0]].moves:
                raise SystemExit(f"{page.relative_to(ROOT)}: old links must go directly to a guide page: {value}")
            if dest[0] == page:
                raise SystemExit(f"{page.relative_to(ROOT)}: old links must lead to another page: {value}")

    stylesheet = SITE / "styles.css"
    for value in re.findall(r'url\("([^"]+)"\)', stylesheet.read_text(encoding="utf-8")):
        local_target(stylesheet, value, pages)


def verify_markdown(name, pages):
    source = ROOT / name
    site_host = "nicolas-found42.github.io"
    site_prefix = "/photo-splat-studio/"
    for value in re.findall(r"\]\(([^)]+)\)", source.read_text(encoding="utf-8")):
        split = urlsplit(value)
        if split.netloc == site_host and split.path.startswith(site_prefix):
            relative = split.path.removeprefix(site_prefix) or "index.html"
            site_url = relative + (f"#{split.fragment}" if split.fragment else "")
            local_target(SITE / "index.html", site_url, pages)
        elif not split.scheme and not split.netloc and split.path:
            if not (ROOT / unquote(split.path)).is_file():
                raise SystemExit(f"{name}: missing file {value}")


def verify_interface(pages):
    reference = SITE / "reference/index.html"
    learn = SITE / "learn/index.html"
    guide = pages[reference]
    if any(page != reference and parsed.entries for page, parsed in pages.items()):
        raise SystemExit("Control entries must be on the Reference page")
    desktop_sources = ["desktop/ui/index.html", "desktop/ui/app.js"]
    sources = [
        (DESKTOP, "\n".join((ROOT / path).read_text() for path in desktop_sources)),
        (BLENDER, (ROOT / "blender_extension/__init__.py").read_text()),
    ]
    expected = DESKTOP | BLENDER
    for entries, source in sources:
        for entry, label in entries.items():
            if label not in source:
                raise SystemExit(f"{entry}: the public label changed in the app")
    known_sidebar_operators = {"choose_photos", "clear_media", "submit", "refresh", "job_action", "import_job", "add_views"}
    sidebar = sources[1][1].split("class VIEW3D_PT_photo_splat_studio(", 1)[1].split("_CLASSES = ", 1)[0]
    sidebar_operators = set(re.findall(r'\.operator\("photo_splat_studio\.(\w+)"', sidebar))
    if sidebar_operators != known_sidebar_operators:
        raise SystemExit(f"Review Reference coverage for sidebar operator changes: {sidebar_operators ^ known_sidebar_operators}")
    aliases = {
        "studio": ("Studio",), "history": ("History",), "remove-file": ("Remove file",),
        "retry": ("Retry", "Retry Job"), "cancel-job": ("Cancel job", "Cancel Job"),
        "add-more-views": ("Add more views", "Add More Views"), "quality": ("Quality",),
        "choose-files": ("Choose files", "Add files"),
        "studio-jobs": ("Studio Jobs", "Refresh Studio Jobs"),
    }
    for entry, source_name in expected.items():
        expected_labels = aliases.get(entry, (source_name,))
        found = set(guide.headings.get(entry, "").split(" / "))
        if set(expected_labels) != found:
            raise SystemExit(f"{entry}: Reference heading should use {expected_labels}, found {found}")
    if guide.entries != Counter(expected.keys()):
        raise SystemExit(f"Reference entries must match the shipped control inventory: {guide.entries}")
    for entry in expected:
        links = guide.entry_concepts.get(entry, [])
        targets = [local_target(reference, url, pages) for url in links]
        if not any(target and target[0] == learn and target[1].startswith("learn-") for target in targets):
            raise SystemExit(f"{entry}: link this entry to a Learn concept")
    for entry, anchor in guide.entry_anchors.items():
        if entry != anchor:
            raise SystemExit(f"{entry}: the Reference anchor must use its stable ID")
    for page, parsed in pages.items():
        for entry, target in parsed.controls:
            if entry not in expected or not target or local_target(page, target, pages) != (reference, entry):
                raise SystemExit(f"{page.relative_to(ROOT)}: invalid Reference link: {entry} -> {target}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record-urls", action="store_true")
    parser.add_argument("--previous", help="Base commit to check for missing redirects or anchor aliases")
    args = parser.parse_args()

    pages = {}
    urls = []
    for page in sorted(SITE.rglob("*.html")):
        guide = Guide()
        guide.feed(page.read_text(encoding="utf-8"))
        duplicates = [anchor for anchor, count in guide.ids.items() if count > 1]
        if duplicates:
            raise SystemExit(f"{page.name}: duplicate IDs {duplicates}")
        pages[page] = guide
        url = "/" + page.relative_to(SITE).as_posix()
        if page.name == "index.html":
            url = url.removesuffix("index.html")
        urls.extend([url, *(f"{url}#{anchor}" for anchor in sorted(guide.ids))])

    check_links(pages)
    verify_interface(pages)
    verify_markdown("README.md", pages)
    verify_markdown("GLOSSARY.md", pages)
    inventory = "\n".join(urls) + "\n"
    if not args.record_urls and URLS.read_text(encoding="utf-8") != inventory:
        raise SystemExit("Update docs/site/urls.txt after preserving previous URLs and anchor aliases")

    if args.previous and args.previous != "0" * 40:
        relative_urls = str(URLS.relative_to(ROOT))
        tracked = subprocess.check_output(
            ["git", "ls-tree", "--name-only", args.previous, "--", relative_urls],
            cwd=ROOT, text=True,
        )
        if tracked.strip():
            previous = subprocess.check_output(
                ["git", "show", f"{args.previous}:{relative_urls}"], cwd=ROOT, text=True,
            )
            removed = set(previous.splitlines()) - set(urls)
            if removed:
                raise SystemExit(f"Previous URLs need redirects or anchor aliases: {sorted(removed)}")
    if args.record_urls:
        URLS.write_text(inventory, encoding="utf-8")
    print(f"Checked {len(urls)} URLs and anchors, {len(pages)} pages, and {len(DESKTOP | BLENDER)} control entries")


if __name__ == "__main__":
    main()

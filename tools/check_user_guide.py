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
        self.entry_concepts = set()
        self.headings = {}
        self.heading = None
        self.controls = []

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
        if "data-control" in attrs:
            self.controls.append((attrs["data-control"], attrs.get("href")))
        for key in ("href", "src", "poster"):
            if attrs.get(key):
                self.links.append(attrs[key])
        if self.entry and attrs.get("href", "").startswith("#learn-"):
            self.entry_concepts.add(self.entry)

    def handle_data(self, data):
        if self.heading:
            self.headings[self.heading] += data

    def handle_endtag(self, tag):
        if tag == "h3":
            self.heading = None
        if tag == "article":
            self.entry = None


def check_links(pages):
    for page, guide in pages.items():
        for value in guide.links:
            link = urlsplit(value)
            if link.scheme or link.netloc:
                continue
            target = (page.parent / unquote(link.path)).resolve() if link.path else page
            if target.is_dir():
                target = target / "index.html"
            if not target.is_relative_to(SITE) or not target.is_file():
                raise SystemExit(f"{page.name}: missing local target {value}")
            if link.fragment and target.suffix == ".html":
                if target not in pages or unquote(link.fragment) not in pages[target].ids:
                    raise SystemExit(f"{page.name}: missing anchor {value}")


def verify_readme(guide):
    readme = ROOT / "README.md"
    pages_host = "nicolas-found42.github.io"
    site_prefix = "/photo-splat-studio/"
    for value in re.findall(r"\]\(([^)]+)\)", readme.read_text(encoding="utf-8")):
        split = urlsplit(value)
        if split.netloc == pages_host and split.path.startswith(site_prefix):
            relative = unquote(split.path.removeprefix(site_prefix))
            target = SITE / (relative or "index.html")
            if not target.is_file() or (split.fragment and unquote(split.fragment) not in guide.ids):
                raise SystemExit(f"README: missing guide target {value}")
        elif not split.scheme and not split.netloc and split.path:
            if not (ROOT / unquote(split.path)).is_file():
                raise SystemExit(f"README: missing local file {value}")


def verify_interface(guide):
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
    if set(expected) != guide.entry_concepts:
        raise SystemExit("Every Reference entry must link to a Learn concept")
    for entry, anchor in guide.entry_anchors.items():
        if entry != anchor:
            raise SystemExit(f"{entry}: the Reference anchor must use its stable ID")
    for entry, target in guide.controls:
        if entry not in expected or target != f"#{entry}":
            raise SystemExit(f"Invalid Reference link: {entry} -> {target}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record-urls", action="store_true")
    parser.add_argument("--previous", help="Base commit to check for missing redirects or anchor aliases")
    args = parser.parse_args()

    pages = {}
    urls = []
    for page in sorted(SITE.glob("*.html")):
        guide = Guide()
        guide.feed(page.read_text(encoding="utf-8"))
        duplicates = [anchor for anchor, count in guide.ids.items() if count > 1]
        if duplicates:
            raise SystemExit(f"{page.name}: duplicate IDs {duplicates}")
        pages[page] = guide
        url = "/" if page.name == "index.html" else f"/{page.name}"
        urls.extend([url, *(f"{url}#{anchor}" for anchor in sorted(guide.ids))])

    check_links(pages)
    verify_interface(pages[SITE / "index.html"])
    verify_readme(pages[SITE / "index.html"])
    inventory = "\n".join(urls) + "\n"
    if args.record_urls:
        URLS.write_text(inventory, encoding="utf-8")
    elif URLS.read_text(encoding="utf-8") != inventory:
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
    print(f"Checked {len(urls)} URLs and anchors, {len(pages)} page, and {len(DESKTOP | BLENDER)} control entries")


if __name__ == "__main__":
    main()

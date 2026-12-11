"""MkDocs hooks: search/answer-engine friendly output without touching the Markdown.

* Gives every page a meta description from its first paragraph (GitHub would show a
  front-matter block as a table, so the descriptions are derived at build time), cut to
  what search results show, and the date its source last changed in git.
* Marks pages that only say where their content moved, so they are not indexed and
  stay out of the sitemap.
* Rewrites relative links that point at repository files outside ``docs/``
  (README, CHANGELOG, SECURITY, ...) to their GitHub URLs, so the site has no dead links.
* Collects the questions of the FAQ page for FAQPage structured data.
* After the build, writes ``llms.txt`` and ``llms-full.txt`` (a plain-text index and the
  full text of the docs, for language models, opening with the facts in ``extra.facts``),
  ``robots.txt`` with the sitemap, and puts each page's git date in the sitemap.
"""
from __future__ import annotations

import re
import subprocess
from datetime import date
from pathlib import Path
from urllib.parse import urljoin

REPO_BLOB = "https://github.com/agentanywhere/agentanywhere-universal-gateway/blob/main/"
_LINK = re.compile(r"(\]\()([^)\s#]+)((?:#[^)\s]*)?\))")
_FENCE = re.compile(r"^(```|~~~)")

_pages: list[dict] = []
_META_LIMIT = 160          # characters a search result shows of a description
_THIS_PAGE = re.compile(r"^This page (?:explains|describes|states plainly|lists) ", re.I)


def _git_date(path: Path) -> str | None:
    """The date the file last changed in git (YYYY-MM-DD), or None outside a full clone."""
    try:
        out = subprocess.run(["git", "log", "-1", "--format=%cs", "--", str(path)],
                             capture_output=True, text=True, timeout=10, cwd=path.parent)
    except (OSError, subprocess.SubprocessError):
        return None
    value = out.stdout.strip()
    return value if out.returncode == 0 and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) else None


def _short(text: str) -> str:
    """A description that fits a search result: whole sentences if they fit, else whole words."""
    text = _THIS_PAGE.sub(lambda m: "", text)
    text = text[:1].upper() + text[1:]
    if len(text) <= _META_LIMIT:
        return text
    cut = text[:_META_LIMIT]
    end = max(cut.rfind(". "), cut.rfind("? "))
    if end >= 80:
        return cut[:end + 1]
    return cut[:_META_LIMIT - 1].rsplit(" ", 1)[0].rstrip(",;:") + "\u2026"


def _first_paragraph(markdown: str) -> str:
    in_fence = False
    para: list[str] = []
    for raw in markdown.splitlines():
        line = raw.strip()
        if _FENCE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if not line:
            if para:
                break
            continue
        if line.startswith(("#", "|", "-", "*", ">", "<", "!", "[!", "```", "**Goal:**")) and not para:
            if line.startswith("**Goal:**"):
                para.append(line[len("**Goal:**"):].strip())
            continue
        para.append(line)
    text = " ".join(para)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)      # links -> text
    text = re.sub(r"[`*_]", "", text)                          # inline markup
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > 300:
        text = text[:297].rsplit(" ", 1)[0] + "..."
    return text


def _faq(markdown: str) -> list[dict]:
    items: list[dict] = []
    question, answer = None, []
    in_fence = False
    for raw in markdown.splitlines():
        if _FENCE.match(raw.strip()):
            in_fence = not in_fence
        if not in_fence and raw.startswith("## "):
            if question and answer:
                items.append({"q": question, "a": _plain(answer)})
            question, answer = raw[3:].strip(), []
        elif question:
            answer.append(raw)
    if question and answer:
        items.append({"q": question, "a": _plain(answer)})
    return [i for i in items if i["a"]]


def _plain(lines: list[str]) -> str:
    text = " ".join(l.strip() for l in lines if l.strip() and not l.strip().startswith(("```", "|")))
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"[`*_]", "", text)
    return re.sub(r"\s+", " ", text).strip()[:900]


def _rewrite_outside_links(markdown: str, page, config) -> str:
    docs_dir = Path(config["docs_dir"]).resolve()
    repo_root = docs_dir.parent
    here = (docs_dir / page.file.src_uri).parent

    def fix(match: re.Match) -> str:
        target = match.group(2)
        if re.match(r"^[a-z][a-z0-9+.-]*:", target) or target.startswith("/"):
            return match.group(0)
        resolved = (here / target).resolve()
        try:
            resolved.relative_to(docs_dir)
            return match.group(0)
        except ValueError:
            pass
        try:
            rel = resolved.relative_to(repo_root).as_posix()
        except ValueError:
            return match.group(0)
        if not resolved.exists():
            return match.group(0)
        kind = "tree" if resolved.is_dir() else "blob"
        base = REPO_BLOB.replace("/blob/", f"/{kind}/")
        return f"{match.group(1)}{base}{rel}{match.group(3)}"

    out, in_fence = [], False
    for line in markdown.split("\n"):
        if _FENCE.match(line.strip()):
            in_fence = not in_fence
        out.append(line if in_fence else _LINK.sub(fix, line))
    return "\n".join(out)


def on_page_markdown(markdown, page, config, files):
    if not page.meta.get("description"):
        text = _first_paragraph(markdown)
        if text and re.search(r"^\*\*Goal:\*\*", markdown, re.M):
            text = "How to " + text                      # how-to pages open with "**Goal:** <verb> ..."
        elif text:
            text = text[0].upper() + text[1:]
        page.meta["description"] = text or config["site_description"]
    page.meta["description_full"] = page.meta["description"]
    if page.is_homepage:
        page.meta["description"] = config["extra"].get("home_description") or config["site_description"].strip()
    page.meta["moved"] = page.meta["description"].startswith("This page has moved")
    if not page.meta["moved"]:
        page.meta["description"] = _short(page.meta["description"])
    modified = _git_date(Path(page.file.abs_src_path))
    if modified:
        page.meta["date_modified"] = modified
    h1 = re.search(r"^# +(.+?)\s*$", markdown, re.M)
    if h1 and not page.meta.get("title") and not page.is_homepage:
        page.meta["title"] = re.sub(r"[`*_]", "", h1.group(1))      # <title> matches the page's own heading
    if page.file.src_uri == "faq.md":
        page.meta["faq_jsonld"] = {
            "@type": "FAQPage",
            "mainEntity": [
                {"@type": "Question", "name": i["q"], "acceptedAnswer": {"@type": "Answer", "text": i["a"]}}
                for i in _faq(markdown)
            ],
        }
    markdown = _rewrite_outside_links(markdown, page, config)
    _pages.append({"title": None, "page": page, "markdown": markdown})
    return markdown


def on_post_build(config):
    site_dir = Path(config["site_dir"])
    site_url = config["site_url"].rstrip("/") + "/"
    name, summary = config["site_name"], config["site_description"].strip()

    facts = [f"- {fact}" for fact in config["extra"].get("facts", [])]
    head = [f"# {name}", "", f"> {summary}", ""] + (["## Key facts", ""] + facts + [""] if facts else [])
    lines, full = list(head), list(head)
    section = None
    groups = {"tutorials": "Tutorials", "how-to": "How-to guides", "reference": "Reference",
              "explanation": "Concepts", "docs": "Help"}
    order = {"README.md": 0, "tutorials": 1, "how-to": 2, "reference": 3, "explanation": 4}

    def sort_key(entry):
        src = entry["page"].file.src_uri
        head = src if src == "README.md" else (src.split("/")[0] if "/" in src else "docs")
        return (order.get(head, 5), src)

    # Pages that only point somewhere else are noise for a reader or a model.
    live = [e for e in _pages if not e["page"].meta.get("moved")]
    for entry in sorted(live, key=sort_key):
        page = entry["page"]
        url = urljoin(site_url, page.url)
        src = page.file.src_uri
        group = "home" if src == "README.md" else (src.split("/")[0] if "/" in src else "docs")
        if group != section:
            section = group
            if group != "home":
                lines += ["", f"## {groups[group]}", ""]
        lines.append(f"- [{page.title}]({url}): {page.meta.get('description_full', '')}")
        full += ["", "---", "", f"Source: {url}", "", entry["markdown"].strip(), ""]
    (site_dir / "llms.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (site_dir / "llms-full.txt").write_text("\n".join(full) + "\n", encoding="utf-8")
    _sitemap(site_dir, site_url)
    (site_dir / "robots.txt").write_text(
        f"User-agent: *\nAllow: /\n\nSitemap: {site_url}sitemap.xml\n", encoding="utf-8"
    )
    _pages.clear()


def _sitemap(site_dir: Path, site_url: str) -> None:
    """Drop moved pages from the sitemap and give every other page its git date."""
    path = site_dir / "sitemap.xml"
    if not path.exists():
        return
    by_url = {urljoin(site_url, e["page"].url): e["page"].meta for e in _pages}
    today = date.today().isoformat()

    def entry(match: re.Match) -> str:
        loc = re.search(r"<loc>([^<]+)</loc>", match.group(0)).group(1)
        meta = by_url.get(loc, {})
        if meta.get("moved"):
            return ""
        lastmod = meta.get("date_modified", today)
        return f"<url><loc>{loc}</loc><lastmod>{lastmod}</lastmod></url>"

    xml = re.sub(r"<url>.*?</url>", entry, path.read_text(encoding="utf-8"), flags=re.S)
    xml = re.sub(r"\n\s*\n", "\n", xml)
    path.write_text(xml, encoding="utf-8")
    gz = site_dir / "sitemap.xml.gz"
    if gz.exists():
        import gzip
        gz.write_bytes(gzip.compress(xml.encode("utf-8")))

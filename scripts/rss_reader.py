# /// script
# requires-python = ">=3.15"
# dependencies = [
#   "feedparser-rs==0.9.1",
# ]
# ///

"""Configurable RSS Feed Fetcher - Uses feedparser-rs.

Examples:
    # Markdown output, all articles from the last 14 days
    uv run scripts/rss_reader.py --input scripts/feeds.txt --output src/rss.md

    # HTML output, latest article per feed, no date window
    uv run scripts/rss_reader.py --input scripts/feeds.txt --days 0 --limit 1 --output src/rss.html

    # Markdown output, latest 2 per feed within 7 days
    uv run scripts/rss_reader.py --input scripts/feeds.txt --days 7 --limit 2 --output src/rss.md
"""

import argparse
import html
import logging
import textwrap
from collections.abc import Collection
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from time import perf_counter

import feedparser_rs  # ty: ignore[import-not-found]

logger = logging.getLogger(__name__)
USER_AGENT = "RSS-Reader/1.0 (https://kbaikov.github.io/rss.html)"


@dataclass
class Article:
    title: str
    link: str
    published: date
    feed_title: str


def fetch_feed(url: str) -> feedparser_rs.FeedParserDict | None:
    logger.debug("Fetching url: %s", url)

    try:
        feed = feedparser_rs.parse_url(url, user_agent=USER_AGENT)
    except feedparser_rs.FetchError as exc:
        logger.warning("Failed to fetch %s: %s", url, exc)
        return None
    except Exception:
        logger.exception("Unexpected error fetching %s", url)
        return None

    if feed.bozo:
        logger.warning("Bad feed at url: %s", url)
        return None

    return feed


def fetch_all_feeds(
    feed_urls: Collection[str],
) -> list[feedparser_rs.FeedParserDict | None]:
    logger.info("Fetching %s feeds...", len(feed_urls))

    with ThreadPoolExecutor() as executor:
        futures = [executor.submit(fetch_feed, url) for url in feed_urls]
        return [future.result() for future in futures]


def parse_articles(
    article_feeds: list[feedparser_rs.FeedParserDict | None],
    days_back: int,
    limit: int | None,
) -> list[Article]:
    """Parse articles from feeds.

    days_back == 0 disables the date filter.
    limit is an optional per-feed cap applied after sorting newest-first.
    """
    cutoff_date: date | None = None
    if days_back > 0:
        cutoff_date = datetime.now(tz=UTC).date() - timedelta(days=days_back)

    articles: list[Article] = []

    for feed in article_feeds:
        if not feed:
            continue

        feed_title = feed.feed.get("title", "Unknown feed")
        feed_articles: list[Article] = []

        for entry in feed.entries:
            article_date_tuple = (
                entry.get("published_parsed")
                or entry.get("updated_parsed")
                or entry.get("created_parsed")
            )
            if not article_date_tuple:
                continue

            try:
                published = date(*article_date_tuple[:3])
            except (TypeError, ValueError):
                logger.warning("Invalid date in feed %s: %s", feed_title, entry)
                continue

            if cutoff_date is not None and published <= cutoff_date:
                continue

            link = entry.get("link", "")
            if not link:
                continue
            title = entry.get("title", "No title")

            feed_articles.append(Article(title, link, published, feed_title))

        # newest first, then cap per feed
        feed_articles.sort(key=lambda a: a.published, reverse=True)
        if limit is not None:
            feed_articles = feed_articles[:limit]
        articles.extend(feed_articles)

    return articles


def _describe_selection(days_back: int, limit: int | None) -> tuple[str, str]:
    """Return (date_desc, cap_desc) strings for the summary header."""
    if days_back > 0:
        date_desc = f"the last {days_back} days"
    else:
        date_desc = "no date window"

    if limit is not None:
        cap_desc = f"up to {limit} article{'s' if limit != 1 else ''} per feed"
    else:
        cap_desc = "no per-feed cap"

    return date_desc, cap_desc


def generate_md_output(
    articles: list[Article],
    output_file: Path,
    days_back: int,
    limit: int | None,
) -> None:
    date_desc, cap_desc = _describe_selection(days_back, limit)
    generated_on = datetime.now(tz=UTC).date().strftime("%Y-%m-%d %A")

    md_content = textwrap.dedent(f"""\

        Generated on: {generated_on}

        Showing: {date_desc}, {cap_desc}

        Total articles: {len(articles)}

        ## Articles

        """)

    for article in articles:
        md_article = textwrap.dedent(f"""
            - [{article.title}]({article.link})

                {article.feed_title} {article.published}
            """)

        md_content += md_article

    output_file.write_text(md_content, encoding="utf-8")


def generate_html_output(
    articles: list[Article],
    output_file: Path,
    days_back: int,
    limit: int | None,
) -> None:
    date_desc, cap_desc = _describe_selection(days_back, limit)
    generated_on = datetime.now(tz=UTC).date().strftime("%Y-%m-%d %A")

    items_html = []
    for article in articles:
        title = html.escape(article.title, quote=True)
        link = html.escape(article.link, quote=True)
        feed = html.escape(article.feed_title, quote=True)
        published = article.published.isoformat()
        items_html.append(
            f"""    <li>
      <a href="{link}">{title}</a>
      <div class="meta">{feed} &middot; <time datetime="{published}">{published}</time></div>
    </li>"""
        )

    items_block = "\n".join(items_html)

    doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>RSS Digest</title>
  <style>
    :root {{ color-scheme: light dark; }}
    body {{
      font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
      max-width: 48rem;
      margin: 2rem auto;
      padding: 0 1rem;
      line-height: 1.5;
    }}
    h1 {{ font-size: 1.5rem; margin-bottom: 0.25rem; }}
    .summary {{ color: #666; margin: 0 0 1.5rem; }}
    @media (prefers-color-scheme: dark) {{ .summary {{ color: #aaa; }} }}
    ul {{ list-style: none; padding: 0; }}
    li {{ padding: 0.75rem 0; border-bottom: 1px solid #ddd; }}
    @media (prefers-color-scheme: dark) {{ li {{ border-color: #333; }} }}
    a {{ color: #0b5fff; text-decoration: none; }}
    a:hover {{ text-decoration: underline; }}
    .meta {{ font-size: 0.85rem; color: #666; margin-top: 0.25rem; }}
    @media (prefers-color-scheme: dark) {{ .meta {{ color: #aaa; }} }}
  </style>
</head>
<body>
  <h1>RSS Digest</h1>
  <p class="summary">
    Generated on {generated_on} &middot; {date_desc}, {cap_desc} &middot; {len(articles)} articles
  </p>
  <ul>
{items_block}
  </ul>
</body>
</html>
"""

    output_file.write_text(doc, encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Fetch recent articles from RSS/Atom feeds and generate output",
    )
    parser.add_argument(
        "--input",
        type=Path,
        required=True,
        help="File containing feed URLs (one per line)",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=14,
        help=(
            "Only include articles published within the last N days "
            "(default: 14). Use 0 to disable the date filter."
        ),
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help=(
            "Keep at most N articles per feed (e.g. 1 for latest only). "
            "Omit for no per-feed cap."
        ),
    )
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="Output file. Should be an *.md or *.html file.",
    )
    parser.add_argument(
        "--verbose",
        default=False,
        action="store_true",
        help="Enable debug output.",
    )

    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO if not args.verbose else logging.DEBUG,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    if args.days < 0:
        parser.error("Days should be 0 (disabled) or a positive integer")
    if args.limit is not None and args.limit <= 0:
        parser.error("Limit should be a positive integer")

    if args.output.suffix not in (".md", ".html"):
        raise ValueError(
            f"Unsupported output file extension: {args.output.suffix}. Use .md or .html"
        )

    try:
        feed_urls = {
            url
            for line in args.input.read_text(encoding="utf-8").splitlines()
            if (url := line.strip()) and not url.startswith("#")
        }
    except FileNotFoundError:
        parser.error(f"The input file should exist: {args.input}")

    start_time = perf_counter()
    articles_raw = fetch_all_feeds(feed_urls)
    fetch_end_time = perf_counter()
    logger.info("Fetched in: %.2f sec", fetch_end_time - start_time)
    articles = parse_articles(articles_raw, args.days, args.limit)
    logger.info("Found %s articles", len(articles))
    if not articles:
        parser.error("No articles found; refusing to overwrite the output")
    articles.sort(key=lambda a: a.published, reverse=True)

    if args.output.suffix == ".md":
        generate_md_output(articles, args.output, args.days, args.limit)
    else:
        generate_html_output(articles, args.output, args.days, args.limit)


if __name__ == "__main__":
    main()

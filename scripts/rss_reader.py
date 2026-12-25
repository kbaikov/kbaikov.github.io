# /// script
# requires-python = ">=3.15"
# dependencies = [
#   "feedparser-rs==0.9.1",
# ]
# ///

"""Configurable RSS Feed Fetcher - Uses feedparser-rs.

Example:
    uv run scripts/rss_reader.py --input scripts/feeds.txt --days 14 --output src/rss.md
"""

import argparse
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
    article_feeds: list[feedparser_rs.FeedParserDict | None], days_back: int
) -> list[Article]:
    cutoff_date = datetime.now(tz=UTC).date() - timedelta(days=days_back)
    recent_articles: list[Article] = []

    for feed in article_feeds:
        if not feed:
            continue

        feed_title = feed.feed.get("title", "Unknown feed")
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
            if published <= cutoff_date:
                continue

            link = entry.get("link", "")
            if not link:
                continue
            title = entry.get("title", "No title")

            recent_articles.append(Article(title, link, published, feed_title))

    return recent_articles


def generate_md_output(
    articles: list[Article], output_file: Path, days_back: int
) -> None:
    md_content = textwrap.dedent(f"""\
        ---
        
        Generated on: {datetime.now(tz=UTC).date().strftime("%Y-%m-%d %A")}

        Showing articles from the last: {days_back} days
        
        Total articles: {len(articles)}
        
        ---


        ## Articles

        """)

    for article in articles:
        md_article = textwrap.dedent(f"""
            - [{article.title}]({article.link})

                {article.feed_title} {article.published}
            """)

        md_content += md_article

    output_file.write_text(md_content, encoding="utf-8")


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
        "--days", type=int, default=14, help="Number of days back to check"
    )
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="Output file. Should be an *.md file.",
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

    if args.days <= 0:
        parser.error("Days should be a positive integer")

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
    articles = parse_articles(articles_raw, args.days)
    logger.info("Found %s recent articles", len(articles))
    if not articles:
        parser.error("No recent articles found; refusing to overwrite the output")
    articles.sort(key=lambda a: a.published, reverse=True)

    if args.output.suffix == ".md":
        generate_md_output(articles, args.output, args.days)
    else:
        raise ValueError(
            f"Unsupported output file extension: {args.output.suffix}. Use .md"
        )


if __name__ == "__main__":
    main()

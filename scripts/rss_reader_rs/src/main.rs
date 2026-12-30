use std::{
    cmp::Reverse,
    collections::HashSet,
    fs, io,
    panic::{self, AssertUnwindSafe},
    path::{Path, PathBuf},
    process::ExitCode,
    sync::mpsc,
    thread,
    time::Instant,
};

use clap::Parser;
use feedparser_rs::{ParsedFeed, parse_url};
use jiff::{Span, Timestamp, civil::Date, tz::TimeZone};
use log::{LevelFilter, debug, info, warn};

const USER_AGENT: &str = "RSS-Reader/1.0 (https://kbaikov.github.io/rss.html)";

#[derive(Parser)]
#[command(about = "Fetch recent articles from RSS/Atom feeds and generate output")]
struct Args {
    /// File containing feed URLs (one per line)
    #[arg(long, value_name = "FILE")]
    input: PathBuf,

    /// Number of days back to check
    #[arg(long, default_value_t = 14, allow_hyphen_values = true)]
    days: i32,

    /// Output file. Should be an *.md file
    #[arg(long, value_name = "FILE")]
    output: PathBuf,

    /// Enable debug output
    #[arg(long)]
    verbose: bool,
}

struct Article {
    title: String,
    link: String,
    published: Date,
    feed_title: String,
}

fn read_feed_urls(path: &Path) -> io::Result<Vec<String>> {
    let content = fs::read_to_string(path)?;
    let mut seen = HashSet::new();

    Ok(content
        .lines()
        .map(str::trim)
        .filter(|url| !url.is_empty() && !url.starts_with('#'))
        .filter(|url| seen.insert((*url).to_owned()))
        .map(str::to_owned)
        .collect())
}

fn fetch_feed(url: &str) -> Option<ParsedFeed> {
    debug!("Fetching url: {url}");

    let result = panic::catch_unwind(AssertUnwindSafe(|| {
        parse_url(url, None, None, Some(USER_AGENT))
    }));

    match result {
        Ok(Ok(feed)) => {
            if feed.bozo {
                warn!("Bad feed at url: {url}");
                None
            } else {
                Some(feed)
            }
        }
        Ok(Err(err)) => {
            warn!("Failed to fetch {url}: {err}");
            None
        }
        Err(_) => {
            warn!("Unexpected error fetching {url}");
            None
        }
    }
}

fn fetch_all_feeds(feed_urls: &[String]) -> Vec<Option<ParsedFeed>> {
    info!("Fetching {} feeds...", feed_urls.len());
    let (tx, rx) = mpsc::channel();

    thread::scope(|scope| {
        for (index, url) in feed_urls.iter().enumerate() {
            let tx = tx.clone();
            scope.spawn(move || {
                let _ = tx.send((index, fetch_feed(url)));
            });
        }
        drop(tx);

        let mut feeds: Vec<Option<ParsedFeed>> = (0..feed_urls.len()).map(|_| None).collect();
        for (index, feed) in rx {
            feeds[index] = feed;
        }
        feeds
    })
}

fn parse_articles(article_feeds: &[Option<ParsedFeed>], days_back: i32) -> Vec<Article> {
    let today = Timestamp::now().to_zoned_datetime(TimeZone::UTC).date();
    let cutoff = today - Span::new().days(i64::from(days_back));
    let mut articles = Vec::new();

    for feed in article_feeds.iter().flatten() {
        let feed_title = feed
            .feed
            .title
            .clone()
            .unwrap_or_else(|| "Unknown feed".to_owned());

        for entry in &feed.entries {
            let Some(timestamp) = entry.published.or(entry.updated).or(entry.created) else {
                continue;
            };
            let published = timestamp.to_zoned_datetime(TimeZone::UTC).date();
            if published <= cutoff {
                continue;
            }

            let Some(link) = entry.link.as_ref().filter(|link| !link.is_empty()).cloned() else {
                continue;
            };
            let title = entry.title.clone().unwrap_or_else(|| "No title".to_owned());

            articles.push(Article {
                title,
                link,
                published,
                feed_title: feed_title.clone(),
            });
        }
    }

    articles
}

fn generate_md_output(articles: &[Article], output_file: &Path, days_back: i32) -> io::Result<()> {
    let generated_on = Timestamp::now()
        .to_zoned_datetime(TimeZone::UTC)
        .date()
        .strftime("%Y-%m-%d %A")
        .to_string();

    let mut md_content = format!(
        "---\n\nGenerated on: {generated_on}\n\nShowing articles from the last: {days_back} days\n\nTotal articles: {}\n\n---\n\n\n## Articles\n\n",
        articles.len()
    );

    for article in articles {
        md_content.push_str(&format!(
            "\n- [{}]({})\n\n    {} {}\n",
            article.title, article.link, article.feed_title, article.published
        ));
    }

    fs::write(output_file, md_content)
}

fn main() -> ExitCode {
    let args = Args::parse();

    env_logger::Builder::new()
        .filter_level(if args.verbose {
            LevelFilter::Debug
        } else {
            LevelFilter::Info
        })
        .init();

    if args.days <= 0 {
        eprintln!("error: Days should be a positive integer");
        return ExitCode::from(2);
    }

    let feed_urls = match read_feed_urls(&args.input) {
        Ok(urls) => urls,
        Err(err) => {
            eprintln!(
                "error: The input file should exist: {}: {err}",
                args.input.display()
            );
            return ExitCode::from(2);
        }
    };

    let start_time = Instant::now();
    let feeds = fetch_all_feeds(&feed_urls);
    info!("Fetched in: {:.2} sec", start_time.elapsed().as_secs_f64());

    let mut articles = parse_articles(&feeds, args.days);
    info!("Found {} recent articles", articles.len());
    if articles.is_empty() {
        eprintln!("error: No recent articles found; refusing to overwrite the output");
        return ExitCode::from(2);
    }
    articles.sort_by_key(|article| Reverse(article.published));

    if !args
        .output
        .extension()
        .and_then(|extension| extension.to_str())
        .is_some_and(|extension| extension == "md")
    {
        let suffix = args
            .output
            .extension()
            .map(|extension| format!(".{}", extension.to_string_lossy()))
            .unwrap_or_default();
        eprintln!("error: Unsupported output file extension: {suffix}. Use .md");
        return ExitCode::FAILURE;
    }

    if let Err(err) = generate_md_output(&articles, &args.output, args.days) {
        eprintln!("error: Failed to write {}: {err}", args.output.display());
        return ExitCode::FAILURE;
    }

    ExitCode::SUCCESS
}

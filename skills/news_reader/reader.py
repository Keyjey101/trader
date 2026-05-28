"""
News Reader Skill
Input:  tickers list (from watchlist) + optional date range
Output: JSON list of summarized news items with relevance scores

Sources: NewsAPI + RSS feeds (Reuters, SeekingAlpha, etc.)
Deduplication: SHA256 of (source+url)
Relevance decay: 2^(-(age_hours / half_life_hours)) — borrowed from stock-llm signal engine
"""
import hashlib
import json
import math
import os
import sys
import time
from datetime import datetime, timezone
from typing import Optional
from xml.etree import ElementTree

try:
    import feedparser
    import requests
    import yaml
except ImportError:
    sys.exit("pip install feedparser requests pyyaml")


def load_config() -> dict:
    config_path = os.path.join(os.path.dirname(__file__), "../../config.yaml")
    with open(config_path) as f:
        return yaml.safe_load(f)


# ── RSS Feed Registry ─────────────────────────────────────────────────────────
RSS_FEEDS = {
    "reuters_markets": "https://feeds.reuters.com/reuters/businessNews",
    "reuters_tech":    "https://feeds.reuters.com/reuters/technologyNews",
    "seeking_alpha":   "https://seekingalpha.com/market_currents.xml",
    "marketwatch":     "https://feeds.content.dowjones.io/public/rss/mw_realtimeheadlines",
    "yahoo_finance":   "https://finance.yahoo.com/news/rssindex",
}

# ── Deduplication store (in-memory for single run; persist in DB for production) ──
_seen_hashes: set[str] = set()


def _article_id(source: str, url: str) -> str:
    return hashlib.sha256(f"{source}|{url}".encode()).hexdigest()[:16]


def age_hours(published_dt: Optional[datetime]) -> float:
    if not published_dt:
        return 24.0
    if published_dt.tzinfo is None:
        published_dt = published_dt.replace(tzinfo=timezone.utc)
    delta = datetime.now(timezone.utc) - published_dt
    return max(0, delta.total_seconds() / 3600)


def relevance_score(age_h: float, half_life_h: float = 48.0) -> float:
    """Exponential decay: 1.0 at age=0, 0.5 at age=half_life, 0.0 asymptotically."""
    return round(math.pow(2, -(age_h / half_life_h)), 4)


def fetch_rss(feed_url: str, source_name: str, tickers: list[str], max_items: int = 20) -> list[dict]:
    """Fetch and filter RSS feed entries matching any ticker or general market news."""
    articles = []
    try:
        feed = feedparser.parse(feed_url)
        ticker_lower = [t.lower() for t in tickers]

        for entry in feed.entries[:max_items]:
            title = getattr(entry, "title", "")
            summary = getattr(entry, "summary", "")
            url = getattr(entry, "link", "")
            published = getattr(entry, "published_parsed", None)
            if published:
                published = datetime(*published[:6], tzinfo=timezone.utc)

            text_lower = (title + " " + summary).lower()
            matched_tickers = [t for t in tickers if t.lower() in text_lower]
            is_market_news = any(kw in text_lower for kw in [
                "market", "s&p", "nasdaq", "fed", "interest rate", "inflation",
                "gdp", "earnings", "stock", "investor", "wall street"
            ])

            if not matched_tickers and not is_market_news:
                continue

            art_id = _article_id(source_name, url)
            if art_id in _seen_hashes:
                continue
            _seen_hashes.add(art_id)

            age_h = age_hours(published)
            articles.append({
                "id": art_id,
                "source": source_name,
                "title": title,
                "summary": summary[:500] if summary else "",
                "url": url,
                "published_at": published.isoformat() if published else None,
                "age_hours": round(age_h, 1),
                "relevance_score": relevance_score(age_h),
                "matched_tickers": matched_tickers,
                "is_market_news": is_market_news,
            })
    except Exception as e:
        print(f"[news_reader] RSS {source_name} failed: {e}", file=sys.stderr)

    return articles


def fetch_newsapi(api_key: str, tickers: list[str], max_articles: int = 20) -> list[dict]:
    """Fetch from NewsAPI.org (free: 100 req/day, 1-month history)."""
    if not api_key:
        return []

    articles = []
    query = " OR ".join(tickers[:5]) if tickers else "stock market"
    url = "https://newsapi.org/v2/everything"
    params = {
        "q": query,
        "language": "en",
        "sortBy": "publishedAt",
        "pageSize": min(max_articles, 100),
        "apiKey": api_key,
    }

    try:
        resp = requests.get(url, params=params, timeout=10)
        resp.raise_for_status()
        data = resp.json()

        for item in data.get("articles", []):
            url_val = item.get("url", "")
            art_id = _article_id("newsapi", url_val)
            if art_id in _seen_hashes:
                continue
            _seen_hashes.add(art_id)

            published_str = item.get("publishedAt")
            published = None
            if published_str:
                try:
                    published = datetime.fromisoformat(published_str.replace("Z", "+00:00"))
                except ValueError:
                    pass

            age_h = age_hours(published)
            articles.append({
                "id": art_id,
                "source": "newsapi",
                "title": item.get("title", ""),
                "summary": (item.get("description") or "")[:500],
                "url": url_val,
                "published_at": published.isoformat() if published else None,
                "age_hours": round(age_h, 1),
                "relevance_score": relevance_score(age_h),
                "matched_tickers": [t for t in tickers if t.lower() in (item.get("title", "") + item.get("description", "")).lower()],
                "is_market_news": True,
            })
    except Exception as e:
        print(f"[news_reader] NewsAPI failed: {e}", file=sys.stderr)

    return articles


def collect_news(tickers: list[str]) -> list[dict]:
    """Collect news from all sources, sort by relevance × recency."""
    config = load_config()
    news_cfg = config.get("news", {})
    max_articles = news_cfg.get("max_articles_per_run", 30)
    half_life = news_cfg.get("relevance_half_life_hours", 48)

    all_articles = []

    for feed_name, feed_url in RSS_FEEDS.items():
        articles = fetch_rss(feed_url, feed_name, tickers, max_items=15)
        all_articles.extend(articles)
        time.sleep(0.2)

    newsapi_key = os.environ.get("NEWSAPI_KEY", "")
    if newsapi_key:
        articles = fetch_newsapi(newsapi_key, tickers, max_articles=20)
        all_articles.extend(articles)

    all_articles.sort(key=lambda x: x["relevance_score"], reverse=True)

    return all_articles[:max_articles]


def format_for_claude(articles: list[dict]) -> str:
    """Format news articles into a compact text block for Claude to summarize."""
    if not articles:
        return "No relevant news found."

    lines = ["## Recent Market News\n"]
    for i, a in enumerate(articles[:20], 1):
        ticker_tag = f"[{', '.join(a['matched_tickers'])}] " if a["matched_tickers"] else ""
        age_tag = f"({a['age_hours']:.0f}h ago)"
        lines.append(f"**{i}. {ticker_tag}{a['title']}** {age_tag}")
        if a["summary"]:
            lines.append(f"   {a['summary'][:200]}")
        lines.append(f"   Source: {a['source']} | Relevance: {a['relevance_score']}")
        lines.append("")

    return "\n".join(lines)


if __name__ == "__main__":
    tickers = sys.argv[1:] if len(sys.argv) > 1 else []
    if not tickers:
        print("Usage: python reader.py TICKER [TICKER2 ...]", file=sys.stderr)
        print("       (reads from stdin if no args and TICKERS env var set)", file=sys.stderr)
        tickers = os.environ.get("TICKERS", "AAPL MSFT GOOGL").split()

    articles = collect_news(tickers)

    output = {
        "timestamp": datetime.utcnow().isoformat() + "Z",
        "tickers": tickers,
        "article_count": len(articles),
        "articles": articles,
        "formatted_for_claude": format_for_claude(articles),
    }
    print(json.dumps(output, indent=2, default=str))

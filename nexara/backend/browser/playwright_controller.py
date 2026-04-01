"""Playwright browser controller — manages browser lifecycle and page actions.

Provides a singleton-style browser manager so that one Chromium instance is
reused across agent steps.  Every public function is ``async`` and safe to
call from the FastAPI event loop.
"""

from __future__ import annotations

from typing import Any

from playwright.async_api import (
    Browser,
    BrowserContext,
    Page,
    Playwright,
    TimeoutError as PlaywrightTimeoutError,
    async_playwright,
)

from ..logger import get_logger
from ..schemas import Observation
from .dom_cleaner import get_clean_dom, remove_agent_ids

logger = get_logger("browser")


class StaleAgentElementError(RuntimeError):
    """Raised when a planned data-agent-id no longer exists at execution time."""

# ---------------------------------------------------------------------------
# Browser manager
# ---------------------------------------------------------------------------

_playwright: Playwright | None = None
_browser: Browser | None = None
_context: BrowserContext | None = None
_page: Page | None = None


async def launch(headless: bool = True) -> Page:
    """Launch a Chromium browser and return the active page.

    If a live page already exists it is returned immediately.
    """
    global _playwright, _browser, _context, _page

    if _page and not _page.is_closed():
        return _page

    _playwright = await async_playwright().start()
    # Keep Chromium footprint lower and avoid /dev/shm pressure.
    _browser = await _playwright.chromium.launch(
        headless=headless,
        args=[
            "--disable-dev-shm-usage",
            "--no-sandbox",
            "--disable-gpu",
            "--disable-software-rasterizer",
        ],
    )
    _context = await _browser.new_context(
        viewport={"width": 1280, "height": 900},
        user_agent=(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
    )
    _page = await _context.new_page()
    logger.info("Browser launched (headless=%s)", headless)
    return _page


async def get_page() -> Page:
    """Return the current page, launching the browser if needed."""
    if _page is None or _page.is_closed():
        return await launch()
    return _page


async def close() -> None:
    """Tear down all browser resources gracefully."""
    global _playwright, _browser, _context, _page
    if _browser:
        await _browser.close()
    if _playwright:
        await _playwright.stop()
    _playwright = _browser = _context = _page = None
    logger.info("Browser closed")


# ---------------------------------------------------------------------------
# Observation
# ---------------------------------------------------------------------------

async def observe(
    url: str | None = None,
    *,
    goal: str | None = None,
    last_element_id: int | None = None,
) -> Observation:
    """Capture the current page state.

    Parameters
    ----------
    url:
        If provided the page navigates there first.
    goal:
        Natural-language task description — forwarded to DOM filtering.
    last_element_id:
        Last interacted element — forwarded to DOM filtering.

    Returns
    -------
    Observation
        Dataclass with ``screenshot``, ``dom``, and ``url``.

    Raises
    ------
    RuntimeError
        If the resulting URL is empty or about:blank unexpectedly.
    """
    page = await get_page()

    if url:
        await page.goto(url, wait_until="domcontentloaded", timeout=30_000)
        try:
            # Some sites (chat apps, dashboards, streaming UIs) never become network-idle.
            await page.wait_for_load_state("networkidle", timeout=15_000)
        except PlaywrightTimeoutError:
            logger.warning("Network idle timeout for %s; continuing with current DOM state", page.url)

    # Wait for page to stabilise
    await page.wait_for_load_state("domcontentloaded", timeout=10_000)

    current_url: str = page.url
    if not current_url or current_url == "about:blank":
        raise RuntimeError(f"Page URL is invalid after navigation: {current_url!r}")

    # Remove stale ids before re-labelling
    await remove_agent_ids(page)

    dom = await get_clean_dom(page, goal=goal, last_element_id=last_element_id)
    screenshot = await page.screenshot(type="jpeg", quality=50, full_page=False)

    logger.info("Observed %s (%d DOM lines)", current_url, dom.count("\n") + 1)
    return Observation(screenshot=screenshot, dom=dom, url=current_url)


# ---------------------------------------------------------------------------
# Action executors
# ---------------------------------------------------------------------------

async def _ensure_element(page: Page, selector: str) -> None:
    """Wait for the element to exist, then scroll it into view."""
    try:
        handle = await page.wait_for_selector(selector, state="attached", timeout=8_000)
    except PlaywrightTimeoutError as exc:
        raise StaleAgentElementError(
            f"Planned target disappeared before execution: {selector}"
        ) from exc
    if handle:
        await handle.scroll_into_view_if_needed(timeout=3_000)


async def click(element_id: int) -> None:
    """Click the element with the given ``data-agent-id``."""
    page = await get_page()
    selector = f'[data-agent-id="{element_id}"]'
    await _ensure_element(page, selector)
    logger.info("CLICK %s", selector)
    await page.click(selector, timeout=10_000)
    await page.wait_for_load_state("domcontentloaded", timeout=10_000)


async def type_text(element_id: int, text: str) -> None:
    """Fill text into the element with the given ``data-agent-id``."""
    page = await get_page()
    selector = f'[data-agent-id="{element_id}"]'
    await _ensure_element(page, selector)
    logger.info("TYPE %s -> '%s'", selector, text)
    await page.fill(selector, text, timeout=10_000)


async def scroll(direction: str = "down") -> None:
    """Scroll the viewport up or down by 600 px."""
    page = await get_page()
    delta = 600 if direction.lower() == "down" else -600
    logger.info("SCROLL %s (%+d px)", direction, delta)
    await page.evaluate(f"window.scrollBy(0, {delta})")
    await page.wait_for_timeout(500)


async def extract_table(element_id: int) -> list[list[str]]:
    """Extract rows from a ``<table>`` element as a list-of-lists.

    Parameters
    ----------
    element_id:
        ``data-agent-id`` of the target table.

    Returns
    -------
    list[list[str]]
        Each inner list is one row of cell texts.
    """
    page = await get_page()
    selector = f'[data-agent-id="{element_id}"]' if element_id > 0 else None

    if selector is not None:
        await _ensure_element(page, selector)
        logger.info("EXTRACT container %s", selector)
    else:
        logger.info("EXTRACT container whole-page")

    rows: list[list[str]] = await page.evaluate(
        """
        (selector) => {
            const root = selector ? document.querySelector(selector) : document;
            if (!root) return [];

            const toAbsUrl = (href) => {
                try {
                    return new URL(href, document.baseURI).href;
                } catch {
                    return href || '';
                }
            };

            const isNoiseLink = (a) => {
                const href = (a.getAttribute('href') || '').trim().toLowerCase();
                if (!href) return true;
                if (href.startsWith('#') || href.startsWith('javascript:') || href.startsWith('mailto:') || href.startsWith('tel:')) return true;
                if (a.closest('nav, header, footer, .breadcrumb, .breadcrumbs, .navbar, .menu, .sidebar, .pagination, .side_categories')) return true;
                // HN-style meta-links: /from?site=..., /user?id=..., /item?id=... vote/comment buttons
                if (href.includes('/from?site=') || href.includes('/user?id=') || href.includes('vote') || href.includes('?id=')) return true;
                return false;
            };

            // 1) Native table extraction
            const table = root.matches && root.matches('table') ? root : root.querySelector('table');
            if (table) {
                const tableRows = [];
                table.querySelectorAll('tr').forEach(tr => {
                    const cells = [];
                    tr.querySelectorAll('th, td').forEach(td => {
                        cells.push((td.innerText || '').trim());
                    });
                    if (cells.length) tableRows.push(cells);
                });
                if (tableRows.length) return tableRows;
            }

            // 2) Quote-style extraction (quotes.toscrape and similar patterns)
            const quoteSelector = '.quote, blockquote, [itemtype*="Quotation"]';
            const rootQuoteNodes = Array.from(root.querySelectorAll(quoteSelector));
            const docQuoteNodes = Array.from(document.querySelectorAll(quoteSelector));
            const host = (document.location.hostname || '').toLowerCase();
            const useDocumentQuotes = (
                host.includes('quotes.toscrape.com')
                || (rootQuoteNodes.length === 0 && docQuoteNodes.length >= 3)
            );
            const quoteNodes = useDocumentQuotes ? docQuoteNodes : rootQuoteNodes;
            if (quoteNodes.length) {
                const quoteRows = [['quote', 'author']];
                const seenQuotes = new Set();
                quoteNodes.forEach((node) => {
                    const quoteText = (
                        node.querySelector('.text, [itemprop="text"]')?.innerText
                        || node.querySelector('blockquote')?.innerText
                        || node.innerText
                        || ''
                    ).trim();
                    const authorText = (
                        node.querySelector('.author, [itemprop="author"]')?.innerText
                        || node.querySelector('[itemprop="author"]')?.innerText
                        || ''
                    ).trim();
                    const key = quoteText + '|' + authorText;
                    if (quoteText && !seenQuotes.has(key)) {
                        seenQuotes.add(key);
                        quoteRows.push([quoteText, authorText]);
                    }
                });
                if (quoteRows.length > 1) {
                    return quoteRows.slice(0, 201); // header + up to 200 quote rows
                }
            }

            // 3) Product-card extraction (books and e-commerce style pages)
            const productRoot = (
                root.matches
                && root.matches('a[href]')
                && document.querySelectorAll('article.product_pod, li.product, .product-card, article.product_page').length >= 1
            ) ? document : root;
            const productCards = productRoot.querySelectorAll('article.product_pod, li.product, .product-card, article.product_page');
            if (productCards.length) {
                const productRows = [['title', 'price', 'availability', 'url']];
                const seen = new Set();
                productCards.forEach((card) => {
                    const link = card.querySelector('h3 a, a[title], a[href]');
                    const detailTitle = card.querySelector('.product_main h1, h1')?.innerText || '';
                    const title = (
                        detailTitle
                        ||
                        link?.getAttribute('title')
                        || link?.innerText
                        || card.querySelector('[class*=title]')?.innerText
                        || ''
                    ).trim();
                    const price = (
                        card.querySelector('.price_color, .price, [class*=price]')?.innerText
                        || ''
                    ).trim();
                    const availability = (
                        card.querySelector('.availability, [class*=stock], [class*=availability]')?.innerText
                        || ''
                    ).trim();
                    const href = link?.getAttribute('href') || '';
                    const url = toAbsUrl((href || document.location.href).trim());

                    // Mandatory fields for product extraction quality.
                    if (!title || !price) return;

                    const key = title + '|' + price + '|' + url;
                    if (seen.has(key)) return;
                    seen.add(key);
                    productRows.push([title, price, availability, url]);
                });
                if (productRows.length > 1) {
                    return productRows.slice(0, 201); // header + up to 200 products
                }
            }

            // 4) News-link extraction (Hacker News and similar list pages)
            const newsRoot = (
                root.matches
                && root.matches('a[href]')
                && document.querySelectorAll('.titleline > a:first-child, a.storylink').length >= 5
            ) ? document : root;

            const linkCandidates = [];
            if (root.matches && root.matches('a[href]')) {
                linkCandidates.push(root);
            }
            // Use :first-child instead of bare > a to skip the HN domain labels
            newsRoot.querySelectorAll('.titleline > a:first-child, a.storylink, .athing .title a:first-child, main a[href], article a[href], section a[href]').forEach((a) => {
                linkCandidates.push(a);
            });

            if (linkCandidates.length) {
                const linkRows = [['title', 'url']];
                const seen = new Set();
                linkCandidates.forEach((a) => {
                    if (!a || isNoiseLink(a)) return;
                    const title = ((a.getAttribute('title') || a.innerText || '')).trim();
                    const href = (a.getAttribute('href') || '').trim();
                    if (!title || !href) return;
                    if (title.length < 6) return;
                    const words = title.split(/\\s+/).filter(Boolean).length;
                    // Filter pure domain strings like "example.com" (no spaces, has a dot but no path words)
                    if (words < 2 && /^[a-z0-9.-]+\.[a-z]{2,}$/.test(title.toLowerCase())) return;
                    if (words < 2 && title.length < 20) return;
                    const absUrl = toAbsUrl(href);
                    const key = title + '|' + absUrl;
                    if (seen.has(key)) return;
                    seen.add(key);
                    linkRows.push([title, absUrl]);
                });
                if (linkRows.length > 1) {
                    return linkRows.slice(0, 201); // header + up to 200 links
                }
            }

            // 5) Generic list fallback
            const listItems = root.querySelectorAll('li');
            if (listItems.length) {
                const listRows = [['item']];
                listItems.forEach((li) => {
                    const txt = (li.innerText || '').trim();
                    if (txt) listRows.push([txt]);
                });
                if (listRows.length > 1) return listRows.slice(0, 11);
            }

            return [];
        }
        """,
        selector,
    )
    logger.info("Extracted %d rows", len(rows))
    return rows

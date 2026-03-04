# Nordstrom Rack Popular Products Crawler

A data collection tool that scrapes **popular women's clothing products** from [Nordstrom Rack](https://www.nordstromrack.com), leveraging the site's internal recommendation API and Chrome DevTools Protocol (CDP) to bypass bot detection. Outputs structured data to Excel with embedded product images.

---

## Preview

![Web UI — 505 products across 10 categories, ranked by real-time viewing count](assets/Dashboard.png)

![Excel Output — per-category sheets with embedded images, prices, sizes, and full product details](assets/Output_Data.png)

---

## Features

- **Anti-detection browser automation** — Uses CDP (Chrome DevTools Protocol) instead of Selenium/headless Chrome to avoid fingerprinting
- **Recommendation API integration** — Calls Nordstrom Rack's internal `/recommendations/v2` endpoint to surface "Popular" products per category
- **Full product detail extraction** — Scrapes PDP (Product Detail Pages) for descriptions, features, sizing, and availability
- **Image downloading** — Bulk downloads product images and embeds them directly into Excel sheets
- **Incremental saving** — Auto-saves every 10 products collected, preventing data loss on interruption
- **Proxy rotation support** — Integrates with Bright Data, Clash, and KDL proxy services
- **Multi-format output** — Generates per-category sheets and a merged Excel workbook

---

## Project Structure

```
nordstrom_collector_release/     # Main collector (recommended entry point)
│   main.py                      # CLI entry point
│   requirements.txt
│   modules/
│       config.py                # Categories, API keys, field definitions
│       api_client.py            # Recommendation API client
│       cdp_rpc_client.py        # CDP browser client (anti-detection)
│       pdp_extractor.py         # Product detail page scraper
│       image_downloader.py      # Bulk image downloader
│       excel_generator.py       # Excel report generator
│       proxy_config.py          # Proxy configuration
│       ...

nordstromrack_rpc_package/       # RPC server (Playwright-based alternative)
│   rpc_client.py                # RPC client
│   export_data.py               # Data export utilities
│   requirements.txt
│   nordstromrack/
│       server/
│           rpc_server.py        # FastAPI RPC server
│       models/                  # Data models
│       rpc/                     # RPC handlers
│   scripts/
│       run_full_workflow.py     # End-to-end workflow script
│       scrape_all_categories.py
```

---

## Categories Covered

| # | Category |
|---|----------|
| 1 | Blazers |
| 2 | Coats & Jackets |
| 3 | Dresses |
| 4 | Jumpsuits & Rompers |
| 5 | Pants & Leggings |
| 6 | Shorts |
| 7 | Skirts |
| 8 | Suits & Separates |
| 9 | Sweaters |
| 10 | Tops |
| 11 | Plus-Size Clothing |

---

## Requirements

- Python 3.9+
- Google Chrome (latest stable)
- ChromeDriver (matching your Chrome version)

---

## Installation

```bash
# Clone the repo
git clone https://github.com/YOUR_USERNAME/nordstrom-rack-crawler.git
cd nordstrom-rack-crawler/nordstrom_collector_release

# Create a virtual environment (recommended)
python -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt
```

For the RPC server variant:

```bash
cd nordstromrack_rpc_package
pip install -r requirements.txt
```

---

## Usage

### Main Collector (`nordstrom_collector_release`)

```bash
# Full collection — all categories, all products, with proxy
python main.py --proxy --output "results/products.xlsx"

# Limit to 50 products per category
python main.py --proxy --output "results/products.xlsx" --max-products 50

# Skip image download (faster)
python main.py --proxy --output "results/products.xlsx" --no-images

# Quick test — 10 products per category, no images
python main.py --max-products 10 --no-images --output "results/test.xlsx"
```

**All CLI arguments:**

| Argument | Default | Description |
|----------|---------|-------------|
| `--max-products N` | unlimited | Max products collected per category |
| `--no-images` | false | Skip image download |
| `--headless` | false | Run browser in headless mode (not recommended, easier to detect) |
| `--output PATH` | `results/products.xlsx` | Output Excel file path |
| `--proxy` | false | Enable proxy rotation on IP ban |

### RPC Server (`nordstromrack_rpc_package`)

```bash
# Start the RPC server
python -m nordstromrack.server.rpc_server

# Available endpoints:
# POST /rpc/scrape_category  — scrape a product category
# POST /rpc/scrape_product   — scrape a single product
# GET  /health               — health check
```

---

## Output

Results are written to an `.xlsx` file with the following fields:

| Field | Description |
|-------|-------------|
| Product ID | Nordstrom Rack style ID |
| Image | Embedded product image |
| Image URL | Direct image URL |
| Title | Product name |
| Brand | Brand name |
| Original Price | Pre-markdown price |
| Markdown Price | Sale price |
| Percent Off | Discount percentage |
| Average Rating | Star rating (0–5) |
| Total Reviews | Number of reviews |
| Viewing Count | Real-time view count |
| Badges | Promotional labels (e.g. "Best Seller") |
| Category | Product category |
| Description | Full product description |
| Features | Product features list |
| Available Sizes | In-stock size options |
| Product URL | Direct link to PDP |
| Timestamp | Collection timestamp |

Each category gets its own sheet, plus a merged "All" sheet.

![Excel Output](assets/Output_Data.png)

---

## Proxy Configuration

Edit `modules/proxy_config.py` to configure your proxy provider:

```python
USE_PROXY = False       # Bright Data residential proxy
USE_CLASH = False       # Clash local proxy
USE_KDL = False         # KDL (快代理)
```

---

## How It Works

```
[Category Pages]
       │
       ▼ CDP Browser (anti-detection)
[Product List]  ──── style_id + color_code
       │
       ▼ Recommendation API (/recommendations/v2)
[Popular Products]  ──── ranked by popularity score
       │
       ▼ CDP Browser (batch PDP scraping)
[Product Details]  ──── description, features, sizes
       │
       ▼ Image Downloader
[Product Images]
       │
       ▼ Excel Generator
[products.xlsx]  ──── per-category sheets + merged sheet
```

---

## Disclaimer

This project is intended **for educational and research purposes only**.

- This tool interacts with Nordstrom Rack's website in ways that may violate their [Terms of Service](https://www.nordstromrack.com/content/terms-of-use)
- The author does not endorse using this tool for commercial data collection or any activity that harms the target website
- Use responsibly and at your own risk — the author assumes no liability for any consequences arising from the use of this software
- Be mindful of request rate limits and avoid causing undue load on the target server

"""Nordstrom Rack RPC 服务器 v2 - 集成指纹随机化、KDL v2 和 Bright Data 代理

新功能:
1. 浏览器指纹随机化（避免检测）
2. KDL v2 Token 认证
3. Bright Data 代理支持
4. 完整的环境重置
5. 自动故障转移
6. PDP右侧推荐区域 Popular Tag 商品采集

使用方法:
    python -m nordstromrack.server.rpc_server_v2
"""
from fastapi import FastAPI, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import Optional, List, Dict, Any
from datetime import datetime
import uvicorn
import re
import sys
import os
import asyncio
from dotenv import load_dotenv
from playwright.async_api import async_playwright

load_dotenv()

from nordstromrack.rpc.crypto_bridge import CryptoBridge
from nordstromrack.rpc.browser_pool_v2 import BrowserPoolV2

# ============================================
# 日志：所有 print / stderr 同时写入文件
# ============================================
class TeeWriter:
    """同时输出到终端和日志文件"""
    def __init__(self, original, log_file):
        self.original = original
        self.log_file = log_file

    def write(self, text):
        self.original.write(text)
        self.log_file.write(text)
        self.log_file.flush()

    def flush(self):
        self.original.flush()
        self.log_file.flush()

    def isatty(self):
        return False

os.makedirs("./output", exist_ok=True)
_log_path = f"./output/server_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"
_log_file = open(_log_path, "a", encoding="utf-8")
sys.stdout = TeeWriter(sys.__stdout__, _log_file)
sys.stderr = TeeWriter(sys.__stderr__, _log_file)
print(f"[LOG] 日志文件: {_log_path}")

# 本次运行的 Excel 文件名（带时间戳，整次运行共用一个）
_excel_filename = f"popular_recommendations_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
print(f"[LOG] Excel 文件: ./output/{_excel_filename}")

app = FastAPI(title="Nordstrom Rack RPC Server v2")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# 12个 Clothing 子分类配置
CLOTHING_CATEGORIES = {
    "blazers": {"url": "/shop/women/clothing/coats-jackets/blazers", "name": "Blazers", "parent": "Women"},
    "coats-jackets": {"url": "/shop/women/clothing/coats-jackets", "name": "Coats & Jackets", "parent": "Women"},
    "dresses": {"url": "/shop/women/clothing/dresses", "name": "Dresses", "parent": "Women"},
    "jumpsuits-rompers": {"url": "/shop/women/clothing/jumpsuits-rompers", "name": "Jumpsuits & Rompers", "parent": "Women"},
    "pants-leggings": {"url": "/shop/women/clothing/pants", "name": "Pants", "parent": "Women"},
    "shorts": {"url": "/shop/women/clothing/shorts", "name": "Shorts", "parent": "Women"},
    "skirts": {"url": "/shop/women/clothing/skirts", "name": "Skirts", "parent": "Women"},
    "sweaters": {"url": "/shop/women/clothing/sweaters", "name": "Sweaters", "parent": "Women"},
    "suits-separates": {"url": "/shop/women/clothing/suit-separates", "name": "Suits & Separates", "parent": "Women"},
    "tops": {"url": "/shop/women/clothing/tops", "name": "Tops", "parent": "Women"},
    "plus-size": {"url": "/shop/women/clothing/plus-size", "name": "Plus-Size Clothing", "parent": "Women"},
    "matching-sets": {"url": "/shop/women/trend-spotlight/matching-sets", "name": "Matching Sets", "parent": "Women"},
}

# ============================================
# 核心配置开关
# ============================================

# 代理配置（三选一，推荐使用 Bright Data）
USE_BRIGHTDATA = False    # Bright Data 代理（已关闭）
USE_KDL_V2 = False        # KDL v2 代理
USE_CLASH = False         # Clash 代理
USE_PROXY = False         # 旧版 Bright Data 代理（不推荐）

# Bright Data 配置
BRIGHTDATA_CUSTOMER_ID = os.environ.get("BRIGHTDATA_CUSTOMER_ID", "")
BRIGHTDATA_ZONE_NAME = os.environ.get("BRIGHTDATA_ZONE_NAME", "")
BRIGHTDATA_ZONE_PASSWORD = os.environ.get("BRIGHTDATA_ZONE_PASSWORD", "")
BRIGHTDATA_HOST = "brd.superproxy.io"
BRIGHTDATA_PORT = 33335

# KDL v2 配置（备用）
KDL_SECRET_ID = os.environ.get("KDL_SECRET_ID", "")
KDL_SECRET_KEY = os.environ.get("KDL_SECRET_KEY", "")
KDL_NUM = 3
KDL_AUTO_REFRESH = True
KDL_REFRESH_INTERVAL = 300  # 5分钟

# 指纹随机化配置（推荐开启！）
USE_FINGERPRINT = True     # 启用浏览器指纹随机化
FINGERPRINT_POOL_SIZE = 20 # 指纹池大小

# IP 检测开关
ENABLE_IP_CHECK = False    # IP 检测可能超时，建议关闭

# Clash 配置
CLASH_API_URL = "http://127.0.0.1:9090"
CLASH_PROXY_GROUP = "PROXY"
CLASH_SOCKS_PORT = 7897

# 去重配置
ENABLE_DEDUPLICATION = True
EXCEL_FILE = "./output/popular_products.xlsx"

# ============================================
# Popular Tag 过滤配置
# ============================================
FILTER_BY_POPULAR = True
POPULAR_KEYWORDS = ["popular", "trending", "hot", "best seller", "bestseller", "selling fast", "limited time"]

# 全局变量
browser_pool: Optional[BrowserPoolV2] = None
playwright = None
browser = None
context = None
page = None
existing_product_ids = set()


class NavigateRequest(BaseModel):
    product_id: str


class ScrapeProductRequest(BaseModel):
    url: str


class CategoryScrapeRequest(BaseModel):
    category: str
    pages: int = 1
    delay: float = 1.0
    max_pdp_per_page: int = 5  # 每页最多进入多少个PDP
    start_page: int = 1          # 从第几页开始（断点续爬用）


class BatchScrapeRequest(BaseModel):
    categories: List[str]
    pages_per_category: int = 1
    delay: float = 1.0


def load_existing_product_ids() -> set:
    """从 Excel 文件加载已爬取的产品ID"""
    global existing_product_ids

    if not ENABLE_DEDUPLICATION:
        print("[去重] 去重功能已禁用")
        return existing_product_ids

    from pathlib import Path
    excel_path = Path(EXCEL_FILE)

    if not excel_path.exists():
        print(f"[去重] Excel 文件不存在: {EXCEL_FILE}")
        return existing_product_ids

    try:
        from openpyxl import load_workbook

        wb = load_workbook(excel_path, read_only=True)
        ws = wb.active

        for row in ws.iter_rows(min_row=2, max_col=1, values_only=True):
            if row and row[0]:
                product_id = str(row[0]).strip()
                if product_id and product_id != "N/A":
                    existing_product_ids.add(product_id)

        wb.close()

        print(f"[去重] 已加载 {len(existing_product_ids)} 个已爬取的产品ID")
        return existing_product_ids

    except Exception as e:
        print(f"[去重] 加载 Excel 失败: {e}")
        return existing_product_ids


def reload_existing_product_ids() -> dict:
    """重新加载已爬取的产品ID"""
    global existing_product_ids
    old_count = len(existing_product_ids)
    existing_product_ids = set()
    load_existing_product_ids()
    new_count = len(existing_product_ids)
    return {
        "success": True,
        "old_count": old_count,
        "new_count": new_count,
        "added": new_count - old_count
    }


async def extract_pdp_recommendations(pdp_url: str, check_page: Any) -> List[Dict[str, Any]]:
    """
    从PDP页面提取右侧推荐区域的商品（You Might Also Like）
    通过拦截 /recommendations/v2 API 响应获取数据

    Args:
        pdp_url: 商品详情页URL
        check_page: Playwright page 对象

    Returns:
        List[Dict]: 推荐商品列表，每个商品包含：
            - product_id: 商品ID
            - url: 商品链接
            - image_url: 图片链接
            - title: 商品标题
            - price: 价格
            - viewing_count: 浏览次数
            - badges: 标签列表
            - has_popular_tag: 是否有popular标签
            - popular_tags: 检测到的popular标签
    """
    import time
    import json
    start_time = time.time()

    recommendations = []
    api_response_data = None

    # 设置响应拦截器来捕获推荐API
    async def handle_response(response):
        nonlocal api_response_data
        url = response.url
        if '/recommendations/v2' in url:
            print(f"        [API拦截] 捕获推荐API: {url[:80]}...")
            try:
                body = await response.text()
                api_response_data = json.loads(body)
                print(f"        [API拦截] 成功解析API响应")
            except Exception as e:
                print(f"        [API拦截] 解析失败: {str(e)[:100]}")

    # 注册响应拦截器
    check_page.on('response', handle_response)

    try:
        # 导航到PDP页面
        print(f"        [PDP导航] 正在访问PDP页面...")
        try:
            response = await check_page.goto(pdp_url, wait_until='domcontentloaded', timeout=20000)
            if response:
                print(f"        [PDP导航] 页面加载完成，状态码: {response.status}")
            else:
                print(f"        [PDP导航] 页面加载完成，无响应对象")
        except Exception as nav_err:
            print(f"        [PDP导航错误] 页面加载失败: {str(nav_err)}")
            return []

        # 等待推荐API调用完成（多次检查）
        print(f"        [等待] 等待推荐API加载...")
        max_wait = 10  # 最多等待10秒
        waited = 0
        while waited < max_wait and api_response_data is None:
            await check_page.wait_for_timeout(500)
            waited += 0.5

        if api_response_data:
            print(f"        [API] 成功获取推荐数据，等待时间: {waited}秒")
        else:
            print(f"        [API] 未拦截到API响应，尝试备用方案...")

        # 从API响应提取数据
        if api_response_data:
            try:
                placements = api_response_data.get('Placements', [])
                print(f"        [API解析] 找到 {len(placements)} 个推荐位")

                for placement in placements:
                    products = placement.get('Products', [])
                    placement_name = placement.get('Name', 'Unknown')
                    print(f"        [API解析] 推荐位 '{placement_name}' 有 {len(products)} 个商品")

                    for product in products:
                        # 提取产品信息
                        product_id = product.get('Id', '')
                        title = product.get('Title', '')
                        brand = product.get('BrandName', '')

                        # 提取真实分类
                        type1 = product.get('ProductType1', {})
                        type2 = product.get('ProductType2', {})
                        name1 = type1.get('Name', '') if isinstance(type1, dict) else str(type1)
                        name2 = type2.get('Name', '') if isinstance(type2, dict) else str(type2)
                        if name1 and name2:
                            real_category = f"{name1} > {name2}"
                        else:
                            real_category = name1 or name2 or ''

                        # 构建URL
                        style_number = product.get('StyleNumber', '')
                        url = f"https://www.nordstromrack.com/s/{style_number}/{product_id}" if style_number else ''

                        # 提取图片 - 从Colors中获取
                        colors = product.get('Colors', [])
                        image_url = ''
                        if colors and len(colors) > 0:
                            first_color = colors[0]
                            ordered_shots = first_color.get('OrderedShots', [])
                            if ordered_shots and len(ordered_shots) > 0:
                                image_url = ordered_shots[0].get('Url', '')

                        # 提取价格
                        prices = product.get('Prices', [])
                        price = 0
                        if prices and len(prices) > 0:
                            price = prices[0].get('Amount', 0)

                        # 提取viewing_count
                        viewing_count = product.get('ViewingCount', 0)

                        # 提取Badges并检测Popular标签
                        badges = product.get('Badges', [])
                        popular_tags = []
                        for badge in badges:
                            badge_type = badge.get('Type', '')
                            badge_text = badge.get('Text', '')
                            # Popular标签检测: Type == "socialPriming" && Text == "Popular"
                            if badge_type == 'socialPriming' and badge_text.lower() == 'popular':
                                popular_tags.append(badge_text)

                        has_popular_tag = len(popular_tags) > 0

                        # 获取RecsData中的跟踪URL
                        recs_data = product.get('RecsData', {})
                        tracking_url = recs_data.get('TrackingUrl', url)

                        recommendations.append({
                            'source': 'api',
                            'product_id': product_id,
                            'url': tracking_url or url,
                            'image_url': image_url,
                            'title': title,
                            'brand': brand,
                            'price': price,
                            'viewing_count': viewing_count,
                            'badges': [b.get('Text', '') for b in badges],
                            'has_popular_tag': has_popular_tag,
                            'popular_tags': popular_tags,
                            'placement': placement_name,
                            'real_category': real_category
                        })
            except Exception as parse_err:
                print(f"        [API解析错误] {str(parse_err)[:100]}")

        # 如果API没有数据，尝试从DOM获取
        if len(recommendations) == 0:
            print(f"        [备用] 尝试从DOM获取推荐数据...")
            recs_data = await check_page.evaluate("""
                () => {
                    const results = [];

                    try {
                        // 查找推荐区域的各种可能选择器
                        const recSelectors = [
                            '[data-testid*="recommendation"]',
                            '[data-testid*="you-might-like"]',
                            '[class*="recommendation" i]',
                            '[class*="you-might" i]',
                            '[class*="similar" i]',
                            '.product-recs',
                            '.pdp-recommendations'
                        ];

                        let recContainer = null;
                        for (const selector of recSelectors) {
                            recContainer = document.querySelector(selector);
                            if (recContainer) break;
                        }

                        // 如果找到推荐容器，提取其中的商品卡片
                        if (recContainer) {
                            const cardSelectors = [
                                '[data-testid*="product-card"]',
                                '[class*="product-card" i]',
                                '[class*="product-tile" i]',
                                'a[href*="/s/"]'
                            ];

                            let cards = [];
                            for (const selector of cardSelectors) {
                                cards = recContainer.querySelectorAll(selector);
                                if (cards.length > 0) break;
                            }

                            for (const card of cards) {
                                // 提取链接
                                const link = card.href || card.querySelector('a')?.href || '';
                                const match = link.match(/\\/s\\/[^\\/]+\\/(\\d{7})/);
                                const productId = match ? match[1] : '';

                                if (!productId) continue;

                                // 提取图片
                                const img = card.querySelector('img');
                                const imageUrl = img?.src || img?.dataset?.src || '';

                                // 提取标题
                                const titleEl = card.querySelector('[class*="title" i], [class*="name" i], h3, h4');
                                const title = titleEl?.textContent?.trim() || '';

                                // 提取价格
                                const priceEl = card.querySelector('[class*="price" i]');
                                const priceText = priceEl?.textContent?.trim() || '';
                                const priceMatch = priceText.match(/[\\d,]+\\.?\\d*/);
                                const price = priceMatch ? parseFloat(priceMatch[0].replace(',', '')) : 0;

                                // 提取badges
                                const badgeEls = card.querySelectorAll('[class*="badge" i], [class*="enticement" i], [class*="flag" i]');
                                const badges = [];
                                for (const badge of badgeEls) {
                                    const text = badge.textContent?.trim();
                                    if (text) badges.push(text);
                                }

                                // 检查popular标签 (直接检查是否包含"popular")
                                const popularTags = [];
                                for (const tag of badges) {
                                    const tagText = tag.toLowerCase();
                                    if (tagText.includes('popular')) {
                                        popularTags.push(tag);
                                    }
                                }

                                results.push({
                                    source: 'dom',
                                    product_id: productId,
                                    url: link,
                                    image_url: imageUrl,
                                    title: title,
                                    price: price,
                                    viewing_count: 0,
                                    badges: badges,
                                    has_popular_tag: popularTags.length > 0,
                                    popular_tags: popularTags
                                });
                            }
                        }
                    } catch (e) {
                        console.error('DOM提取失败:', e);
                    }

                    return results;
                }
            """)

            if recs_data and len(recs_data) > 0:
                recommendations = recs_data
                print(f"        [备用] DOM提取成功，找到 {len(recs_data)} 个商品")

        if recommendations and len(recommendations) > 0:
            print(f"        [提取结果] 共找到 {len(recommendations)} 个推荐商品")

            # 显示所有提取的商品
            for i, rec in enumerate(recommendations[:5], 1):  # 只显示前5个
                has_tag = "✓" if rec.get('has_popular_tag') else "✗"
                tags_str = ', '.join(rec.get('popular_tags', [])[:2])
                print(f"          [{i}] ID:{rec.get('product_id', 'N/A')[:8]}... {has_tag} Popular | Tags: [{tags_str}]")

            # 统计popular商品
            popular_count = sum(1 for r in recommendations if r.get('has_popular_tag'))
            print(f"        [统计] Popular商品: {popular_count}/{len(recommendations)}")
        else:
            print(f"        [提取结果] 未找到任何推荐商品")

        return recommendations

    except Exception as e:
        print(f"    [PDP RECS ERROR] 提取推荐失败: {str(e)[:100]}")
        return []


async def check_product_has_popular_tag(product_url: str, check_page: Any) -> Dict[str, Any]:
    """
    检测产品是否带有 popular tag（用于单个产品检查）

    Args:
        product_url: 产品页面URL
        check_page: Playwright page 对象

    Returns:
        Dict: {
            'has_popular_tag': bool,
            'popular_tags': List[str],
            'check_method': str,
            'check_duration_ms': int
        }
    """
    import time
    start_time = time.time()

    result = {
        'has_popular_tag': False,
        'popular_tags': [],
        'check_method': 'none',
        'check_duration_ms': 0
    }

    try:
        # 导航到产品页面（快速模式）
        await check_page.goto(product_url, wait_until='domcontentloaded', timeout=15000)
        await check_page.wait_for_timeout(800)

        # 从 __INITIAL_CONFIG__ 检查 enticements
        popular_info = await check_page.evaluate("""
            () => {
                const result = {
                    has_popular: false,
                    tags: [],
                    method: 'config'
                };

                try {
                    const config = window.__INITIAL_CONFIG__;
                    if (!config || !config.stylesById || !config.stylesById.data) {
                        return result;
                    }

                    const url = window.location.href;
                    const match = url.match(/\\/(\\d{7})/);
                    if (!match) return result;

                    const productId = match[1];
                    const productData = config.stylesById.data[productId];
                    if (!productData) return result;

                    // 检查 badges 中的 Popular 标签 (Type="socialPriming" && Text="Popular")
                    const badges = productData.badges || [];
                    for (const badge of badges) {
                        if (badge.Type === 'socialPriming' && badge.Text === 'Popular') {
                            result.has_popular = true;
                            result.tags.push('Popular');
                            break;
                        }
                    }

                    // 检查 enticements (备用)
                    if (!result.has_popular) {
                        const enticements = productData.enticements || [];
                        for (const ent of enticements) {
                            if (ent.title) {
                                const text = ent.title.replace(/<[^>]+>/g, '').trim().toLowerCase();
                                if (text.includes('popular')) {
                                    result.has_popular = true;
                                    result.tags.push(text);
                                    break;
                                }
                            }
                        }
                    }

                } catch (e) {
                    result.error = String(e);
                }

                return result;
            }
        """)

        if popular_info.get('has_popular'):
            result['has_popular_tag'] = True
            result['popular_tags'] = popular_info.get('tags', [])
            result['check_method'] = 'config_enticements'

        result['check_duration_ms'] = int((time.time() - start_time) * 1000)
        return result

    except Exception as e:
        result['check_method'] = 'error'
        result['error'] = str(e)[:100]
        result['check_duration_ms'] = int((time.time() - start_time) * 1000)
        return result


@app.on_event("startup")
async def startup():
    """启动浏览器池"""
    global browser_pool, playwright, browser, context, page

    print("=" * 60)
    print("Nordstrom Rack RPC 服务器 v2")
    print("=" * 60)
    print(f"指纹随机化: {'启用' if USE_FINGERPRINT else '禁用'}")
    print(f"Bright Data 代理: {'启用' if USE_BRIGHTDATA else '禁用'}")
    print(f"KDL v2 代理: {'启用' if USE_KDL_V2 else '禁用'}")
    print(f"Clash 代理: {'启用' if USE_CLASH else '禁用'}")
    print(f"旧版 Bright Data: {'启用' if USE_PROXY else '禁用'}")
    print(f"PDP推荐采集: 启用")
    print("=" * 60)

    # 启动浏览器池 v2
    browser_pool = BrowserPoolV2(
        max_instances=3,
        save_dir="./captured",
        headless=True,
        use_proxy=USE_PROXY and not (USE_CLASH or USE_KDL_V2 or USE_BRIGHTDATA),
        use_clash=USE_CLASH,
        use_kdl_v2=USE_KDL_V2,
        use_brightdata=USE_BRIGHTDATA,
        kdl_secret_id=KDL_SECRET_ID,
        kdl_secret_key=KDL_SECRET_KEY,
        kdl_num=KDL_NUM,
        kdl_auto_refresh=KDL_AUTO_REFRESH,
        kdl_refresh_interval=KDL_REFRESH_INTERVAL,
        brightdata_customer_id=BRIGHTDATA_CUSTOMER_ID,
        brightdata_zone_name=BRIGHTDATA_ZONE_NAME,
        brightdata_zone_password=BRIGHTDATA_ZONE_PASSWORD,
        brightdata_host=BRIGHTDATA_HOST,
        brightdata_port=BRIGHTDATA_PORT,
        clash_api_url=CLASH_API_URL,
        clash_proxy_group=CLASH_PROXY_GROUP,
        clash_socks_port=CLASH_SOCKS_PORT,
        clash_auto_check_interval=60,
        clash_auto_failover=True,
        enable_ip_check=ENABLE_IP_CHECK,
        use_fingerprint=USE_FINGERPRINT,
        fingerprint_pool_size=FINGERPRINT_POOL_SIZE
    )
    await browser_pool.start()

    # 启动主浏览器实例（用于分类页面导航）
    playwright = await async_playwright().start()

    # 确定主浏览器的代理配置
    proxy_config = None
    proxy_type = "无代理"

    if USE_BRIGHTDATA and browser_pool.brightdata_manager:
        proxy_config = browser_pool.brightdata_manager.get_proxy_config(session="main")
        proxy_type = f"Bright Data ({BRIGHTDATA_ZONE_NAME})"
    elif USE_KDL_V2 and browser_pool.kdl_manager:
        kdl_proxy = await browser_pool.kdl_manager.get_proxy()
        if kdl_proxy:
            proxy_config = {
                "server": f"http://{kdl_proxy.host}:{kdl_proxy.port}",
                "username": kdl_proxy.username,
                "password": kdl_proxy.password
            }
            proxy_type = f"KDL v2 ({kdl_proxy.host})"
    elif USE_CLASH:
        proxy_config = {"server": f"socks5://127.0.0.1:{CLASH_SOCKS_PORT}"}
        proxy_type = "Clash"
    elif USE_PROXY:
        proxy_config = {
            "server": "http://brd.superproxy.io:33335",
            "username": "brd-customer-hl_e22be597-zone-datacenter_proxy1",
            "password": "z20vu48jpa6e"
        }
        proxy_type = "Bright Data (旧版)"

    # 启动主浏览器
    browser = await playwright.chromium.launch(headless=True, proxy=proxy_config)

    # 获取指纹配置
    fingerprint_config = {}
    if USE_FINGERPRINT and browser_pool.fingerprint_pool:
        fingerprint_config = browser_pool.fingerprint_pool.get_next_fingerprint()

    # 创建 context
    context_config = {**fingerprint_config}
    if proxy_config:
        context_config["proxy"] = proxy_config

    context = await browser.new_context(**context_config)
    page = await context.new_page()

    # 加载去重数据
    load_existing_product_ids()

    # 显示启动信息
    print("\n" + "=" * 60)
    print("浏览器池已启动")
    print(f"并发实例数: {browser_pool.max_instances}")
    print(f"代理类型: {proxy_type}")
    print(f"指纹随机化: {'启用 (池大小: ' + str(FINGERPRINT_POOL_SIZE) + ')' if USE_FINGERPRINT else '禁用'}")
    if USE_BRIGHTDATA and browser_pool.brightdata_manager:
        info = browser_pool.brightdata_manager.get_info()
        print(f"Bright Data 客户ID: {info.get('customer_id', 'N/A')}")
        print(f"Bright Data 区域: {info.get('zone', 'N/A')}")
    if USE_KDL_V2 and browser_pool.kdl_manager:
        stats = browser_pool.kdl_manager.get_stats()
        print(f"KDL 代理数: {stats['total_proxies']}")
        print(f"Token 有效期: {stats['token']['token_validity']}s")
    print(f"去重功能: {'启用' if ENABLE_DEDUPLICATION else '禁用'}")
    if ENABLE_DEDUPLICATION:
        print(f"已爬取产品数: {len(existing_product_ids)}")
    print(f"支持 {len(CLOTHING_CATEGORIES)} 个 Clothing 子分类")
    print("=" * 60)


@app.on_event("shutdown")
async def shutdown():
    """关闭浏览器"""
    if browser_pool:
        await browser_pool.close_all()
    if browser:
        await browser.close()
    if playwright:
        await playwright.stop()


async def switch_ip_and_rebuild():
    """检测到反爬时切换IP并重建浏览器上下文"""
    global context, page
    import time

    if not (USE_BRIGHTDATA and browser_pool and browser_pool.brightdata_manager):
        print("  [换IP] 未启用 Bright Data，无法切换IP")
        return False

    print("  [换IP] 检测到反爬页面，正在切换IP...")

    # 关闭旧 context 和 page
    try:
        if page and not page.is_closed():
            await page.close()
        if context:
            await context.close()
    except Exception:
        pass

    # 用新 session 获取新 IP
    new_session_id = f"main_{int(time.time())}"
    proxy_config = browser_pool.brightdata_manager.get_proxy_config(session=new_session_id)

    # 获取新指纹
    fingerprint_config = {}
    if USE_FINGERPRINT and browser_pool.fingerprint_pool:
        fingerprint_config = browser_pool.fingerprint_pool.get_next_fingerprint()

    # 重建 context + page
    context_config = {**fingerprint_config}
    if proxy_config:
        context_config["proxy"] = proxy_config

    context = await browser.new_context(**context_config)
    page = await context.new_page()

    print(f"  [换IP] 新会话已创建: {new_session_id}")
    return True


@app.post("/rpc/scrape_category")
async def scrape_category(req: CategoryScrapeRequest):
    """
    抓取指定Clothing子分类的PDP推荐商品

    流程：
    1. 进入分类页面
    2. 获取商品列表
    3. 进入每个商品的PDP
    4. 提取右侧推荐区域（You Might Also Like）的商品
    5. 筛选带有popular tag的推荐商品
    6. 采集这些推荐商品（3字段：image_url, url, viewing_count）
    """
    if req.category not in CLOTHING_CATEGORIES:
        return {
            "success": False,
            "error": f"未知分类: {req.category}. 可用分类: {list(CLOTHING_CATEGORIES.keys())}"
        }

    cat_info = CLOTHING_CATEGORIES[req.category]
    all_recommendations = []

    # 统计信息
    stats = {
        "total_pdp_visited": 0,      # 访问的PDP数量
        "total_recs_found": 0,       # 发现的推荐商品总数
        "popular_recs_found": 0,     # 带有popular tag的推荐商品数
        "duplicates_skipped": 0,     # 去重跳过的商品数
        "unique_popular_saved": 0    # 最终保存的unique popular商品数
    }

    # 用于去重
    processed_product_ids = set()

    print(f"\n{'='*60}")
    print(f"[START] 抓取分类: {cat_info['name']} ({req.category})")
    print(f"{'='*60}")
    print(f"  配置信息:")
    print(f"    - 页数: {req.pages}")
    print(f"    - 每页PDP数: 全部 (找到多少爬多少)")
    print(f"    - 页间延迟: {req.delay}秒")
    print(f"    - 去重功能: {'启用' if ENABLE_DEDUPLICATION else '禁用'}")
    print(f"    - 代理状态: {'Bright Data' if USE_BRIGHTDATA else '其他'}")
    print(f"{'='*60}")

    try:
        for page_num in range(req.start_page, req.pages + 1):
            print(f"\n--- 第 {page_num}/{req.pages} 页 ---")

            # 构建分类页面 URL
            if page_num == 1:
                cat_url = f"https://www.nordstromrack.com{cat_info['url']}"
            else:
                cat_url = f"https://www.nordstromrack.com{cat_info['url']}?page={page_num}"

            print(f"URL: {cat_url}")

            # 导航到分类页面（最多重试3次，失败则跳过本页继续下一页）
            print(f"  [导航] 正在访问页面...")
            nav_ok = False
            for nav_try in range(3):
                try:
                    response = await page.goto(cat_url, wait_until='domcontentloaded', timeout=45000)
                    if response:
                        print(f"  [导航] 页面加载完成，状态码: {response.status}")
                    else:
                        print(f"  [导航] 页面加载完成，无响应对象")
                    nav_ok = True
                    break
                except Exception as nav_err:
                    print(f"  [导航错误] 第{nav_try+1}/3次失败: {str(nav_err)[:100]}")
                    if nav_try < 2:
                        print(f"  [导航] 等待5秒后重试...")
                        await asyncio.sleep(5)
            if not nav_ok:
                print(f"  [导航] 3次重试均失败，跳过第{page_num}页，继续下一页")
                continue

            print(f"  [等待] 等待页面渲染...")
            await page.wait_for_timeout(3000)  # 增加等待时间到3秒
            print(f"  [渲染] 页面渲染完成")

            # 等待产品列表加载（尝试多种选择器）
            print(f"  [等待] 等待产品列表加载...")
            try:
                # 尝试多种可能的产品列表选择器
                selectors = [
                    'a[href*="/s/"]',
                    '[data-testid*="product"]',
                    '[class*="product-grid"] a',
                    '[class*="product-list"] a',
                    'article a[href*="/s/"]'
                ]
                for selector in selectors:
                    try:
                        await page.wait_for_selector(selector, timeout=5000)
                        print(f"  [渲染] 找到产品列表选择器: {selector}")
                        break
                    except:
                        continue
            except Exception as e:
                print(f"  [警告] 等待产品列表超时: {e}")

            # 额外等待确保产品数据加载
            await page.wait_for_timeout(2000)
            print(f"  [渲染] 产品列表加载完成")

            # 获取产品链接 - 从初始配置中提取
            print(f"  [提取] 正在提取产品链接...")

            # DEBUG: 检查页面数据结构
            debug_info = await page.evaluate("""
                () => {
                    const config = window.__INITIAL_CONFIG__;
                    if (!config) return 'NO __INITIAL_CONFIG__';
                    const keys = Object.keys(config);
                    const hasProductResults = !!config.productResults;
                    const hasProductsById = hasProductResults && !!config.productResults.productsById;
                    const productCount = hasProductsById ? Object.keys(config.productResults.productsById).length : 0;
                    return `keys: [${keys.join(', ')}], hasProductResults: ${hasProductResults}, hasProductsById: ${hasProductsById}, productCount: ${productCount}`;
                }
            """)
            print(f"  [DEBUG] 页面数据: {debug_info}")

            # 检测反爬页面并自动换IP重试
            if debug_info == 'NO __INITIAL_CONFIG__':
                page_debug = await page.evaluate("""
                    () => {
                        return {
                            title: document.title,
                            url: window.location.href,
                            bodyText: document.body?.innerText?.substring(0, 500) || 'NO BODY',
                            linkCount: document.querySelectorAll('a').length,
                            productLinks: document.querySelectorAll('a[href*="/s/"]').length
                        };
                    }
                """)
                body_text = page_debug.get('bodyText', '')

                if 'unusual activity' in body_text.lower():
                    print(f"  [反爬检测] 页面被拦截: unusual activity，等待360秒冷却后重试...")
                    await asyncio.sleep(900)
                    try:
                        await page.goto(cat_url, wait_until='domcontentloaded', timeout=45000)
                        await page.wait_for_timeout(3000)
                        debug_info = await page.evaluate("""
                            () => {
                                const config = window.__INITIAL_CONFIG__;
                                if (!config) return 'NO __INITIAL_CONFIG__';
                                const productCount = config.productResults && config.productResults.productsById
                                    ? Object.keys(config.productResults.productsById).length : 0;
                                return `productCount: ${productCount}`;
                            }
                        """)
                        print(f"  [反爬检测] 冷却后重试结果: {debug_info}")
                        if debug_info == 'NO __INITIAL_CONFIG__':
                            print(f"  [反爬检测] 冷却后仍被拦截，跳过本页")
                            continue
                    except Exception as retry_err:
                        print(f"  [反爬检测] 冷却后重试失败: {str(retry_err)[:100]}，跳过本页")
                        continue
                else:
                    print(f"  [DEBUG-EXTRA] 页面标题: {page_debug.get('title', 'N/A')}")
                    print(f"  [DEBUG-EXTRA] 当前URL: {page_debug.get('url', 'N/A')}")
                    print(f"  [DEBUG-EXTRA] 链接总数: {page_debug.get('linkCount', 0)}, 产品链接: {page_debug.get('productLinks', 0)}")
                    print(f"  [DEBUG-EXTRA] 页面内容前500字: {body_text[:300]}")

            product_links = await page.evaluate("""
                () => {
                    const links = [];

                    // 方法1: 从 window.__INITIAL_CONFIG__ 提取 (SSR数据)
                    try {
                        const config = window.__INITIAL_CONFIG__;
                        if (config && config.productResults && config.productResults.productsById) {
                            const productsById = config.productResults.productsById;
                            const productIds = Object.keys(productsById);
                            console.log(`从初始配置找到 ${productIds.length} 个产品`);

                            for (const productId of productIds) {
                                const product = productsById[productId];
                                if (product && product.productPageUrl) {
                                    links.push({
                                        url: product.productPageUrl,
                                        product_id: String(product.id || productId)
                                    });
                                }
                            }
                        }
                    } catch (e) {
                        console.log('从初始配置提取失败:', e);
                    }

                    // 方法2: 如果方法1没有数据，从DOM提取
                    if (links.length === 0) {
                        console.log('尝试从DOM提取产品链接...');
                        const productAnchors = document.querySelectorAll('a[href*="/s/"]');
                        console.log(`DOM中找到 ${productAnchors.length} 个链接`);

                        productAnchors.forEach(a => {
                            const href = a.getAttribute('href');
                            if (href && href.includes('/s/')) {
                                const match = href.match(/\\/s\\/[^\\/]+\\/(\\d{7})/);
                                if (match) {
                                    links.push({
                                        url: href,
                                        product_id: match[1]
                                    });
                                }
                            }
                        });
                    }

                    // 去重
                    const unique = [];
                    const seen = new Set();
                    links.forEach(l => {
                        if (!seen.has(l.product_id)) {
                            seen.add(l.product_id);
                            unique.push(l);
                        }
                    });

                    console.log(`最终返回 ${unique.length} 个唯一产品`);
                    return unique;
                }
            """)

            print(f"找到 {len(product_links)} 个产品")

            # 验证链接格式
            valid_links = []
            for link in product_links:
                url = link.get('url', '')
                if re.match(r'^/s/[^/]+/\d{7}', url):
                    valid_links.append(link)

            product_links = valid_links  # 抓取全部产品
            print(f"将访问全部 {len(product_links)} 个PDP提取推荐")

            # 为每个PDP提取推荐
            for idx, link in enumerate(product_links, 1):
                product_url = f"https://www.nordstromrack.com{link['url']}"
                print(f"\n  [{idx}/{len(product_links)}] 进入PDP: {link['product_id']}")
                print(f"      URL: {product_url}")

                stats["total_pdp_visited"] += 1

                # 提取该PDP的推荐商品
                print(f"      [提取] 开始提取推荐商品...")
                recs = await extract_pdp_recommendations(product_url, page)
                stats["total_recs_found"] += len(recs)
                print(f"      [提取完成] 该PDP共发现 {len(recs)} 个推荐商品")

                # 筛选带有popular tag的推荐商品
                print(f"      [筛选] 正在筛选Popular标签商品...")
                popular_in_this_pdp = 0
                pdp_new_recs = []
                for rec in recs:
                    if rec.get('has_popular_tag'):
                        popular_in_this_pdp += 1
                        stats["popular_recs_found"] += 1

                        # 去重检查
                        rec_id = rec.get('product_id')
                        if rec_id in processed_product_ids:
                            stats["duplicates_skipped"] += 1
                            continue

                        if ENABLE_DEDUPLICATION and rec_id in existing_product_ids:
                            stats["duplicates_skipped"] += 1
                            continue

                        processed_product_ids.add(rec_id)
                        stats["unique_popular_saved"] += 1

                        simplified_rec = {
                            "product_id": rec_id,
                            "image_url": rec.get('image_url', ''),
                            "url": rec.get('url', ''),
                            "viewing_count": rec.get('viewing_count', 0),
                            "popular_tags": rec.get('popular_tags', []),
                            "source_pdp": link['product_id'],
                            "source_category": req.category,
                            "real_category": rec.get('real_category', '')
                        }

                        all_recommendations.append(simplified_rec)
                        pdp_new_recs.append(simplified_rec)
                        print(f"      [保存] ✓ 新增Popular商品: {rec_id[:8]}...")
                        print(f"             标签: {rec.get('popular_tags', [])}")
                        print(f"             浏览量: {rec.get('viewing_count', 0)}")

                print(f"      [PDP完成] 本PDP找到 {popular_in_this_pdp} 个Popular商品 | 总计保存: {len(all_recommendations)}")

                # 立即写入本 PDP 发现的 popular 商品
                if pdp_new_recs:
                    await save_recommendations_to_excel(pdp_new_recs)
                    for rec in pdp_new_recs:
                        existing_product_ids.add(rec["product_id"])

            # 页间延迟
            if page_num < req.pages:
                print(f"\n等待 {req.delay} 秒...")
                await page.wait_for_timeout(int(req.delay * 1000))

        # 分类抓取完成汇总
        print(f"\n{'='*60}")
        print(f"[分类完成] {cat_info['name']} 抓取完成!")
        print(f"{'='*60}")
        print(f"  访问PDP数: {stats['total_pdp_visited']}")
        print(f"  发现推荐: {stats['total_recs_found']}")
        print(f"  Popular商品: {stats['popular_recs_found']}")
        print(f"  去重跳过: {stats['duplicates_skipped']}")
        print(f"  最终保存: {stats['unique_popular_saved']}")
        print(f"{'='*60}")

        if not all_recommendations:
            print(f"  [注意] 本分类未找到任何Popular商品")

        return {
            "success": True,
            "category": req.category,
            "category_name": cat_info['name'],
            "pages_scraped": req.pages,
            "statistics": {
                "total_pdp_visited": stats["total_pdp_visited"],
                "total_recs_found": stats["total_recs_found"],
                "popular_recs_found": stats["popular_recs_found"],
                "duplicates_skipped": stats["duplicates_skipped"],
                "unique_popular_saved": stats["unique_popular_saved"]
            },
            "popular_recommendations": all_recommendations
        }

    except Exception as e:
        print(f"错误: {e}")
        import traceback
        traceback.print_exc()
        return {"success": False, "error": str(e)}


async def save_recommendations_to_excel(recommendations: List[Dict]):
    """保存推荐商品到Excel"""
    try:
        from pathlib import Path
        import pandas as pd

        output_dir = Path("./output")
        output_dir.mkdir(exist_ok=True)

        excel_path = output_dir / _excel_filename

        # 准备数据
        data = []
        for rec in recommendations:
            data.append({
                "product_id": rec.get("product_id", ""),
                "image_url": rec.get("image_url", ""),
                "url": rec.get("url", ""),
                "viewing_count": rec.get("viewing_count", 0),
                "popular_tags": ", ".join(rec.get("popular_tags", [])),
                "source_pdp": rec.get("source_pdp", ""),
                "source_category": rec.get("source_category", ""),
                "real_category": rec.get("real_category", ""),
                "timestamp": datetime.now().isoformat()
            })

        df = pd.DataFrame(data)

        # 如果文件存在，追加数据
        if excel_path.exists():
            existing_df = pd.read_excel(excel_path)
            df = pd.concat([existing_df, df], ignore_index=True)
            # 去重
            df = df.drop_duplicates(subset=["product_id"], keep="last")

        df.to_excel(excel_path, index=False)
        print(f"\n[SAVE] 已保存 {len(data)} 个popular推荐商品到 {excel_path}")

    except Exception as e:
        print(f"[SAVE ERROR] 保存Excel失败: {e}")


@app.get("/rpc/categories")
async def get_categories():
    """获取所有可用Clothing子分类"""
    return {
        "success": True,
        "categories": CLOTHING_CATEGORIES,
        "count": len(CLOTHING_CATEGORIES)
    }


@app.get("/rpc/stats")
async def get_stats():
    """获取统计信息"""
    pool_stats = browser_pool.get_stats()
    return {
        "success": True,
        "pool_stats": pool_stats,
        "deduplication": {
            "enabled": ENABLE_DEDUPLICATION,
            "existing_count": len(existing_product_ids)
        }
    }


@app.get("/health")
async def health():
    """健康检查"""
    return {
        "status": "ok",
        "timestamp": datetime.now().isoformat(),
        "mode": "pdp_recommendations"
    }


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=1578)

"""Nordstrom Rack RPC 服务器 - 支持多分类、多页抓取"""
from fastapi import FastAPI, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import Optional, List
from datetime import datetime
import uvicorn
import re
import asyncio
import os
from dotenv import load_dotenv
from playwright.async_api import async_playwright

load_dotenv()

from nordstromrack.rpc.crypto_bridge import CryptoBridge
from nordstromrack.rpc.browser_pool import BrowserPool

app = FastAPI(title="Nordstrom Rack RPC Server")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# 11个分类配置（brands已移除，因为它是品牌索引页不是产品页）
CATEGORIES = {
    "clearance": {"url": "/clearance", "name": "Clearance"},
    "new": {"url": "/new", "name": "New Arrivals"},
    "women": {"url": "/shop/women", "name": "Women"},
    "men": {"url": "/shop/men", "name": "Men"},
    "kids": {"url": "/shop/kids", "name": "Kids"},
    "shoes": {"url": "/shop/shoes", "name": "Shoes"},
    "accessories": {"url": "/shop/accessories", "name": "Bags & Accessories"},
    "beauty": {"url": "/shop/beauty", "name": "Beauty"},
    "home": {"url": "/shop/home", "name": "Home"},
    "gifts": {"url": "/shop/gifts", "name": "Gifts"},
    "flash": {"url": "/shop/flash", "name": "Flash Events"}
}

# 全局变量
browser_pool: Optional[BrowserPool] = None
# 主浏览器实例（用于分类页面导航）
playwright = None
browser = None
context = None
page = None


class NavigateRequest(BaseModel):
    product_id: str


class ScrapeProductRequest(BaseModel):
    url: str  # 完整的产品页面 URL


class CategoryScrapeRequest(BaseModel):
    category: str  # 分类键名
    pages: int = 1  # 页数
    delay: float = 1.0  # 每页延迟（秒）- 提速后默认1秒


class BatchScrapeRequest(BaseModel):
    categories: List[str]  # 分类列表
    pages_per_category: int = 1  # 每个分类的页数
    delay: float = 1.0  # 每页延迟（秒）- 提速后默认1秒


# 代理配置开关
USE_PROXY = False  # Bright Data 代理开关
USE_CLASH = False  # Clash 代理开关
USE_KDL = False   # KDL 快代理开关（已禁用）

# KDL 配置
KDL_SECRET_ID = os.environ.get("KDL_SECRET_ID", "")
KDL_SIGNATURE = os.environ.get("KDL_SIGNATURE", "")
KDL_USERNAME = os.environ.get("KDL_USERNAME", "")
KDL_PASSWORD = os.environ.get("KDL_PASSWORD", "")

# IP 检测开关（检测超时可禁用）
ENABLE_IP_CHECK = False  # 禁用 IP 检测

# Clash 配置（已禁用）
CLASH_API_URL = "http://127.0.0.1:9090"
CLASH_PROXY_GROUP = "PROXY"
CLASH_SOCKS_PORT = 7897

# 去重配置
ENABLE_DEDUPLICATION = True  # 启用去重功能
EXCEL_FILE = "./output/products.xlsx"  # Excel 文件路径

# 全局变量
existing_product_ids = set()  # 已爬取的产品ID集合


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

        # 读取第一列（产品ID），跳过表头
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
    """重新加载已爬取的产品ID（运行时调用）"""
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

@app.on_event("startup")
async def startup():
    """启动浏览器池"""
    global browser_pool, playwright, browser, context, page

    # 启动浏览器池
    browser_pool = BrowserPool(
        max_instances=3,
        save_dir="./captured",
        headless=True,
        use_proxy=USE_PROXY and not (USE_CLASH or USE_KDL),
        use_clash=USE_CLASH,
        use_kdl=USE_KDL,
        clash_api_url=CLASH_API_URL,
        clash_proxy_group=CLASH_PROXY_GROUP,
        clash_socks_port=CLASH_SOCKS_PORT,
        clash_auto_check_interval=60,
        clash_auto_failover=True,
        kdl_secret_id=KDL_SECRET_ID,
        kdl_signature=KDL_SIGNATURE,
        kdl_username=KDL_USERNAME,
        kdl_password=KDL_PASSWORD,
        kdl_num=1,
        kdl_auto_refresh=True,
        kdl_refresh_interval=300,
        enable_ip_check=ENABLE_IP_CHECK
    )
    await browser_pool.start()

    # 启动主浏览器实例（用于分类页面导航）
    playwright = await async_playwright().start()

    # 根据配置决定使用哪种代理
    # 注意：代理必须在 launch 和 context 两个层面都配置，避免认证弹窗
    launch_proxy_config = None

    if USE_KDL:
        # 使用 KDL 代理
        # 获取第一个代理用于主浏览器
        kdl_proxy = browser_pool.kdl_manager._current_proxies[0] if browser_pool.kdl_manager._current_proxies else None
        if kdl_proxy:
            launch_proxy_config = {
                "server": kdl_proxy.server,
                "username": kdl_proxy.username,
                "password": kdl_proxy.password
            }
            proxy_type = f"KDL ({kdl_proxy.host})"
        else:
            proxy_type = "无代理 (KDL获取失败)"
    elif USE_CLASH:
        # 使用 Clash 代理 - SOCKS5 不需要认证
        launch_proxy_config = {"server": f"socks5://127.0.0.1:{CLASH_SOCKS_PORT}"}
        proxy_type = "Clash"
    elif USE_PROXY:
        # 使用 Bright Data 代理
        launch_proxy_config = {
            "server": "http://brd.superproxy.io:33335",
            "username": f"brd-customer-{os.environ.get('BRIGHTDATA_CUSTOMER_ID', '')}-zone-{os.environ.get('BRIGHTDATA_ZONE_NAME', '')}",
            "password": os.environ.get("BRIGHTDATA_ZONE_PASSWORD", "")
        }
        proxy_type = "Bright Data"
    else:
        proxy_type = "无代理"

    # 启动浏览器（带代理配置，避免认证弹窗）
    browser = await playwright.chromium.launch(
        headless=True,
        proxy=launch_proxy_config
    )

    # 创建 context 时也传入代理配置（双重保险，确保不会弹出认证窗口）
    context = await browser.new_context(
        viewport={"width": 1920, "height": 1080},
        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        proxy=launch_proxy_config
    )
    page = await context.new_page()

    # 检测IP（如果使用代理且启用了检测）
    if ENABLE_IP_CHECK and (USE_KDL or USE_CLASH or USE_PROXY):
        try:
            response = await page.goto("https://geo.brdtest.com/welcome.txt?product=dc&method=native", timeout=60000)
            ip_text = await response.text()
            current_ip = ip_text.split('|')[0] if ip_text else "Unknown"
            print(f"[主浏览器] 当前代理IP: {current_ip}")
        except Exception as e:
            print(f"[主浏览器] IP检测失败: {e}")
    elif USE_PROXY or USE_CLASH:
        print("[主浏览器] IP检测已禁用（代理已配置）")

    # 显示代理信息
    proxy_info = ""
    if USE_KDL and browser_pool.kdl_manager:
        stats = browser_pool.kdl_manager.get_stats()
        proxy_info = f"\nKDL 代理数: {stats['total_proxies']}\n自动刷新: {'是' if stats['auto_refresh'] else '否'}"
    elif USE_CLASH and browser_pool.clash_manager:
        stats = browser_pool.clash_manager.get_stats()
        current_node = stats.get('current_proxy', 'Unknown')
        proxy_info = f"\nClash API: {CLASH_API_URL}\nClash 组: {CLASH_PROXY_GROUP}\n当前节点: {current_node}\n可用节点: {stats['healthy_proxies']}/{stats['total_proxies']}"

    # 加载已爬取的产品ID（去重）
    load_existing_product_ids()
    dedup_info = f"\n去重功能: {'启用' if ENABLE_DEDUPLICATION else '禁用'}"
    if ENABLE_DEDUPLICATION:
        dedup_info += f"\n已爬取产品数: {len(existing_product_ids)}"

    print("=" * 60)
    print("浏览器池已启动")
    print(f"并发实例数: {browser_pool.max_instances}")
    print(f"代理类型: {proxy_type}")
    print(f"数据保存目录: ./captured/")
    print(f"支持 {len(CATEGORIES)} 个分类")
    if proxy_info:
        print(proxy_info)
    if dedup_info:
        print(dedup_info)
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


@app.post("/rpc/navigate")
async def navigate_and_capture(req: NavigateRequest):
    """导航到指定产品页面并提取产品数据（保存为 product_*.json）"""
    instance = None
    try:
        print(f"\n[START] 提取产品: {req.product_id}")
        url = f"https://www.nordstromrack.com/s/product/{req.product_id}"

        # 从浏览器池获取实例
        instance = await browser_pool.acquire()
        # 获取全新的 page
        bridge = await instance.get_fresh_page()
        product_data = await bridge.extract_and_save_product_data(url)

        if product_data:
            return {
                "success": True,
                "product_id": req.product_id,
                "title": product_data.get('标题', ''),
                "price": product_data.get('现价', 0)
            }
        else:
            return {
                "success": False,
                "product_id": req.product_id,
                "error": "提取产品数据失败"
            }
    except Exception as e:
        return {"success": False, "error": str(e)}
    finally:
        if instance:
            await browser_pool.release(instance)


@app.post("/rpc/scrape_product")
async def scrape_product(req: ScrapeProductRequest):
    """通过完整 URL 提取产品数据（保存为 product_*.json）"""
    instance = None
    try:
        print(f"\n[START] 提取产品: {req.url}")

        # 从浏览器池获取实例
        instance = await browser_pool.acquire()
        # 获取全新的 page
        bridge = await instance.get_fresh_page()
        product_data = await bridge.extract_and_save_product_data(req.url)

        if product_data:
            return {
                "success": True,
                "product_id": product_data.get('产品ID', ''),
                "title": product_data.get('标题', ''),
                "price": product_data.get('现价', 0),
                "brand": product_data.get('品牌', '')
            }
        else:
            return {
                "success": False,
                "url": req.url,
                "error": "提取产品数据失败"
            }
    except Exception as e:
        return {"success": False, "error": str(e)}
    finally:
        if instance:
            await browser_pool.release(instance)


@app.post("/rpc/scrape_product_quick")
async def scrape_product_quick(req: ScrapeProductRequest):
    """快速提取产品数据 - 用if判断检测，不超时等待

    特点：
    - 等待2秒后检查数据是否存在
    - 如果存在 → 立刻提取返回
    - 如果不存在 → 返回空（不等超时）
    """
    instance = None
    try:
        print(f"\n[QUICK] 快速提取: {req.url}")

        # 从浏览器池获取实例
        instance = await browser_pool.acquire()
        # 获取全新的 page
        bridge = await instance.get_fresh_page()
        product_data = await bridge.extract_product_quick(req.url)

        if product_data:
            return {
                "success": True,
                "product_id": product_data.get('产品ID', ''),
                "title": product_data.get('标题', ''),
                "brand": product_data.get('品牌', ''),
                "price": product_data.get('现价', 0),
                "original_price": product_data.get('原价', 0),
                "discount": product_data.get('折扣', ''),
                "rating": product_data.get('平均评分', 0),
                "reviews": product_data.get('评论数', 0),
                "views": product_data.get('浏览次数', 0),
                "badges": product_data.get('徽章', ''),
                "placement": product_data.get('位置', ''),
                "source_pdp_id": product_data.get('来源PDP_ID', ''),
                "category": product_data.get('分类', ''),
                "source_category": product_data.get('来源分类', ''),
                "description": product_data.get('描述', ''),
                "features": product_data.get('特性', ''),
                "size_detail": product_data.get('尺码详情', ''),
                "available_sizes": product_data.get('可用尺码', ''),
                "image_url": product_data.get('图片链接', ''),
                "product_url": product_data.get('产品链接', ''),
                "timestamp": product_data.get('时间戳', '')
            }
        else:
            return {
                "success": False,
                "url": req.url,
                "error": "数据不存在或页面加载失败",
                "data_empty": True
            }
    except Exception as e:
        return {
            "success": False,
            "url": req.url,
            "error": str(e)
        }
    finally:
        if instance:
            await browser_pool.release(instance)


@app.post("/rpc/scrape_category")
async def scrape_category(req: CategoryScrapeRequest):
    """抓取指定分类的多页产品"""
    if req.category not in CATEGORIES:
        return {
            "success": False,
            "error": f"未知分类: {req.category}. 可用分类: {list(CATEGORIES.keys())}"
        }

    cat_info = CATEGORIES[req.category]
    results = []

    print(f"\n[START] 抓取分类: {cat_info['name']} ({req.category})")
    print(f"页数: {req.pages}")
    print(f"并发实例数: {browser_pool.max_instances}")

    try:
        for page_num in range(1, req.pages + 1):
            print(f"\n--- 第 {page_num}/{req.pages} 页 ---")

            # 构建分类页面 URL
            if page_num == 1:
                cat_url = f"https://www.nordstromrack.com{cat_info['url']}"
            else:
                cat_url = f"https://www.nordstromrack.com{cat_info['url']}?page={page_num}"

            print(f"URL: {cat_url}")

            # 导航到分类页面
            await page.goto(cat_url, wait_until='domcontentloaded', timeout=45000)
            await page.wait_for_timeout(2000)

            # 获取产品链接
            product_links = await page.evaluate("""
                () => {
                    const links = [];
                    const productAnchors = document.querySelectorAll('a[href*="/s/"]');
                    productAnchors.forEach(a => {
                        const href = a.getAttribute('href');
                        if (href && href.includes('/s/')) {
                            // 提取产品 ID
                            const match = href.match(/\\/s\\/[^\\/]+\\/(\\d{7})/);
                            if (match) {
                                links.push({
                                    url: href,
                                    product_id: match[1]
                                });
                            }
                        }
                    });
                    // 去重
                    const unique = [];
                    const seen = new Set();
                    links.forEach(l => {
                        if (!seen.has(l.product_id)) {
                            seen.add(l.product_id);
                            unique.push(l);
                        }
                    });
                    return unique.slice(0, 24);  // 最多 24 个产品
                }
            """)

            print(f"找到 {len(product_links)} 个产品")

            # 验证链接格式，过滤掉不完整的链接
            valid_links = []
            for link in product_links:
                url = link.get('url', '')
                # 确保URL格式为 /s/xxx/1234567
                if re.match(r'^/s/[^/]+/\d{7}', url):
                    valid_links.append(link)
                else:
                    print(f"    [过滤] 跳过无效链接: {url}")

            product_links = valid_links
            print(f"有效产品: {len(product_links)} 个")

            # 定义单个产品提取函数（带自动重试和IP切换）
            async def extract_single_product(link, idx, total):
                """提取单个产品数据（失败自动重试+切换IP）"""
                product_id = link['product_id']
                product_url = f"https://www.nordstromrack.com{link['url']}"

                # 去重检查：如果产品已存在，跳过
                if ENABLE_DEDUPLICATION and product_id in existing_product_ids:
                    print(f"  [{idx}/{total}] [跳过] 产品 {product_id} 已存在")
                    return {
                        "product_id": product_id,
                        "url": product_url,
                        "category": req.category,
                        "page": page_num,
                        "title": "",
                        "price": 0,
                        "success": True,
                        "skipped": True,
                        "reason": "已存在"
                    }

                print(f"  [{idx}/{total}] 提取产品: {product_id}")

                instance = None
                max_retries = 3  # 最多重试 3 次（允许2次IP切换）

                for attempt in range(max_retries + 1):
                    try:
                        instance = await browser_pool.acquire()

                        # 如果是第2或第3次尝试，切换IP
                        if attempt >= 2 and (browser_pool.use_proxy or browser_pool.use_clash):
                            if browser_pool.use_clash:
                                print(f"    [SWITCH-NODE] 第 {attempt} 次重试，切换 Clash 节点...")
                                new_node = await instance.switch_ip(browser_pool.browser)
                                print(f"    [SWITCH-NODE] 新节点: {new_node}")
                            else:
                                print(f"    [SWITCH-IP] 第 {attempt} 次重试，切换代理IP...")
                                new_ip = await instance.switch_ip(browser_pool.browser)
                                print(f"    [SWITCH-IP] 新IP: {new_ip}")
                        elif attempt > 0:
                            print(f"    [RETRY] 第 {attempt} 次重试，重置浏览器环境...")
                            await instance.reset_environment()

                        # 获取全新的 page
                        bridge = await instance.get_fresh_page()

                        # 尝试提取数据
                        product_data = await bridge.extract_and_save_product_data(product_url)

                        # 成功！记录成功并添加到缓冲区
                        instance.record_success()
                        if product_data:
                            await instance.add_to_buffer(product_data)

                        return {
                            "product_id": link['product_id'],
                            "url": product_url,
                            "category": req.category,
                            "page": page_num,
                            "title": product_data.get('标题', '') if product_data else '',
                            "price": product_data.get('现价', 0) if product_data else 0,
                            "success": product_data is not None
                        }

                    except Exception as e:
                        error_msg = str(e)[:100]

                        # 记录错误
                        if instance:
                            need_switch = instance.record_error()
                            # 如果需要切换IP（连续2次失败），会在下次循环中切换

                        # 如果还有重试机会，继续尝试
                        if attempt < max_retries:
                            print(f"    [WARN] 提取失败: {error_msg}")
                            continue

                        # 所有尝试都失败了
                        print(f"    [ERROR] 产品提取失败（已重试 {max_retries} 次，含IP切换）: {error_msg}")
                        return {
                            "product_id": link['product_id'],
                            "url": product_url,
                            "category": req.category,
                            "page": page_num,
                            "title": '',
                            "price": 0,
                            "success": False,
                            "error": error_msg
                        }

                    finally:
                        if instance:
                            await browser_pool.release(instance)

            # 并发提取产品（每批最多3个，对应3个浏览器实例）
            products_to_extract = product_links[:12]
            batch_size = browser_pool.max_instances

            for i in range(0, len(products_to_extract), batch_size):
                batch = products_to_extract[i:i + batch_size]
                print(f"\n[并发] 提取批次 {i//batch_size + 1} ({len(batch)} 个产品)")

                # 并发执行
                tasks = [
                    extract_single_product(link, i + idx + 1, len(products_to_extract))
                    for idx, link in enumerate(batch)
                ]
                batch_results = await asyncio.gather(*tasks)
                results.extend(batch_results)

                print(f"[完成] 批次完成，成功 {sum(1 for r in batch_results if r['success'])}/{len(batch)}")

            # 页间延迟
            if page_num < req.pages:
                print(f"等待 {req.delay} 秒...")
                await page.wait_for_timeout(int(req.delay * 1000))

        # 刷新所有实例的缓冲区
        for instance in browser_pool.instances:
            await instance.flush_buffer()

        return {
            "success": True,
            "category": req.category,
            "category_name": cat_info['name'],
            "pages_scraped": req.pages,
            "products_found": len(results),
            "skipped_count": sum(1 for r in results if r.get("skipped")),
            "new_count": sum(1 for r in results if not r.get("skipped") and r.get("success")),
            "products": results
        }

    except Exception as e:
        print(f"错误: {e}")
        return {"success": False, "error": str(e)}


@app.post("/rpc/scrape_batch")
async def scrape_batch(req: BatchScrapeRequest, background_tasks: BackgroundTasks):
    """批量抓取多个分类"""

    # 验证分类
    invalid_cats = [c for c in req.categories if c not in CATEGORIES]
    if invalid_cats:
        return {
            "success": False,
            "error": f"未知分类: {invalid_cats}. 可用分类: {list(CATEGORIES.keys())}"
        }

    print(f"\n[START] 批量抓取")
    print(f"分类: {req.categories}")
    print(f"每分类页数: {req.pages_per_category}")

    all_results = {}
    total_products = 0

    for category in req.categories:
        cat_info = CATEGORIES[category]
        print(f"\n{'='*60}")
        print(f"分类: {cat_info['name']} ({category})")
        print(f"{'='*60}")

        cat_req = CategoryScrapeRequest(
            category=category,
            pages=req.pages_per_category,
            delay=req.delay
        )

        result = await scrape_category(cat_req)

        if result.get("success"):
            all_results[category] = result
            total_products += result.get("products_found", 0)
        else:
            all_results[category] = {"error": result.get("error")}

    return {
        "success": True,
        "categories_requested": req.categories,
        "categories_completed": [c for c in req.categories if all_results[c].get("success")],
        "total_products": total_products,
        "results": all_results
    }


@app.get("/rpc/stats")
async def get_stats():
    """获取捕获统计"""
    pool_stats = browser_pool.get_stats()
    return {
        "success": True,
        "pool_stats": pool_stats,
        "max_instances": browser_pool.max_instances,
        "deduplication": {
            "enabled": ENABLE_DEDUPLICATION,
            "existing_count": len(existing_product_ids),
            "excel_file": EXCEL_FILE
        }
    }


@app.post("/rpc/reload_dedup")
async def reload_deduplication():
    """重新加载已爬取的产品ID列表"""
    result = reload_existing_product_ids()
    return {
        "success": True,
        "message": f"已重新加载产品ID列表",
        "old_count": result["old_count"],
        "new_count": result["new_count"],
        "added": result["added"]
    }


@app.get("/rpc/categories")
async def get_categories():
    """获取所有可用分类"""
    return {
        "success": True,
        "categories": CATEGORIES,
        "count": len(CATEGORIES)
    }


class PageInfoRequest(BaseModel):
    url: str


@app.post("/rpc/get_page_info")
async def get_page_info(req: PageInfoRequest):
    """获取分类页面的总页数"""
    try:
        print(f"\n[PAGE_INFO] 检测页面: {req.url}")

        # 导航到页面
        await page.goto(req.url, wait_until='domcontentloaded', timeout=30000)
        await page.wait_for_timeout(3000)

        # 获取总页数（从页码链接中获取最大值）
        page_info = await page.evaluate("""
            () => {
                // 查找所有包含 page= 参数的链接
                const pageLinks = Array.from(document.querySelectorAll('a[href*="page="]'));
                const pageNumbers = pageLinks.map(a => {
                    const match = a.href.match(/page=(\\d+)/);
                    return match ? parseInt(match[1]) : null;
                }).filter(n => n !== null);

                // 获取最大页码
                const maxPage = Math.max(...pageNumbers, 0);

                // 检查是否有产品链接
                const productLinks = document.querySelectorAll('a[href*="/s/"]');

                return {
                    total_pages: maxPage || 0,
                    has_products: productLinks.length > 0,
                    product_links_count: productLinks.length
                };
            }
        """)

        total_pages = page_info.get("total_pages", 0)

        # 如果没有找到页码链接，检查是否有产品
        if total_pages == 0:
            if page_info.get("has_products"):
                total_pages = 1  # 有产品但无分页链接，说明只有1页
                print(f"[PAGE_INFO] 检测到产品但无分页链接，设为1页")
            else:
                total_pages = 0  # 无产品
                print(f"[PAGE_INFO] 无产品")

        print(f"[PAGE_INFO] 总页数: {total_pages}")

        return {
            "success": True,
            "url": req.url,
            "total_pages": total_pages,
            "has_products": page_info.get("has_products", False)
        }

    except Exception as e:
        print(f"[PAGE_INFO] 错误: {e}")
        return {
            "success": False,
            "url": req.url,
            "error": str(e),
            "total_pages": 1  # 默认返回1页
        }


@app.get("/health")
async def health():
    """健康检查"""
    return {"status": "ok", "timestamp": datetime.now().isoformat()}


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=1578)

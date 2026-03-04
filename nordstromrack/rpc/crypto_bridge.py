"""加密桥接模块 - 实时保存捕获的数据 + 从浏览器JS提取产品数据"""
from playwright.async_api import Page
import json
import logging
import asyncio
import re
import sys
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)


# JavaScript 代码：从 __INITIAL_CONFIG__ 提取完整产品数据
EXTRACT_PRODUCT_JS = """
() => {
    const config = window.__INITIAL_CONFIG__;
    const url = window.location.href;
    const productIdMatch = url.match(/\\/(\\d{7})/);
    const productId = productIdMatch ? productIdMatch[1] : null;

    if (!productId || !config || !config.stylesById || !config.stylesById.data) {
        return {error: '无法找到产品数据'};
    }

    const styleData = config.stylesById.data[productId];
    if (!styleData) {
        return {error: '产品数据不存在: ' + productId};
    }

    // 提取标题 (尝试多个字段)
    const title = styleData.displayName || styleData.productName || styleData.name || styleData.productTitle || '';

    // 提取品牌 (使用 brand.brandName)
    const brand = styleData.brand?.brandName || styleData.brand?.displayName || '';

    // 提取尺码信息
    const availableSizes = [];
    const skus = styleData.skus;
    if (skus && skus.byId && skus.allIds) {
        for (const skuId of skus.allIds) {
            const sku = skus.byId[skuId];
            if (sku && (sku.isAvailable || sku.isBuyable)) {
                const sizeName = sku.sizeDisplayValue || sku.sizeName;
                if (sizeName && !availableSizes.includes(sizeName)) {
                    availableSizes.push(sizeName);
                }
            }
        }
    }

    // 提取图片 (从页面的 img 标签获取)
    let imageUrl = '';
    const productImg = document.querySelector('img[class*="product"], img[alt*="' + title + '"], img[src*="nordstrommedia"]');
    if (productImg) {
        imageUrl = productImg.src || '';
        // 获取高分辨率图片
        if (imageUrl.includes('?')) {
            imageUrl = imageUrl.split('?')[0];
        }
    }

    // 提取价格 (使用 priceRange.min.units 而非 price.units)
    const price = styleData.price || {};
    const stylePrice = price.style || {};
    const regularPrice = stylePrice.regular?.priceRange?.min?.units ||
                         stylePrice.regular?.price?.units ||
                         stylePrice.totalPriceRange?.min?.units || 0;
    const comparePrice = stylePrice.compareAt?.priceRange?.min?.units ||
                          stylePrice.compareAt?.price?.units || 0;
    const percentOff = stylePrice.regular?.percentOffCompareAtRange?.min ||
                       stylePrice.totalPercentOffRange?.min ||
                       stylePrice.percentOffCompareAt || 0;

    // 提取评论 - 使用 reviews 而非 reviewStatistics
    const reviews = styleData.reviews || {};
    const averageRating = reviews.averageRating || 0;
    const reviewCount = reviews.numberOfReviews || 0;

    // 提取徽章 - 使用 enticements
    const badges = [];
    const enticements = styleData.enticements || [];
    for (const ent of enticements) {
        if (ent.title) {
            // 去除 HTML 标签
            const text = ent.title.replace(/<[^>]+>/g, '').trim();
            if (text && !badges.includes(text)) {
                badges.push(text);
            }
        }
    }

    // 提取特性
    const features = styleData.features || [];

    // 提取描述
    let description = styleData.description || '';
    description = description.replace(/<[^>]+>/g, '');

    // 提取面包屑分类 - breadcrumb 是数组
    let category = '其他';
    let sourceCategory = '其他';
    const breadcrumb = styleData.breadcrumb;
    if (breadcrumb && Array.isArray(breadcrumb) && breadcrumb.length > 0) {
        category = breadcrumb[breadcrumb.length - 1]?.name || '其他';
        if (breadcrumb.length > 1) {
            sourceCategory = breadcrumb[breadcrumb.length - 2]?.name || '其他';
        }
    }

    // 提取尺码详情 - 使用 fitAndSize.contextualSizeDetail
    const sizeDescription = styleData.fitAndSize?.contextualSizeDetail || '';

    // 提取浏览次数 - 使用 productEngagement.pageViews.count
    const viewerCount = parseInt(styleData.productEngagement?.pageViews?.count) || 0;

    // 提取颜色 - 从 filterOptions 或其他地方获取
    let colorName = '';
    // 检查是否有颜色选项
    if (styleData.filterOptions && styleData.filterOptions.includes('color')) {
        // 可能需要从其他地方获取当前颜色
        const selectedColor = styleData.selectedColor || styleData.color?.name || '';
        colorName = selectedColor;
    }

    // 提取位置和来源PDP ID - 从 URL 参数
    let placement = '';
    let sourcePdpId = '';
    try {
        const urlParams = new URLSearchParams(window.location.search);
        // 从 recs_placement 参数获取位置
        placement = urlParams.get('recs_placement') || urlParams.get('placement') || '';
        // 从 recs_seed 参数获取来源 PDP ID
        sourcePdpId = urlParams.get('recs_seed') || urlParams.get('sourcePdpId') || '';
    } catch (e) {
        // URL 参数解析失败
    }

    // 返回完整的产品数据（24字段）
    return {
        产品ID: productId,
        图片链接: imageUrl,
        标题: title,
        品牌: brand,
        原价: comparePrice || regularPrice,
        现价: regularPrice,
        折扣: percentOff + '%',
        平均评分: averageRating,
        评论数: reviewCount,
        浏览次数: viewerCount,
        徽章: badges.join(', '),
        位置: placement,
        来源PDP_ID: sourcePdpId,
        分类: category,
        来源分类: sourceCategory,
        产品链接: url,
        时间戳: new Date().toISOString(),
        描述: description,
        特性: features.join(', '),
        尺码详情: sizeDescription,
        可用尺码: availableSizes.join(', '),
        颜色: colorName
    };
}
"""


class CryptoBridge:
    """加密桥接器 - 实时保存加密请求 + 每10个产品增量保存Excel"""

    def __init__(self, page: Page, save_dir: str = "./captured", output_dir: str = "./output", batch_size: int = 10,
                 shared_buffer=None, shared_exporter=None):
        self.page = page
        self.captured_data = {}
        self.save_dir = Path(save_dir)
        self.save_dir.mkdir(exist_ok=True)
        self.counter = 0
        self.extracted_products = set()  # 记录已提取的产品ID，用于去重
        self.batch_size = batch_size  # 每 N 个产品保存一次Excel

        # 使用共享缓冲区或创建自己的
        if shared_buffer is not None:
            self.product_buffer = shared_buffer
            self.use_shared_buffer = True
        else:
            self.product_buffer = []  # 产品缓冲区
            self.use_shared_buffer = False

        # 初始化Excel导出器（使用共享的或创建新的）
        if shared_exporter is not None:
            self.exporter = shared_exporter
        else:
            sys.path.append(str(Path(__file__).parent.parent.parent))
            from export_data import NordstromExporter
            self.exporter = NordstromExporter(captured_dir=str(self.save_dir), output_dir=output_dir)

        self._setup_interceptors()

    def _setup_interceptors(self):
        """设置请求拦截器"""
        async def handle_request(request):
            url = request.url
            headers = request.headers

            # 捕获 API 请求和产品页面 HTML
            if '/api/' in url or '/s/' in url:
                self.counter += 1

                # 保存请求
                data = {
                    'id': self.counter,
                    'url': url,
                    'method': request.method,
                    'headers': dict(headers),
                    'post_data': request.post_data,
                    'timestamp': datetime.now().isoformat()
                }

                self.captured_data[url] = data

                # 实时保存到文件
                filename = self.save_dir / f"request_{self.counter:03d}.json"
                with open(filename, 'w', encoding='utf-8') as f:
                    json.dump(data, f, indent=2, ensure_ascii=False)

                logger.info(f"[{self.counter}] Captured: {url[:60]}...")

                # 如果是cake请求，特别标记
                if 'cake' in url or 'cupcake' in url:
                    crypto_file = self.save_dir / "crypto_headers.json"
                    crypto_data = {
                        'x-y8s6k3hl-a': headers.get('x-y8s6k3hl-a', ''),
                        'x-y8s6k3hl-b': headers.get('x-y8s6k3hl-b', ''),
                        'x-y8s6k3hl-c': headers.get('x-y8s6k3hl-c', ''),
                        'x-y8s6k3hl-d': headers.get('x-y8s6k3hl-d', ''),
                        'x-y8s6k3hl-f': headers.get('x-y8s6k3hl-f', ''),
                        'newrelic': headers.get('newrelic', ''),
                        'traceparent': headers.get('traceparent', ''),
                    }
                    with open(crypto_file, 'w', encoding='utf-8') as f:
                        json.dump(crypto_data, f, indent=2, ensure_ascii=False)
                    print(f"[CRYPTO] Saved加密头到 crypto_headers.json")

        async def handle_response(response):
            url = response.url

            # 捕获 API 响应和产品页面 HTML
            content_type = response.headers.get('content-type', '')

            should_capture = (
                '/api/' in url or  # API 响应
                ('/s/' in url and 'text/html' in content_type)  # 产品页面 HTML
            )

            if should_capture:
                try:
                    body = await response.text()
                    if body:
                        # 保存响应
                        resp_data = {
                            'url': url,
                            'status': response.status,
                            'headers': dict(response.headers),
                            'content_type': content_type,
                            'body': body,
                            'timestamp': datetime.now().isoformat()
                        }
                        filename = self.save_dir / f"response_{self.captured_data.get(url, {}).get('id', 0):03d}.json"
                        with open(filename, 'w', encoding='utf-8') as f:
                            json.dump(resp_data, f, indent=2, ensure_ascii=False)
                        print(f"[RESPONSE] Saved响应: {url[:50]}... ({content_type[:30]})")
                except Exception as e:
                    logger.error(f"保存响应失败: {e}")

        self.page.on('request', handle_request)
        self.page.on('response', handle_response)

    async def get_crypto_headers(self) -> dict:
        """获取当前加密头"""
        crypto_file = self.save_dir / "crypto_headers.json"
        if crypto_file.exists():
            with open(crypto_file, 'r', encoding='utf-8') as f:
                return json.load(f)
        return {}

    async def extract_and_save_product_data(self, url: str) -> dict:
        """导航到URL并从浏览器JS提取产品数据，保存为干净的JSON
        使用智能等待机制：if判断检测数据，25秒超时
        每10个产品触发一次Excel增量保存

        Args:
            url: 产品页面 URL

        Returns:
            提取的产品数据字典，如果产品已存在则返回已保存的数据
        """
        # 先从 URL 提取产品 ID，检查是否已提取
        import re
        match = re.search(r'/(\d{7})', url)
        if match:
            product_id = match.group(1)
            if product_id in self.extracted_products:
                logger.info(f"[EXTRACT] 产品 {product_id} 已提取，跳过")
                # 返回已保存的数据
                filename = self.save_dir / f"product_{product_id}.json"
                if filename.exists():
                    with open(filename, 'r', encoding='utf-8') as f:
                        return json.load(f)
                return None

        logger.info(f"[EXTRACT] 正在提取产品数据: {url}")

        # 导航到产品页面
        await self.page.goto(url, wait_until='domcontentloaded', timeout=45000)

        # 智能等待机制：循环检测数据是否加载完成，最多25秒
        max_wait_time = 25  # 等待重定向和慢页面
        check_interval = 0.3  # 每0.3秒检查一次
        waited_time = 0

        logger.info(f"[EXTRACT] 等待数据加载（最多{max_wait_time}秒）...")

        while waited_time < max_wait_time:
            # if判断：检查 __INITIAL_CONFIG__ 和产品数据是否存在
            data_ready = await self.page.evaluate("""
                () => {
                    try {
                        const config = window.__INITIAL_CONFIG__;
                        if (!config || !config.stylesById || !config.stylesById.data) {
                            return false;
                        }

                        const url = window.location.href;
                        const match = url.match(/\\/(\\d{7})/);
                        if (!match) return true;  // 没有产品ID的页面也继续

                        const pid = match[1];
                        const productData = config.stylesById.data[pid];

                        // 检查关键数据是否存在
                        if (!productData) return false;

                        // 至少要有displayName或productName
                        return !!(productData.displayName || productData.productName);
                    } catch(e) {
                        return false;
                    }
                }
            """)

            if data_ready:
                logger.info(f"[EXTRACT] 数据已加载完成（等待{waited_time:.1f}秒）")
                break

            # 数据未准备好，继续等待
            await self.page.wait_for_timeout(int(check_interval * 1000))
            waited_time += check_interval

        # 检查页面是否有数据
        page_data = await self.page.evaluate("""
            () => {
                try {
                    const config = window.__INITIAL_CONFIG__;
                    if (!config || !config.stylesById || !config.stylesById.data) {
                        return {has_config: false};
                    }

                    const url = window.location.href;
                    const match = url.match(/\\/(\\d{7})/);
                    if (!match) return {has_config: true, pid: null, productData: null};

                    const pid = match[1];
                    const productData = config.stylesById.data[pid];

                    return {
                        has_config: true,
                        pid: pid,
                        productData: productData,
                        has_product: !!productData
                    };
                } catch(e) {
                    return {has_config: false, error: String(e)};
                }
            }
        """)

        if not page_data.get("has_config"):
            logger.error(f"[EXTRACT] 页面无 __INITIAL_CONFIG__")
            # 保存HTML到log.txt
            await self._save_error_html(url, "无 __INITIAL_CONFIG__")
            return None

        product_data_raw = page_data.get("productData")
        current_url = await self.page.evaluate("() => window.location.href")

        # 提取产品数据（使用增强版JS）
        extract_result = await self.page.evaluate("""
            (productData) => {
                if (!productData) {
                    return {error: '产品数据不存在', all_empty: true};
                }

                // 辅助函数：获取值，如果为空则返回 "N/A"
                const getValue = (value) => {
                    if (value === null || value === undefined || value === '') {
                        return 'N/A';
                    }
                    return value;
                };

                // 提取标题
                const title = getValue(productData.displayName || productData.productName || productData.name || productData.productTitle);

                // 提取品牌
                const brand = getValue(productData.brand?.brandName || productData.brand?.displayName);

                // 提取尺码信息
                const availableSizes = [];
                const skus = productData.skus;
                if (skus && skus.byId && skus.allIds) {
                    for (const skuId of skus.allIds) {
                        const sku = skus.byId[skuId];
                        if (sku && (sku.isAvailable || sku.isBuyable)) {
                            const sizeName = sku.sizeDisplayValue || sku.sizeName;
                            if (sizeName && !availableSizes.includes(sizeName)) {
                                availableSizes.push(sizeName);
                            }
                        }
                    }
                }

                // 提取图片
                let imageUrl = '';
                const productImg = document.querySelector('img[class*="product"], img[alt*="' + title + '"], img[src*="nordstrommedia"]');
                if (productImg) {
                    imageUrl = productImg.src || '';
                    if (imageUrl.includes('?')) {
                        imageUrl = imageUrl.split('?')[0];
                    }
                }

                // 提取价格
                const price = productData.price || {};
                const stylePrice = price.style || {};
                const regularPrice = stylePrice.regular?.priceRange?.min?.units ||
                                     stylePrice.regular?.price?.units ||
                                     stylePrice.totalPriceRange?.min?.units || 0;
                const comparePrice = stylePrice.compareAt?.priceRange?.min?.units ||
                                      stylePrice.compareAt?.price?.units || 0;
                const percentOff = stylePrice.regular?.percentOffCompareAtRange?.min ||
                                   stylePrice.totalPercentOffRange?.min ||
                                   stylePrice.percentOffCompareAt || 0;

                // 提取评论
                const reviews = productData.reviews || {};
                const averageRating = getValue(reviews.averageRating || 0);
                const reviewCount = getValue(reviews.numberOfReviews || 0);

                // 提取徽章
                const badges = [];
                const enticements = productData.enticements || [];
                for (const ent of enticements) {
                    if (ent.title) {
                        const text = ent.title.replace(/<[^>]+>/g, '').trim();
                        if (text && !badges.includes(text)) {
                            badges.push(text);
                        }
                    }
                }

                // 提取特性
                const features = productData.features || [];

                // 提取描述
                let description = productData.description || '';
                description = description.replace(/<[^>]+>/g, '');

                // 提取面包屑分类
                let category = getValue('N/A');
                let sourceCategory = getValue('N/A');
                const breadcrumb = productData.breadcrumb;
                if (breadcrumb && Array.isArray(breadcrumb) && breadcrumb.length > 0) {
                    category = getValue(breadcrumb[breadcrumb.length - 1]?.name || 'N/A');
                    if (breadcrumb.length > 1) {
                        sourceCategory = getValue(breadcrumb[breadcrumb.length - 2]?.name || 'N/A');
                    }
                }

                // 提取尺码详情
                const sizeDescription = getValue(productData.fitAndSize?.contextualSizeDetail || 'N/A');

                // 提取浏览次数
                const viewerCount = getValue(parseInt(productData.productEngagement?.pageViews?.count) || 0);

                // 提取颜色
                let colorName = getValue(productData.filterOptions && productData.filterOptions.includes('color')
                    ? (productData.selectedColor || productData.color?.name || 'N/A')
                    : 'N/A');

                // 提取位置和来源PDP ID
                let placement = getValue('N/A');
                let sourcePdpId = getValue('N/A');
                try {
                    const urlParams = new URLSearchParams(window.location.search);
                    placement = getValue(urlParams.get('recs_placement') || urlParams.get('placement') || 'N/A');
                    sourcePdpId = getValue(urlParams.get('recs_seed') || urlParams.get('sourcePdpId') || 'N/A');
                } catch (e) {
                    // URL 参数解析失败
                }

                // 检查是否全部为空
                const allEmpty = !(
                    productData.displayName || productData.productName ||
                    productData.brand?.brandName ||
                    regularPrice
                );

                return {
                    all_empty: allEmpty,
                    产品ID: getValue(window.location.href.match(/\\\\/(\\d{7})/)?.[1] || 'unknown'),
                    图片链接: getValue(imageUrl),
                    标题: title,
                    品牌: brand,
                    原价: getValue(comparePrice || regularPrice),
                    现价: getValue(regularPrice),
                    折扣: getValue(percentOff + '%'),
                    平均评分: averageRating,
                    评论数: reviewCount,
                    浏览次数: viewerCount,
                    徽章: getValue(badges.join(', ') || 'N/A'),
                    位置: placement,
                    来源PDP_ID: sourcePdpId,
                    分类: category,
                    来源分类: sourceCategory,
                    产品链接: window.location.href,
                    时间戳: new Date().toISOString(),
                    描述: getValue(description),
                    特性: getValue(features.join(', ') || 'N/A'),
                    尺码详情: sizeDescription,
                    可用尺码: getValue(availableSizes.join(', ') || 'N/A'),
                    颜色: colorName
                };
            }
        """, product_data_raw)

        # 检查是否全部为空
        if isinstance(extract_result, dict) and extract_result.get("all_empty"):
            logger.error(f"[EXTRACT] 产品数据全部为空")
            # 保存HTML到log.txt
            await self._save_error_html(current_url, "产品数据全部为空")

            # 仍然保存一个全为N/A的记录
            product_id = extract_result.get('产品ID', 'unknown')
            extract_result['all_empty'] = False  # 标记为已处理

            filename = self.save_dir / f"product_{product_id}.json"
            with open(filename, 'w', encoding='utf-8') as f:
                json.dump(extract_result, f, indent=2, ensure_ascii=False)

            if product_id != 'unknown':
                self.extracted_products.add(product_id)

            return extract_result

        # 检查是否有错误
        if isinstance(extract_result, dict) and 'error' in extract_result:
            logger.error(f"[EXTRACT] 提取失败: {extract_result['error']}")
            return None

        if not extract_result:
            logger.error("[EXTRACT] 提取返回空数据")
            return None

        # 保存为干净的 JSON 文件
        product_id = extract_result.get('产品ID', 'unknown')
        filename = self.save_dir / f"product_{product_id}.json"

        with open(filename, 'w', encoding='utf-8') as f:
            json.dump(extract_result, f, indent=2, ensure_ascii=False)

        # 标记为已提取
        if product_id != 'unknown':
            self.extracted_products.add(product_id)

        logger.info(f"[EXTRACT] 产品数据已保存: {filename}")
        print(f"[EXTRACT] [OK] {product_id}: {extract_result.get('标题', 'Unknown')}")

        # 添加到缓冲区（仅当不使用共享缓冲区时）
        if not self.use_shared_buffer:
            self.product_buffer.append(extract_result)
            buffer_size = len(self.product_buffer)

            # 每 batch_size 个产品触发一次Excel保存
            if buffer_size >= self.batch_size:
                print(f"\n[BATCH] 已收集 {buffer_size} 个产品，正在增量保存到Excel...")
                try:
                    # 在同步上下文中运行异步导出
                    import threading
                    result = [None]

                    def run_export():
                        result[0] = self.exporter.append_products_to_excel(self.product_buffer)

                    thread = threading.Thread(target=run_export)
                    thread.start()
                    thread.join(timeout=60)

                    if result[0] is not None:
                        print(f"[BATCH] Excel增量保存完成! 追加了 {result[0]} 个产品")
                    else:
                        print(f"[BATCH] Excel保存超时或失败")

                    # 清空缓冲区
                    self.product_buffer = []

                except Exception as e:
                    logger.error(f"[BATCH] Excel保存失败: {e}")

        return extract_result

    async def _save_error_html(self, url: str, reason: str):
        """保存错误页面的HTML到log.txt"""
        try:
            # 获取页面HTML
            html = await self.page.content()

            log_file = self.save_dir / "log.txt"
            timestamp = datetime.now().isoformat()

            log_entry = f"""
{'='*60}
错误时间: {timestamp}
错误原因: {reason}
产品URL: {url}
{'='*60}
页面HTML:
{html[:10000]}  # 限制HTML长度，避免日志文件过大
{'='*60}

"""

            with open(log_file, 'a', encoding='utf-8') as f:
                f.write(log_entry)

            print(f"[ERROR] HTML已保存到: {log_file}")

        except Exception as e:
            logger.error(f"[ERROR] 保存HTML失败: {e}")

    async def flush_buffer(self):
        """刷新缓冲区，保存剩余产品到Excel"""
        if self.product_buffer:
            print(f"\n[FLUSH] 保存剩余 {len(self.product_buffer)} 个产品到Excel...")
            try:
                import threading
                result = [None]

                def run_export():
                    result[0] = self.exporter.append_products_to_excel(self.product_buffer)

                thread = threading.Thread(target=run_export)
                thread.start()
                thread.join(timeout=60)

                if result[0] is not None:
                    print(f"[FLUSH] 完成! 追加了 {result[0]} 个产品")

                # 清空缓冲区（仅当不使用共享缓冲区时）
                if not self.use_shared_buffer:
                    self.product_buffer = []

            except Exception as e:
                logger.error(f"[FLUSH] 保存失败: {e}")

    async def extract_product_quick(self, url: str) -> dict:
        """快速提取产品数据 - 用if判断检测数据，不用超时等待

        工作流程：
        1. 导航到页面
        2. if判断检查 __INITIAL_CONFIG__ 是否存在
        3. 如果存在 → 立刻提取
        4. 如果不存在 → 返回空值（不等超时）

        Args:
            url: 产品页面 URL

        Returns:
            提取的产品数据字典，如果数据不存在返回None
        """
        logger.info(f"[QUICK] 快速提取: {url}")

        # 导航到产品页面
        await self.page.goto(url, wait_until='domcontentloaded', timeout=30000)

        # 短暂等待让页面开始加载
        await self.page.wait_for_timeout(2000)

        # if判断检查数据是否已加载
        has_data = await self.page.evaluate("""
            () => {
                try {
                    const config = window.__INITIAL_CONFIG__;
                    if (!config || !config.stylesById || !config.stylesById.data) {
                        return false;
                    }

                    const url = window.location.href;
                    const match = url.match(/\\\\/(\\d{7})/);
                    if (!match) return false;

                    const productId = match[1];
                    const productData = config.stylesById.data[productId];

                    return productData !== null && productData !== undefined;
                } catch (e) {
                    return false;
                }
            }
        """)

        # if判断：数据存在就立刻提取，不存在就返回空
        if has_data:
            # 数据存在，立刻提取
            product_data = await self.page.evaluate(EXTRACT_PRODUCT_JS)

            if isinstance(product_data, dict) and 'error' in product_data:
                logger.error(f"[QUICK] 提取失败: {product_data['error']}")
                return None

            if not product_data:
                logger.error("[QUICK] 提取返回空数据")
                return None

            # 保存产品数据
            product_id = product_data.get('产品ID', 'unknown')
            filename = self.save_dir / f"product_{product_id}.json"

            with open(filename, 'w', encoding='utf-8') as f:
                json.dump(product_data, f, indent=2, ensure_ascii=False)

            logger.info(f"[QUICK] 提取成功: {product_id}")
            return product_data

        else:
            # 数据不存在，直接返回空（不等超时）
            logger.warning(f"[QUICK] 数据未找到，返回空值")
            return None

    async def get_stats(self) -> dict:
        """获取捕获统计"""
        return {
            'total_requests': self.counter,
            'saved_files': len(list(self.save_dir.glob("*.json")))
        }

"""浏览器池 v2 - 集成指纹随机化、KDL v2 代理和 Bright Data 代理

新功能:
1. 浏览器指纹随机化
2. KDL v2 Token 认证
3. Bright Data 代理支持
4. 完整的环境重置
5. 自动故障转移

使用方法:
    from nordstromrack.rpc.browser_pool_v2 import BrowserPoolV2

    # 使用 Bright Data 代理
    pool = BrowserPoolV2(
        max_instances=3,
        use_fingerprint=True,      # 启用指纹随机化
        use_brightdata=True,       # 使用 Bright Data 代理
        brightdata_customer_id="your_id",
        brightdata_zone_name="datacenter_proxy1",
        brightdata_zone_password="your_password"
    )
    await pool.start()
"""
import asyncio
import logging
from pathlib import Path
from typing import Optional, List
from playwright.async_api import async_playwright, Browser, BrowserContext, Page
from .crypto_bridge import CryptoBridge
from .fingerprint import FingerprintManager, FingerprintPool
from .kdl_proxy_v2 import KDLProxyManagerV2
from .brightdata_proxy import BrightDataProxyAdapter

logger = logging.getLogger(__name__)


class BrowserInstanceV2:
    """单个浏览器实例封装 v2 - 集成指纹随机化"""

    def __init__(
        self,
        instance_id: int,
        save_dir: str = "./captured",
        use_proxy: bool = False,
        use_clash: bool = False,
        clash_manager=None,
        auto_failover: bool = True,
        enable_ip_check: bool = False,
        use_kdl_v2: bool = False,
        kdl_manager=None,
        use_brightdata: bool = False,
        brightdata_manager=None,
        use_fingerprint: bool = True,
        fingerprint_pool=None
    ):
        self.instance_id = instance_id
        self.save_dir = save_dir
        self.use_proxy = use_proxy
        self.use_clash = use_clash
        self.clash_manager = clash_manager
        self.auto_failover = auto_failover
        self.enable_ip_check = enable_ip_check
        self.use_kdl_v2 = use_kdl_v2
        self.kdl_manager = kdl_manager
        self.use_brightdata = use_brightdata
        self.brightdata_manager = brightdata_manager
        self.use_fingerprint = use_fingerprint
        self.fingerprint_pool = fingerprint_pool

        # 状态
        self.context: Optional[BrowserContext] = None
        self.page: Optional[Page] = None
        self.bridge: Optional[CryptoBridge] = None
        self.is_busy = False
        self.error_count = 0
        self.max_errors = 2
        self.current_ip = None
        self.current_clash_node = None
        self.current_kdl_proxy = None
        self.fingerprint_manager = None

        # 共享的缓冲区和导出器
        self.product_buffer = []
        self.batch_size = 10

        # 初始化Excel导出器
        import sys
        sys.path.append(str(Path(__file__).parent.parent.parent))
        from export_data import NordstromExporter
        self.exporter = NordstromExporter(captured_dir=str(self.save_dir), output_dir="./output")

    async def init(self, browser: Browser):
        """初始化浏览器上下文（带指纹随机化）"""
        # 确定代理配置
        proxy_config = await self._get_proxy_config()

        # 获取指纹配置
        fingerprint_config = {}
        if self.use_fingerprint and self.fingerprint_pool:
            fingerprint_config = self.fingerprint_pool.get_next_fingerprint()
            self.fingerprint_manager = FingerprintManager()
            logger.info(f"[Browser #{self.instance_id}] 使用随机指纹配置")

        # 合并配置
        context_config = {**fingerprint_config}

        if proxy_config:
            context_config["proxy"] = proxy_config

        # 创建 context
        self.context = await browser.new_context(**context_config)

        # 如果使用指纹随机化，注入反检测脚本
        if self.use_fingerprint and self.fingerprint_manager:
            # 在 context 级别设置一些路由
            await self.context.add_init_script("""
                // 在页面加载前注入
                Object.defineProperty(navigator, 'webdriver', {
                    get: () => undefined
                });
            """)

        # 初始化环境
        await self.reset_environment()

        # 检测IP
        if proxy_config and self.enable_ip_check:
            self.current_ip = await self.check_current_ip()
            proxy_info = self._get_proxy_info()
            logger.info(f"[Browser #{self.instance_id}] 初始化完成（代理IP: {self.current_ip}{proxy_info}）")
        elif proxy_config:
            proxy_info = self._get_proxy_info()
            logger.info(f"[Browser #{self.instance_id}] 初始化完成{proxy_info}")
        else:
            logger.info(f"[Browser #{self.instance_id}] 初始化完成（无代理）")

    async def _get_proxy_config(self) -> Optional[dict]:
        """获取代理配置"""
        if self.use_kdl_v2 and self.kdl_manager:
            kdl_proxy = await self.kdl_manager.get_proxy()
            if kdl_proxy:
                self.current_kdl_proxy = kdl_proxy
                return {
                    "server": f"http://{kdl_proxy.host}:{kdl_proxy.port}",
                    "username": kdl_proxy.username,
                    "password": kdl_proxy.password
                }
        elif self.use_brightdata and self.brightdata_manager:
            # 使用 Bright Data 代理管理器
            return self.brightdata_manager.get_proxy_config(
                session=f"browser_{self.instance_id}"
            )
        elif self.use_clash and self.clash_manager:
            return {"server": "socks5://127.0.0.1:7897"}
        elif self.use_proxy:
            # 默认 Bright Data 配置（向后兼容）
            return {
                "server": "http://brd.superproxy.io:33335",
                "username": "brd-customer-hl_e22be597-zone-datacenter_proxy1",
                "password": "z20vu48jpa6e"
            }
        return None

    def _get_proxy_info(self) -> str:
        """获取代理信息字符串"""
        if self.current_kdl_proxy:
            return f" (KDL: {self.current_kdl_proxy.host})"
        elif self.use_brightdata:
            return " (Bright Data)"
        elif self.current_clash_node:
            return f" (节点: {self.current_clash_node})"
        elif self.use_proxy:
            return " (Bright Data Legacy)"
        return ""

    async def check_current_ip(self) -> str:
        """检测当前IP地址"""
        try:
            page = await self.context.new_page()
            response = await page.goto("https://geo.brdtest.com/welcome.txt?product=dc&method=native", timeout=60000)
            text = await response.text()
            await page.close()
            ip = text.split('|')[0] if text else "Unknown"
            return ip
        except Exception as e:
            logger.warning(f"[Browser #{self.instance_id}] IP检测失败: {e}")
            return "Unknown"

    async def switch_ip(self, browser: Browser) -> str:
        """切换IP"""
        if self.use_kdl_v2 and self.kdl_manager:
            return await self._switch_kdl_proxy(browser)
        elif self.use_brightdata and self.brightdata_manager:
            return await self._switch_brightdata_session(browser)
        elif self.use_clash and self.clash_manager:
            return await self._switch_clash_node()
        else:
            return await self._switch_bright_data_ip(browser)

    async def _switch_kdl_proxy(self, browser: Browser) -> str:
        """切换 KDL 代理"""
        logger.warning(f"[Browser #{self.instance_id}] 切换 KDL 代理...")

        if not self.kdl_manager:
            return self.current_kdl_proxy.host if self.current_kdl_proxy else "Unknown"

        # 切换代理
        new_proxy = await self.kdl_manager.switch_proxy()
        if not new_proxy:
            return self.current_kdl_proxy.host if self.current_kdl_proxy else "Unknown"

        # 重建 context
        await self._rebuild_context(browser, {
            "server": f"http://{new_proxy.host}:{new_proxy.port}",
            "username": new_proxy.username,
            "password": new_proxy.password
        })

        self.current_kdl_proxy = new_proxy
        self.error_count = 0

        logger.info(f"[Browser #{self.instance_id}] KDL 代理已切换: {new_proxy.host}:{new_proxy.port}")
        return f"{new_proxy.host}:{new_proxy.port}"

    async def _switch_clash_node(self) -> str:
        """切换 Clash 节点"""
        logger.warning(f"[Browser #{self.instance_id}] 切换 Clash 节点...")

        if not self.clash_manager:
            return self.current_ip or "Unknown"

        if self.current_clash_node:
            await self.clash_manager.record_failure(self.current_clash_node)

        result = await self.clash_manager.test_and_switch(
            exclude=[self.current_clash_node] if self.current_clash_node else None
        )

        if result.get("success"):
            new_node = result.get("proxy", {}).get("name")
            self.current_clash_node = new_node
            if new_node:
                await self.clash_manager.record_success(new_node)
            self.error_count = 0
            logger.info(f"[Browser #{self.instance_id}] Clash 节点已切换: {new_node}")
            return new_node or "Unknown"
        else:
            return self.current_ip or "Unknown"

    async def _switch_brightdata_session(self, browser: Browser) -> str:
        """切换 Bright Data 会话（获取新IP）"""
        logger.warning(f"[Browser #{self.instance_id}] 切换 Bright Data 会话...")

        if not self.brightdata_manager:
            return self.current_ip or "Unknown"

        # 使用新的会话ID来获取新IP
        import time
        new_session_id = f"browser_{self.instance_id}_{int(time.time())}"
        proxy_config = self.brightdata_manager.get_proxy_config(session=new_session_id)

        # 重建 context
        await self._rebuild_context(browser, proxy_config)

        self.current_ip = await self.check_current_ip()
        self.error_count = 0

        logger.info(f"[Browser #{self.instance_id}] Bright Data 会话已切换: {self.current_ip}")
        return self.current_ip

    async def _switch_bright_data_ip(self, browser: Browser) -> str:
        """切换 Bright Data 代理IP（传统方式）"""
        logger.warning(f"[Browser #{self.instance_id}] 切换 Bright Data IP...")

        proxy_config = {
            "server": "http://brd.superproxy.io:33335",
            "username": "brd-customer-hl_e22be597-zone-datacenter_proxy1",
            "password": "z20vu48jpa6e"
        } if self.use_proxy else None

        await self._rebuild_context(browser, proxy_config)

        self.current_ip = await self.check_current_ip()
        self.error_count = 0

        logger.info(f"[Browser #{self.instance_id}] IP已切换: {self.current_ip}")
        return self.current_ip

    async def _rebuild_context(self, browser: Browser, proxy_config: Optional[dict]):
        """重建浏览器上下文"""
        # 关闭旧的
        if self.page and not self.page.is_closed():
            try:
                await self.page.close()
            except:
                pass
        if self.context:
            try:
                await self.context.close()
            except:
                pass

        # 获取新指纹
        fingerprint_config = {}
        if self.use_fingerprint and self.fingerprint_pool:
            fingerprint_config = self.fingerprint_pool.get_next_fingerprint()

        # 创建新的
        context_config = {**fingerprint_config}
        if proxy_config:
            context_config["proxy"] = proxy_config

        self.context = await browser.new_context(**context_config)

        # 重新注入反检测脚本
        if self.use_fingerprint and self.fingerprint_manager:
            await self.context.add_init_script("""
                Object.defineProperty(navigator, 'webdriver', {
                    get: () => undefined
                });
            """)

        # 重置环境
        await self.reset_environment()

    async def get_fresh_page(self) -> CryptoBridge:
        """获取全新的 page 和 bridge"""
        # 关闭旧的 page
        if self.page and not self.page.is_closed():
            try:
                await self.page.close()
            except:
                pass

        # 创建新的 page
        self.page = await self.context.new_page()

        # 注入反检测脚本
        if self.use_fingerprint and self.fingerprint_manager:
            await self.fingerprint_manager.add_stealth_scripts(self.page)

        # 清除存储
        await self.clear_page_storage()

        # 创建 CryptoBridge
        self.bridge = CryptoBridge(
            self.page,
            save_dir=self.save_dir,
            shared_buffer=self.product_buffer,
            shared_exporter=self.exporter,
            batch_size=self.batch_size
        )

        logger.debug(f"[Browser #{self.instance_id}] 创建新 page（指纹已刷新，存储已清除）")
        return self.bridge

    async def add_to_buffer(self, product_data: dict):
        """添加产品到缓冲区"""
        if not product_data:
            return

        self.product_buffer.append(product_data)

        if len(self.product_buffer) >= self.batch_size:
            print(f"\n[BATCH] [Browser #{self.instance_id}] 已收集 {len(self.product_buffer)} 个产品，正在增量保存到Excel...")
            try:
                import threading
                result = [None]

                def run_export():
                    result[0] = self.exporter.append_products_to_excel(self.product_buffer)

                thread = threading.Thread(target=run_export)
                thread.start()
                thread.join(timeout=60)

                if result[0] is not None:
                    print(f"[BATCH] [Browser #{self.instance_id}] Excel增量保存完成! 追加了 {result[0]} 个产品")
                else:
                    print(f"[BATCH] [Browser #{self.instance_id}] Excel保存超时或失败")

                self.product_buffer = []

            except Exception as e:
                logger.error(f"[BATCH] [Browser #{self.instance_id}] Excel保存失败: {e}")

    async def flush_buffer(self):
        """刷新缓冲区"""
        if self.product_buffer:
            print(f"\n[FLUSH] [Browser #{self.instance_id}] 保存剩余 {len(self.product_buffer)} 个产品到Excel...")
            try:
                count = self.exporter.append_products_to_excel(self.product_buffer)
                self.product_buffer = []
                print(f"[FLUSH] [Browser #{self.instance_id}] 保存完成! 追加了 {count} 个产品")
            except Exception as e:
                logger.error(f"[FLUSH] [Browser #{self.instance_id}] 保存失败: {e}")

    async def reset_environment(self):
        """完全重置浏览器环境"""
        if self.context:
            await self.context.clear_cookies()
            await self.context.clear_permissions()
        logger.debug(f"[Browser #{self.instance_id}] 环境已重置")

    async def clear_page_storage(self):
        """清除页面存储"""
        if self.page and not self.page.is_closed():
            try:
                await self.page.evaluate("""
                    () => {
                        localStorage.clear();
                        sessionStorage.clear();
                    }
                """)
                await self.page.evaluate("""
                    async () => {
                        if (window.indexedDB) {
                            try {
                                const databases = await indexedDB.databases();
                                for (const db of databases) {
                                    await new Promise((resolve, reject) => {
                                        const req = indexedDB.deleteDatabase(db.name);
                                        req.onsuccess = resolve;
                                        req.onerror = reject;
                                    });
                                }
                            } catch (e) {
                                console.log('IndexedDB 清除失败:', e);
                            }
                        }
                        if (window.caches) {
                            try {
                                const names = await caches.keys();
                                await Promise.all(names.map(name => caches.delete(name)));
                            } catch (e) {
                                console.log('缓存清除失败:', e);
                            }
                        }
                    }
                """)
                logger.debug(f"[Browser #{self.instance_id}] Page 存储已清除")
            except Exception as e:
                logger.warning(f"[Browser #{self.instance_id}] 清除 page 存储失败: {e}")

    def record_success(self):
        """记录成功"""
        self.error_count = 0

    def record_error(self):
        """记录错误"""
        self.error_count += 1
        logger.warning(f"[Browser #{self.instance_id}] 错误计数: {self.error_count}/{self.max_errors}")
        return self.error_count >= self.max_errors

    async def close(self):
        """关闭浏览器上下文"""
        if self.page and not self.page.is_closed():
            try:
                await self.page.close()
            except:
                pass
        if self.context:
            await self.context.close()
            logger.info(f"[Browser #{self.instance_id}] 已关闭")


class BrowserPoolV2:
    """浏览器池 v2 - 集成指纹随机化、KDL v2 和 Bright Data 代理"""

    def __init__(
        self,
        max_instances: int = 3,
        save_dir: str = "./captured",
        headless: bool = True,
        use_proxy: bool = False,
        use_clash: bool = False,
        clash_api_url: str = None,
        clash_proxy_group: str = None,
        clash_socks_port: int = None,
        clash_auto_check_interval: int = 60,
        clash_auto_failover: bool = True,
        use_kdl_v2: bool = False,
        kdl_secret_id: str = None,
        kdl_secret_key: str = None,
        kdl_num: int = 1,
        kdl_auto_refresh: bool = True,
        kdl_refresh_interval: int = 300,
        use_brightdata: bool = False,
        brightdata_customer_id: str = None,
        brightdata_zone_name: str = None,
        brightdata_zone_password: str = None,
        brightdata_host: str = "brd.superproxy.io",
        brightdata_port: int = 33335,
        enable_ip_check: bool = False,
        use_fingerprint: bool = True,
        fingerprint_pool_size: int = 10
    ):
        self.max_instances = max_instances
        self.save_dir = save_dir
        self.headless = headless
        self.use_proxy = use_proxy
        self.use_clash = use_clash
        self.use_kdl_v2 = use_kdl_v2
        self.use_brightdata = use_brightdata
        self.enable_ip_check = enable_ip_check
        self.use_fingerprint = use_fingerprint

        # Clash 配置
        self.clash_api_url = clash_api_url
        self.clash_proxy_group = clash_proxy_group
        self.clash_socks_port = clash_socks_port
        self.clash_auto_check_interval = clash_auto_check_interval
        self.clash_auto_failover = clash_auto_failover

        # KDL v2 配置
        self.kdl_secret_id = kdl_secret_id
        self.kdl_secret_key = kdl_secret_key
        self.kdl_num = kdl_num
        self.kdl_auto_refresh = kdl_auto_refresh
        self.kdl_refresh_interval = kdl_refresh_interval

        # Bright Data 配置
        self.brightdata_customer_id = brightdata_customer_id
        self.brightdata_zone_name = brightdata_zone_name
        self.brightdata_zone_password = brightdata_zone_password
        self.brightdata_host = brightdata_host
        self.brightdata_port = brightdata_port

        # 指纹池配置
        self.fingerprint_pool_size = fingerprint_pool_size

        # 状态
        self.playwright = None
        self.browser: Optional[Browser] = None
        self.clash_manager = None
        self.kdl_manager = None
        self.brightdata_manager = None
        self.fingerprint_pool = None
        self.instances: List[BrowserInstanceV2] = []
        self.lock = asyncio.Lock()
        self.semaphore = asyncio.Semaphore(max_instances)

    async def start(self):
        """启动浏览器池"""
        logger.info(f"[BrowserPoolV2] 启动浏览器池，实例数: {self.max_instances}")

        # 启动指纹池
        if self.use_fingerprint:
            logger.info("[BrowserPoolV2] 启动指纹池...")
            self.fingerprint_pool = FingerprintPool(size=self.fingerprint_pool_size)

        # 启动 KDL v2 管理器
        if self.use_kdl_v2:
            logger.info("[BrowserPoolV2] 启动 KDL v2 代理管理器...")
            self.kdl_manager = KDLProxyManagerV2(
                secret_id=self.kdl_secret_id,
                secret_key=self.kdl_secret_key,
                num=self.kdl_num,
                auto_refresh=self.kdl_auto_refresh,
                refresh_interval=self.kdl_refresh_interval
            )
            await self.kdl_manager.start()
            stats = self.kdl_manager.get_stats()
            logger.info(f"[BrowserPoolV2] KDL 代理数: {stats['total_proxies']}")

        # 启动 Bright Data 管理器
        elif self.use_brightdata:
            logger.info("[BrowserPoolV2] 启动 Bright Data 代理管理器...")
            self.brightdata_manager = BrightDataProxyAdapter(
                customer_id=self.brightdata_customer_id,
                zone_name=self.brightdata_zone_name,
                zone_password=self.brightdata_zone_password,
                host=self.brightdata_host,
                port=self.brightdata_port
            )
            # 测试代理连接
            if await self.brightdata_manager.test():
                logger.info(f"[BrowserPoolV2] Bright Data 代理测试成功")
            else:
                logger.warning(f"[BrowserPoolV2] Bright Data 代理测试失败，但将继续使用")
            info = self.brightdata_manager.get_info()
            logger.info(f"[BrowserPoolV2] Bright Data 配置: {info}")

        # 启动 Clash 管理器
        elif self.use_clash:
            logger.info("[BrowserPoolV2] 启动 Clash 代理管理器...")
            from .clash_proxy import ClashProxyManager
            self.clash_manager = ClashProxyManager(
                api_url=self.clash_api_url,
                proxy_group=self.clash_proxy_group,
                socks_port=self.clash_socks_port,
                auto_check_interval=self.clash_auto_check_interval
            )
            await self.clash_manager.start()

        # 启动 Playwright
        self.playwright = await async_playwright().start()
        self.browser = await self.playwright.chromium.launch(headless=self.headless)

        # 创建浏览器实例
        for i in range(self.max_instances):
            instance = BrowserInstanceV2(
                i + 1,
                save_dir=self.save_dir,
                use_proxy=self.use_proxy and not (self.use_clash or self.use_kdl_v2 or self.use_brightdata),
                use_clash=self.use_clash,
                clash_manager=self.clash_manager,
                auto_failover=self.clash_auto_failover,
                enable_ip_check=self.enable_ip_check,
                use_kdl_v2=self.use_kdl_v2,
                kdl_manager=self.kdl_manager,
                use_brightdata=self.use_brightdata,
                brightdata_manager=self.brightdata_manager,
                use_fingerprint=self.use_fingerprint,
                fingerprint_pool=self.fingerprint_pool
            )
            await instance.init(self.browser)
            self.instances.append(instance)

        logger.info(f"[BrowserPoolV2] 浏览器池启动完成，共 {len(self.instances)} 个实例")
        if self.use_fingerprint:
            logger.info(f"[BrowserPoolV2] 指纹池大小: {self.fingerprint_pool_size}")

    async def acquire(self) -> BrowserInstanceV2:
        """获取可用的浏览器实例"""
        await self.semaphore.acquire()

        async with self.lock:
            while True:
                for instance in self.instances:
                    if not instance.is_busy:
                        instance.is_busy = True
                        logger.debug(f"[BrowserPoolV2] 分配实例 #{instance.instance_id}")
                        return instance
                await asyncio.sleep(0.1)

    async def release(self, instance: BrowserInstanceV2):
        """释放浏览器实例"""
        instance.is_busy = False
        self.semaphore.release()
        logger.debug(f"[BrowserPoolV2] 释放实例 #{instance.instance_id}")

    async def close_all(self):
        """关闭所有浏览器实例"""
        logger.info("[BrowserPoolV2] 关闭所有浏览器实例")

        for instance in self.instances:
            await instance.close()

        if self.kdl_manager:
            await self.kdl_manager.close()

        if self.clash_manager:
            await self.clash_manager.close()

        if self.browser:
            await self.browser.close()

        if self.playwright:
            await self.playwright.stop()

        logger.info("[BrowserPoolV2] 浏览器池已关闭")

    def get_stats(self):
        """获取池状态"""
        available = sum(1 for i in self.instances if not i.is_busy)
        busy = sum(1 for i in self.instances if i.is_busy)

        stats = {
            "total_instances": len(self.instances),
            "available": available,
            "busy": busy,
            "use_fingerprint": self.use_fingerprint,
            "fingerprint_pool_size": self.fingerprint_pool_size if self.fingerprint_pool else 0
        }

        if self.kdl_manager:
            stats["kdl"] = self.kdl_manager.get_stats()

        return stats

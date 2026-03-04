"""浏览器池 - 管理多个并发浏览器实例（支持代理IP、Clash和KDL自动切换）"""
import asyncio
import logging
import os
from dotenv import load_dotenv
from pathlib import Path
from typing import Optional, List
from playwright.async_api import async_playwright, Browser, BrowserContext, Page
from .crypto_bridge import CryptoBridge

load_dotenv()

logger = logging.getLogger(__name__)

# Bright Data 代理配置
PROXY_CONFIG = {
    "server": "http://brd.superproxy.io:33335",
    "username": f"brd-customer-{os.environ.get('BRIGHTDATA_CUSTOMER_ID', '')}-zone-{os.environ.get('BRIGHTDATA_ZONE_NAME', '')}",
    "password": os.environ.get("BRIGHTDATA_ZONE_PASSWORD", "")
}

# IP检测API
IP_CHECK_URL = "https://geo.brdtest.com/welcome.txt?product=dc&method=native"

# Clash SOCKS5 代理配置
CLASH_PROXY_CONFIG = {
    "server": "socks5://127.0.0.1:7897"
}


class BrowserInstance:
    """单个浏览器实例封装"""

    def __init__(self, instance_id: int, save_dir: str = "./captured", use_proxy: bool = True,
                 clash_manager=None, use_clash: bool = False, auto_failover: bool = True,
                 enable_ip_check: bool = False, kdl_manager=None, use_kdl: bool = False):
        self.instance_id = instance_id
        self.save_dir = save_dir
        self.use_proxy = use_proxy
        self.use_clash = use_clash  # 使用 Clash 代理
        self.clash_manager = clash_manager  # Clash 管理器
        self.auto_failover = auto_failover  # 自动故障转移
        self.enable_ip_check = enable_ip_check  # 是否启用 IP 检测
        self.use_kdl = use_kdl  # 使用 KDL 代理
        self.kdl_manager = kdl_manager  # KDL 管理器
        self.context: Optional[BrowserContext] = None
        self.page: Optional[Page] = None
        self.bridge: Optional[CryptoBridge] = None
        self.is_busy = False
        self.error_count = 0  # 记录连续错误次数
        self.max_errors = 2   # 连续错误2次后标记为需要切换IP
        self.current_ip = None  # 当前IP地址
        self.current_clash_node = None  # 当前 Clash 节点
        self.current_kdl_proxy = None  # 当前 KDL 代理

        # 共享的缓冲区和导出器（在实例级别共享，不受page重置影响）
        self.product_buffer = []
        self.batch_size = 10

        # 初始化Excel导出器
        import sys
        sys.path.append(str(Path(__file__).parent.parent.parent))
        from export_data import NordstromExporter
        self.exporter = NordstromExporter(captured_dir=str(self.save_dir), output_dir="./output")
        self._proxy_config = None  # 存储代理配置，用于重建 context

    async def init(self, browser: Browser):
        """初始化浏览器上下文"""
        # 确定使用的代理配置
        proxy_config = None

        if self.use_kdl and self.kdl_manager:
            # KDL 代理
            kdl_proxy = await self.kdl_manager.get_proxy()
            if kdl_proxy:
                self.current_kdl_proxy = kdl_proxy
                proxy_config = {
                    "server": kdl_proxy.server,
                    "username": kdl_proxy.username,
                    "password": kdl_proxy.password
                }
        elif self.use_clash and self.clash_manager:
            proxy_config = CLASH_PROXY_CONFIG
            await self._select_best_clash_node()
        elif self.use_proxy:
            proxy_config = PROXY_CONFIG

        self.context = await browser.new_context(
            viewport={"width": 1920, "height": 1080},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            proxy=proxy_config
        )
        # 启动时清除所有数据，确保全新环境
        await self.reset_environment()

        # 检测当前IP（如果启用）
        if proxy_config and self.enable_ip_check:
            self.current_ip = await self.check_current_ip()
            if self.current_kdl_proxy:
                proxy_info = f" (KDL: {self.current_kdl_proxy.host})"
            elif self.current_clash_node:
                proxy_info = f" (节点: {self.current_clash_node})"
            else:
                proxy_info = ""
            logger.info(f"[Browser #{self.instance_id}] 初始化完成（代理IP: {self.current_ip}{proxy_info}）")
        elif proxy_config:
            if self.current_kdl_proxy:
                logger.info(f"[Browser #{self.instance_id}] 初始化完成（KDL代理: {self.current_kdl_proxy.host}）")
            elif self.use_clash:
                logger.info(f"[Browser #{self.instance_id}] 初始化完成（Clash代理，IP检测已禁用）")
            else:
                logger.info(f"[Browser #{self.instance_id}] 初始化完成（代理已配置，IP检测已禁用）")
        else:
            logger.info(f"[Browser #{self.instance_id}] 初始化完成（无代理）")

    async def check_current_ip(self) -> str:
        """检测当前IP地址"""
        try:
            page = await self.context.new_page()
            response = await page.goto(IP_CHECK_URL, timeout=60000)  # 增加到60秒
            text = await response.text()
            await page.close()

            # 解析IP（Bright Data返回格式: IP|COUNTRY|...）
            ip = text.split('|')[0] if text else "Unknown"
            return ip
        except Exception as e:
            logger.warning(f"[Browser #{self.instance_id}] IP检测失败: {e}")
            return "Unknown"

    async def switch_ip(self, browser: Browser):
        """切换IP（通过重新创建context或切换代理节点）"""
        if self.use_kdl and self.kdl_manager:
            return await self._switch_kdl_proxy(browser)
        elif self.use_clash and self.clash_manager:
            return await self._switch_clash_node()
        else:
            return await self._switch_bright_data_ip(browser)

    async def _switch_kdl_proxy(self, browser: Browser) -> str:
        """切换到另一个 KDL 代理"""
        logger.warning(f"[Browser #{self.instance_id}] 切换 KDL 代理...")

        if not self.kdl_manager:
            logger.error(f"[Browser #{self.instance_id}] KDL 管理器未初始化")
            return self.current_kdl_proxy.host if self.current_kdl_proxy else "Unknown"

        # 切换到下一个代理
        new_proxy = await self.kdl_manager.switch_proxy()
        if not new_proxy:
            logger.error(f"[Browser #{self.instance_id}] KDL 代理切换失败")
            return self.current_kdl_proxy.host if self.current_kdl_proxy else "Unknown"

        # 关闭旧的 context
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

        # 创建新的 context
        proxy_config = {
            "server": new_proxy.server,
            "username": new_proxy.username,
            "password": new_proxy.password
        }

        self.context = await browser.new_context(
            viewport={"width": 1920, "height": 1080},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            proxy=proxy_config
        )

        self.current_kdl_proxy = new_proxy
        self.error_count = 0

        logger.info(f"[Browser #{self.instance_id}] KDL 代理已切换: {new_proxy.host}:{new_proxy.port}")
        return f"{new_proxy.host}:{new_proxy.port}"

    async def _switch_clash_node(self) -> str:
        """切换到另一个 Clash 节点"""
        logger.warning(f"[Browser #{self.instance_id}] 切换 Clash 节点...")

        if not self.clash_manager:
            logger.error(f"[Browser #{self.instance_id}] Clash 管理器未初始化")
            return self.current_ip or "Unknown"

        # 记录当前节点失败
        if self.current_clash_node:
            await self.clash_manager.record_failure(self.current_clash_node)

        # 切换到最佳节点（排除当前节点）
        result = await self.clash_manager.test_and_switch(
            exclude=[self.current_clash_node] if self.current_clash_node else None
        )

        if result.get("success"):
            new_node = result.get("proxy", {}).get("name")
            self.current_clash_node = new_node

            # 记录成功
            if new_node:
                await self.clash_manager.record_success(new_node)

            # 重置错误计数
            self.error_count = 0

            logger.info(f"[Browser #{self.instance_id}] Clash 节点已切换: {new_node}")
            return new_node or "Unknown"
        else:
            logger.error(f"[Browser #{self.instance_id}] Clash 节点切换失败")
            return self.current_ip or "Unknown"

    async def _switch_bright_data_ip(self, browser: Browser):
        """切换 Bright Data 代理IP"""
        logger.warning(f"[Browser #{self.instance_id}] 切换 Bright Data IP...")

        # 关闭旧的 context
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

        # 创建新的 context（会自动获得新IP）
        self.context = await browser.new_context(
            viewport={"width": 1920, "height": 1080},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            proxy=PROXY_CONFIG if self.use_proxy else None
        )

        # 检测新IP
        self.current_ip = await self.check_current_ip()

        # 重置错误计数
        self.error_count = 0

        logger.info(f"[Browser #{self.instance_id}] IP已切换: {self.current_ip}")
        return self.current_ip

    async def _select_best_clash_node(self):
        """选择最佳的 Clash 节点"""
        if not self.clash_manager:
            return

        try:
            # 获取最佳节点
            best = await self.clash_manager.get_best_proxy()
            if best:
                # 切换到最佳节点
                success = await self.clash_manager.switch_proxy(best.name)
                if success:
                    self.current_clash_node = best.name
                    await self.clash_manager.record_success(best.name)
                    logger.info(f"[Browser #{self.instance_id}] 已选择最佳 Clash 节点: {best.name} (延迟: {best.latency}ms)")
                else:
                    logger.warning(f"[Browser #{self.instance_id}] 切换到最佳节点失败: {best.name}")
        except Exception as e:
            logger.error(f"[Browser #{self.instance_id}] 选择 Clash 节点失败: {e}")

    async def get_fresh_page(self) -> CryptoBridge:
        """获取一个全新的 page 和 bridge（确保完全隔离）"""
        # 关闭旧的 page（如果存在）
        if self.page and not self.page.is_closed():
            try:
                await self.page.close()
            except:
                pass

        # 创建新的 page
        self.page = await self.context.new_page()
        # 清除新 page 的存储
        await self.clear_page_storage()

        # 创建新的 CryptoBridge，但传递共享的缓冲区和导出器
        self.bridge = CryptoBridge(
            self.page,
            save_dir=self.save_dir,
            shared_buffer=self.product_buffer,
            shared_exporter=self.exporter,
            batch_size=self.batch_size
        )
        logger.debug(f"[Browser #{self.instance_id}] 创建新 page（存储已清除）")
        return self.bridge

    async def add_to_buffer(self, product_data: dict):
        """添加产品到共享缓冲区，并在达到批次大小时保存"""
        if not product_data:
            return

        self.product_buffer.append(product_data)
        buffer_size = len(self.product_buffer)

        # 每 batch_size 个产品触发一次Excel保存
        if buffer_size >= self.batch_size:
            print(f"\n[BATCH] [Browser #{self.instance_id}] 已收集 {buffer_size} 个产品，正在增量保存到Excel...")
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

                # 清空缓冲区
                self.product_buffer = []

            except Exception as e:
                logger.error(f"[BATCH] [Browser #{self.instance_id}] Excel保存失败: {e}")

    async def flush_buffer(self):
        """刷新缓冲区，保存剩余产品到Excel"""
        if self.product_buffer:
            print(f"\n[FLUSH] [Browser #{self.instance_id}] 保存剩余 {len(self.product_buffer)} 个产品到Excel...")
            try:
                count = self.exporter.append_products_to_excel(self.product_buffer)
                self.product_buffer = []
                print(f"[FLUSH] [Browser #{self.instance_id}] 保存完成! 追加了 {count} 个产品")
            except Exception as e:
                logger.error(f"[FLUSH] [Browser #{self.instance_id}] 保存失败: {e}")

    async def reset_environment(self):
        """完全重置浏览器环境（清除 cookies、权限）"""
        if self.context:
            # 清除 cookies
            await self.context.clear_cookies()
            # 清除权限
            await self.context.clear_permissions()
        logger.info(f"[Browser #{self.instance_id}] 环境已重置（cookies、权限已清除）")

    async def clear_page_storage(self):
        """清除当前 page 的存储（localStorage、sessionStorage、IndexedDB、缓存）
        注意：必须在 page 创建后调用
        """
        if self.page and not self.page.is_closed():
            try:
                # 清除 localStorage 和 sessionStorage
                await self.page.evaluate("""
                    () => {
                        localStorage.clear();
                        sessionStorage.clear();
                    }
                """)
                # 清除 IndexedDB 和缓存
                await self.page.evaluate("""
                    async () => {
                        // 清除 IndexedDB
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
                        // 清除缓存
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

    async def force_reset_context(self, browser: Browser):
        """强制重新创建 context（用于严重错误恢复）"""
        logger.warning(f"[Browser #{self.instance_id}] 强制重置 context")

        # 关闭旧的 context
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

        # 创建新的 context
        self.context = await browser.new_context(
            viewport={"width": 1920, "height": 1080},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        )

        # 重置错误计数
        self.error_count = 0
        logger.info(f"[Browser #{self.instance_id}] context 已重新创建")

    def record_success(self):
        """记录成功，重置错误计数"""
        self.error_count = 0

    def record_error(self):
        """记录错误，返回是否需要切换IP"""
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


class BrowserPool:
    """浏览器池 - 管理多个并发浏览器实例（支持KDL、Bright Data、Clash代理）"""

    def __init__(
        self,
        max_instances: int = 3,
        save_dir: str = "./captured",
        headless: bool = True,
        use_proxy: bool = True,
        use_clash: bool = False,
        use_kdl: bool = False,
        clash_api_url: str = None,
        clash_proxy_group: str = None,
        clash_socks_port: int = None,
        clash_auto_check_interval: int = 60,
        clash_auto_failover: bool = True,
        kdl_secret_id: str = None,
        kdl_signature: str = None,
        kdl_username: str = None,
        kdl_password: str = None,
        kdl_num: int = 1,
        kdl_auto_refresh: bool = True,
        kdl_refresh_interval: int = 300,
        enable_ip_check: bool = False
    ):
        self.max_instances = max_instances
        self.save_dir = save_dir
        self.headless = headless
        self.use_proxy = use_proxy
        self.use_clash = use_clash  # 使用 Clash 代理
        self.use_kdl = use_kdl  # 使用 KDL 代理
        self.clash_api_url = clash_api_url
        self.clash_proxy_group = clash_proxy_group
        self.clash_socks_port = clash_socks_port
        self.clash_auto_check_interval = clash_auto_check_interval
        self.clash_auto_failover = clash_auto_failover
        self.enable_ip_check = enable_ip_check  # 是否启用 IP 检测

        # KDL 配置
        self.kdl_secret_id = kdl_secret_id
        self.kdl_signature = kdl_signature
        self.kdl_username = kdl_username
        self.kdl_password = kdl_password
        self.kdl_num = kdl_num
        self.kdl_auto_refresh = kdl_auto_refresh
        self.kdl_refresh_interval = kdl_refresh_interval

        self.playwright = None
        self.browser: Optional[Browser] = None
        self.clash_manager = None  # Clash 管理器
        self.kdl_manager = None  # KDL 管理器
        self.instances: List[BrowserInstance] = []
        self.lock = asyncio.Lock()
        self.semaphore = asyncio.Semaphore(max_instances)

    async def start(self):
        """启动浏览器池"""
        logger.info(f"[BrowserPool] 启动浏览器池，实例数: {self.max_instances}")

        # 启动 KDL 管理器
        if self.use_kdl:
            logger.info("[BrowserPool] 启动 KDL 代理管理器...")
            from .kdl_proxy import KDLProxyManager

            self.kdl_manager = KDLProxyManager(
                secret_id=self.kdl_secret_id,
                signature=self.kdl_signature,
                username=self.kdl_username,
                password=self.kdl_password,
                num=self.kdl_num,
                auto_refresh=self.kdl_auto_refresh,
                refresh_interval=self.kdl_refresh_interval
            )
            await self.kdl_manager.start()

            # 显示 KDL 代理状态
            stats = self.kdl_manager.get_stats()
            logger.info(f"[BrowserPool] KDL 代理数: {stats['total_proxies']}")
        # 启动 Clash 管理器
        elif self.use_clash:
            logger.info("[BrowserPool] 启动 Clash 代理管理器...")
            from .clash_proxy import ClashProxyManager

            self.clash_manager = ClashProxyManager(
                api_url=self.clash_api_url,
                proxy_group=self.clash_proxy_group,
                socks_port=self.clash_socks_port,
                auto_check_interval=self.clash_auto_check_interval
            )
            await self.clash_manager.start()

            # 显示 Clash 代理状态
            stats = self.clash_manager.get_stats()
            logger.info(f"[BrowserPool] Clash API: {stats['api_url']}")
            logger.info(f"[BrowserPool] Clash 组: {stats['proxy_group']}")
            logger.info(f"[BrowserPool] Clash 节点数: {stats['total_proxies']}")
        elif self.use_proxy:
            logger.info("[BrowserPool] 使用 Bright Data 代理")
        else:
            logger.info("[BrowserPool] 无代理")

        self.playwright = await async_playwright().start()

        # 确定启动时的代理配置（避免认证弹窗）
        launch_proxy_config = None
        if self.use_kdl and self.kdl_manager:
            kdl_proxy = self.kdl_manager._current_proxies[0] if self.kdl_manager._current_proxies else None
            if kdl_proxy:
                launch_proxy_config = {
                    "server": kdl_proxy.server,
                    "username": kdl_proxy.username,
                    "password": kdl_proxy.password
                }
        elif self.use_clash:
            launch_proxy_config = {"server": f"socks5://127.0.0.1:{self.clash_socks_port}"}
        elif self.use_proxy:
            launch_proxy_config = {
                "server": "http://brd.superproxy.io:33335",
                "username": f"brd-customer-{os.environ.get('BRIGHTDATA_CUSTOMER_ID', '')}-zone-{os.environ.get('BRIGHTDATA_ZONE_NAME', '')}",
                "password": os.environ.get("BRIGHTDATA_ZONE_PASSWORD", "")
            }

        self.browser = await self.playwright.chromium.launch(
            headless=self.headless,
            proxy=launch_proxy_config
        )

        # 创建多个浏览器实例
        for i in range(self.max_instances):
            instance = BrowserInstance(
                i + 1,
                save_dir=self.save_dir,
                use_proxy=self.use_proxy and not (self.use_clash or self.use_kdl),  # KDL/Clash 模式下不使用 Bright Data
                clash_manager=self.clash_manager,
                use_clash=self.use_clash,
                auto_failover=self.clash_auto_failover,
                enable_ip_check=self.enable_ip_check,
                kdl_manager=self.kdl_manager,
                use_kdl=self.use_kdl
            )
            await instance.init(self.browser)
            self.instances.append(instance)

        logger.info(f"[BrowserPool] 浏览器池启动完成，共 {len(self.instances)} 个实例")

    async def acquire(self) -> BrowserInstance:
        """获取一个可用的浏览器实例"""
        await self.semaphore.acquire()

        # 等待获取锁
        async with self.lock:
            # 查找空闲实例
            while True:
                for instance in self.instances:
                    if not instance.is_busy:
                        instance.is_busy = True
                        logger.debug(f"[BrowserPool] 分配实例 #{instance.instance_id}")
                        return instance
                # 如果没有空闲实例，等待一小段时间
                await asyncio.sleep(0.1)

    async def release(self, instance: BrowserInstance):
        """释放浏览器实例"""
        instance.is_busy = False
        self.semaphore.release()
        logger.debug(f"[BrowserPool] 释放实例 #{instance.instance_id}")

    async def close_all(self):
        """关闭所有浏览器实例"""
        logger.info("[BrowserPool] 关闭所有浏览器实例")
        for instance in self.instances:
            await instance.close()

        # 关闭 KDL 管理器
        if self.kdl_manager:
            logger.info("[BrowserPool] 关闭 KDL 代理管理器")
            await self.kdl_manager.close()

        # 关闭 Clash 管理器
        if self.clash_manager:
            logger.info("[BrowserPool] 关闭 Clash 代理管理器")
            await self.clash_manager.close()

        if self.browser:
            await self.browser.close()

        if self.playwright:
            await self.playwright.stop()

        logger.info("[BrowserPool] 浏览器池已关闭")

    def get_stats(self):
        """获取池状态"""
        available = sum(1 for i in self.instances if not i.is_busy)
        busy = sum(1 for i in self.instances if i.is_busy)
        return {
            "total_instances": len(self.instances),
            "available": available,
            "busy": busy
        }

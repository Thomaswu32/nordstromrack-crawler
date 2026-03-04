"""快代理(KDL) 代理管理模块 - 自动提取和切换代理IP

使用方法:
    from nordstromrack.rpc.kdl_proxy import KDLProxyManager

    manager = KDLProxyManager()
    await manager.start()

    # 获取代理
    proxy_config = await manager.get_proxy()

    # 切换代理
    new_proxy = await manager.switch_proxy()

    await manager.close()
"""
import asyncio
import aiohttp
import logging
import os
import random
from dotenv import load_dotenv
from typing import Optional, Dict, List
from datetime import datetime
from dataclasses import dataclass
import re

load_dotenv()

logger = logging.getLogger(__name__)


@dataclass
class KDLProxy:
    """快代理信息"""
    host: str
    port: int
    username: str
    password: str

    @property
    def proxy_url(self) -> str:
        """返回完整的代理 URL"""
        return f"http://{self.username}:{self.password}@{self.host}:{self.port}"

    @property
    def proxy_dict(self) -> dict:
        """返回 requests/aiohttp 使用的代理字典"""
        return {
            "http": self.proxy_url,
            "https": self.proxy_url
        }

    @property
    def server(self) -> str:
        """返回服务器地址（用于 Playwright）"""
        return f"{self.host}:{self.port}"

    def to_dict(self) -> dict:
        return {
            "host": self.host,
            "port": self.port,
            "username": self.username,
            "password": self.password,
            "server": self.server
        }


class KDLProxyManager:
    """快代理管理器 - 自动提取和切换代理"""

    # KDL API 配置
    API_URL = "https://dps.kdlapi.com/api/getdps/"
    SECRET_ID = os.environ.get("KDL_SECRET_ID", "")
    SIGNATURE = os.environ.get("KDL_SIGNATURE", "")
    USERNAME = os.environ.get("KDL_USERNAME", "")
    PASSWORD = os.environ.get("KDL_PASSWORD", "")

    # 提取配置
    DEFAULT_NUM = 1  # 每次提取数量
    FORMAT = "json"
    SEP = 1  # 分隔符
    F_AUTH = 1  # 包含鉴权信息
    GENERATE_TYPE = 1  # 返回格式

    def __init__(
        self,
        secret_id: str = None,
        signature: str = None,
        username: str = None,
        password: str = None,
        num: int = 1,
        auto_refresh: bool = True,
        refresh_interval: int = 300
    ):
        """
        初始化快代理管理器

        Args:
            secret_id: KDL Secret ID
            signature: KDL 签名
            username: 代理用户名
            password: 代理密码
            num: 每次提取的代理数量
            auto_refresh: 是否自动刷新代理
            refresh_interval: 刷新间隔（秒）
        """
        self.secret_id = secret_id or self.SECRET_ID
        self.signature = signature or self.SIGNATURE
        self.username = username or self.USERNAME
        self.password = password or self.PASSWORD
        self.num = num
        self.auto_refresh = auto_refresh
        self.refresh_interval = refresh_interval

        # 状态
        self._session: Optional[aiohttp.ClientSession] = None
        self._current_proxies: List[KDLProxy] = []
        self._current_index = 0
        self._running = False
        self._refresh_task: Optional[asyncio.Task] = None
        self._last_refresh: Optional[datetime] = None

    async def start(self):
        """启动代理管理器"""
        if self._running:
            return

        self._session = aiohttp.ClientSession()

        # 初始提取代理
        await self._fetch_proxies()

        # 启动自动刷新任务
        if self.auto_refresh:
            self._refresh_task = asyncio.create_task(self._auto_refresh_loop())

        self._running = True
        logger.info(f"[KDL] 代理管理器已启动 (代理数: {len(self._current_proxies)})")

    async def close(self):
        """关闭代理管理器"""
        self._running = False

        if self._refresh_task:
            self._refresh_task.cancel()
            try:
                await self._refresh_task
            except asyncio.CancelledError:
                pass

        if self._session:
            await self._session.close()

        logger.info("[KDL] 代理管理器已关闭")

    async def _fetch_proxies(self) -> bool:
        """从 KDL API 提取代理"""
        try:
            # 构建 API URL
            params = {
                "secret_id": self.secret_id,
                "signature": self.signature,
                "num": self.num,
                "format": self.FORMAT,
                "sep": self.SEP,
                "f_auth": self.F_AUTH,
                "generateType": self.GENERATE_TYPE
            }

            logger.info(f"[KDL] 正在提取代理...")

            async with self._session.get(
                self.API_URL,
                params=params,
                timeout=aiohttp.ClientTimeout(total=30)
            ) as resp:
                if resp.status != 200:
                    logger.error(f"[KDL] API 请求失败: {resp.status}")
                    return False

                data = await resp.json()

                if data.get("code") != 0:
                    error_msg = data.get("msg", "Unknown error")
                    logger.error(f"[KDL] API 返回错误: {error_msg}")
                    return False

                # 解析代理列表
                proxy_list = data.get("data", {}).get("proxy_list", [])
                proxies = []

                for proxy_str in proxy_list:
                    # 格式: host:port:username:password
                    parts = proxy_str.split(":")
                    if len(parts) >= 4:
                        proxy = KDLProxy(
                            host=parts[0],
                            port=int(parts[1]),
                            username=parts[2],
                            password=parts[3]
                        )
                        proxies.append(proxy)

                if proxies:
                    self._current_proxies = proxies
                    self._current_index = 0
                    self._last_refresh = datetime.now()
                    logger.info(f"[KDL] 成功提取 {len(proxies)} 个代理")
                    return True
                else:
                    logger.warning("[KDL] 未提取到代理")
                    return False

        except Exception as e:
            logger.error(f"[KDL] 提取代理失败: {e}")
            return False

    async def get_proxy(self) -> Optional[KDLProxy]:
        """获取当前代理"""
        if not self._current_proxies:
            # 如果没有代理，尝试提取
            success = await self._fetch_proxies()
            if not success:
                return None

        # 轮询返回代理
        if self._current_proxies:
            proxy = self._current_proxies[self._current_index]
            logger.debug(f"[KDL] 使用代理: {proxy.host}:{proxy.port}")
            return proxy

        return None

    async def switch_proxy(self) -> Optional[KDLProxy]:
        """切换到下一个代理"""
        if not self._current_proxies:
            await self._fetch_proxies()

        if self._current_proxies:
            self._current_index = (self._current_index + 1) % len(self._current_proxies)
            proxy = self._current_proxies[self._current_index]
            logger.info(f"[KDL] 切换到代理: {proxy.host}:{proxy.port}")
            return proxy

        return None

    async def refresh_proxies(self) -> bool:
        """手动刷新代理列表"""
        logger.info("[KDL] 手动刷新代理列表...")
        return await self._fetch_proxies()

    async def _auto_refresh_loop(self):
        """自动刷新循环"""
        while self._running:
            try:
                await asyncio.sleep(self.refresh_interval)

                if not self._running:
                    break

                logger.debug(f"[KDL] 执行定期刷新...")
                await self._fetch_proxies()

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[KDL] 自动刷新异常: {e}")

    def get_current_proxy_dict(self) -> Optional[dict]:
        """获取当前代理的字典格式（用于 requests/aiohttp）"""
        if self._current_proxies:
            proxy = self._current_proxies[self._current_index]
            return proxy.proxy_dict
        return None

    def get_stats(self) -> dict:
        """获取统计信息"""
        return {
            "total_proxies": len(self._current_proxies),
            "current_index": self._current_index,
            "last_refresh": self._last_refresh.isoformat() if self._last_refresh else None,
            "auto_refresh": self.auto_refresh,
            "refresh_interval": self.refresh_interval
        }


# 便捷函数
async def get_kdl_proxy() -> Optional[str]:
    """获取 KDL 代理的便捷函数"""
    manager = KDLProxyManager()
    await manager.start()
    proxy = await manager.get_proxy()
    await manager.close()
    return proxy.proxy_url if proxy else None


# 上下文管理器
class AsyncKDLProxyManager:
    """异步上下文管理器版本"""

    def __init__(self, *args, **kwargs):
        self._manager = KDLProxyManager(*args, **kwargs)

    async def __aenter__(self):
        await self._manager.start()
        return self._manager

    async def __aexit__(self, *args):
        await self._manager.close()


# 测试代码
if __name__ == "__main__":
    async def main():
        print("=" * 60)
        print("KDL 代理管理器测试")
        print("=" * 60)

        async with AsyncKDLProxyManager() as manager:
            # 获取代理
            print("\n[1] 获取代理...")
            proxy = await manager.get_proxy()
            if proxy:
                print(f"代理地址: {proxy.host}:{proxy.port}")
                print(f"代理URL: {proxy.proxy_url}")
                print(f"代理字典: {proxy.proxy_dict}")

            # 切换代理
            print("\n[2] 切换代理...")
            new_proxy = await manager.switch_proxy()
            if new_proxy:
                print(f"新代理: {new_proxy.host}:{new_proxy.port}")

            # 统计信息
            print("\n[3] 统计信息...")
            stats = manager.get_stats()
            print(f"总代理数: {stats['total_proxies']}")
            print(f"当前索引: {stats['current_index']}")

    asyncio.run(main())

"""快代理(KDL) 代理管理模块 v2 - 支持Token认证和自动刷新

使用方法:
    from nordstromrack.rpc.kdl_proxy_v2 import KDLProxyManagerV2

    manager = KDLProxyManagerV2(
        secret_id="your_secret_id",
        secret_key="your_secret_key"  # 使用 secret_key 而不是 signature
    )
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
from datetime import datetime, timedelta
from dataclasses import dataclass
import hashlib
import hmac
import time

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


class KDLTokenManager:
    """KDL Token 管理器 - 自动获取和刷新 Token"""

    # KDL API 配置
    TOKEN_API_URL = "https://dps.kdlapi.com/api/get_secret_token/"
    PROXY_API_URL = "https://dps.kdlapi.com/api/getdps/"

    def __init__(
        self,
        secret_id: str,
        secret_key: str,
        token_validity: int = 600  # Token有效期（秒），默认10分钟
    ):
        """
        初始化 Token 管理器

        Args:
            secret_id: KDL Secret ID
            secret_key: KDL Secret Key（用于签名）
            token_validity: Token有效期（秒）
        """
        self.secret_id = secret_id
        self.secret_key = secret_key
        self.token_validity = token_validity

        # 状态
        self._session: Optional[aiohttp.ClientSession] = None
        self._current_token: Optional[str] = None
        self._token_expiry: Optional[datetime] = None
        self._running = False
        self._refresh_task: Optional[asyncio.Task] = None

    async def start(self):
        """启动 Token 管理器"""
        if self._running:
            return

        self._session = aiohttp.ClientSession()

        # 初始获取 Token
        await self._fetch_token()

        # 启动自动刷新任务（提前5分钟刷新）
        refresh_interval = max(60, self.token_validity - 300)
        self._refresh_task = asyncio.create_task(self._auto_refresh_loop(refresh_interval))

        self._running = True
        logger.info(f"[KDL-Token] Token 管理器已启动 (有效期: {self.token_validity}s)")

    async def close(self):
        """关闭 Token 管理器"""
        self._running = False

        if self._refresh_task:
            self._refresh_task.cancel()
            try:
                await self._refresh_task
            except asyncio.CancelledError:
                pass

        if self._session:
            await self._session.close()

        logger.info("[KDL-Token] Token 管理器已关闭")

    async def _fetch_token(self) -> bool:
        """获取新的 Token"""
        try:
            # 计算签名
            timestamp = str(int(time.time()))
            sign_str = f"{self.secret_id}{self.secret_key}{timestamp}"
            signature = hashlib.md5(sign_str.encode()).hexdigest()

            # 构建 API URL
            params = {
                "secret_id": self.secret_id,
                "signature": signature,
                "timestamp": timestamp
            }

            logger.info("[KDL-Token] 正在获取新 Token...")

            async with self._session.get(
                self.TOKEN_API_URL,
                params=params,
                timeout=aiohttp.ClientTimeout(total=30)
            ) as resp:
                if resp.status != 200:
                    logger.error(f"[KDL-Token] API 请求失败: {resp.status}")
                    return False

                data = await resp.json()

                if data.get("code") != 0:
                    error_msg = data.get("msg", "Unknown error")
                    logger.error(f"[KDL-Token] API 返回错误: {error_msg}")
                    return False

                # 获取 Token
                token = data.get("data", {}).get("token")
                if token:
                    self._current_token = token
                    self._token_expiry = datetime.now() + timedelta(seconds=self.token_validity)
                    logger.info(f"[KDL-Token] 成功获取 Token (有效期至: {self._token_expiry.strftime('%H:%M:%S')})")
                    return True
                else:
                    logger.error("[KDL-Token] 未获取到 Token")
                    return False

        except Exception as e:
            logger.error(f"[KDL-Token] 获取 Token 失败: {e}")
            return False

    async def get_token(self) -> Optional[str]:
        """获取当前 Token"""
        if not self._current_token:
            await self._fetch_token()

        # 检查 Token 是否即将过期（提前2分钟刷新）
        if self._token_expiry and datetime.now() >= self._token_expiry - timedelta(minutes=2):
            logger.info("[KDL-Token] Token 即将过期，自动刷新...")
            await self._fetch_token()

        return self._current_token

    async def _auto_refresh_loop(self, interval: int):
        """自动刷新循环"""
        while self._running:
            try:
                await asyncio.sleep(interval)

                if not self._running:
                    break

                logger.debug(f"[KDL-Token] 执行定期刷新...")
                await self._fetch_token()

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[KDL-Token] 自动刷新异常: {e}")

    def get_stats(self) -> dict:
        """获取统计信息"""
        return {
            "has_token": self._current_token is not None,
            "token_expiry": self._token_expiry.isoformat() if self._token_expiry else None,
            "token_validity": self.token_validity
        }


class KDLProxyManagerV2:
    """快代理管理器 v2 - 使用 Token 认证"""

    # 私密代理 API 配置
    API_URL = "https://dps.kdlapi.com/api/getdps/"

    def __init__(
        self,
        secret_id: str,
        secret_key: str,
        num: int = 1,
        auto_refresh: bool = True,
        refresh_interval: int = 300,
        token_validity: int = 600,
        format_type: str = "json",
        sep: int = 1,
        f_auth: int = 1,
        pt: int = 1,  # 协议类型: 1=http
        # 可选参数
        area: str = None,  # 区域
        ip_protocol: str = None,  # IP协议类型: ipv4, ipv6
        detail: str = None,  # 是否显示详细信息
        # 私密代理特有参数
        scene: str = None,  # 场景类型
        time_valid: int = None,  # 有效时长
        ):
        """
        初始化快代理管理器 v2

        Args:
            secret_id: KDL Secret ID（订单密钥）
            secret_key: KDL Secret Key（订单密钥）
            num: 每次提取的代理数量
            auto_refresh: 是否自动刷新代理
            refresh_interval: 刷新间隔（秒）
            token_validity: Token有效期（秒）
        """
        self.secret_id = secret_id
        self.secret_key = secret_key
        self.num = num
        self.auto_refresh = auto_refresh
        self.refresh_interval = refresh_interval

        # Token 管理器
        self.token_manager = KDLTokenManager(secret_id, secret_key, token_validity)

        # 其他参数
        self.format_type = format_type
        self.sep = sep
        self.f_auth = f_auth
        self.pt = pt
        self.area = area
        self.ip_protocol = ip_protocol
        self.detail = detail
        self.scene = scene
        self.time_valid = time_valid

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

        # 启动 Token 管理器
        await self.token_manager.start()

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

        # 关闭 Token 管理器
        await self.token_manager.close()

        logger.info("[KDL] 代理管理器已关闭")

    async def _fetch_proxies(self) -> bool:
        """从 KDL API 提取代理"""
        try:
            # 获取 Token
            token = await self.token_manager.get_token()
            if not token:
                logger.error("[KDL] 无法获取 Token")
                return False

            # 构建 API URL
            params = {
                "secret_id": self.secret_id,
                "signature": token,  # 使用 Token 作为签名
                "num": self.num,
                "format": self.format_type,
                "sep": self.sep,
                "f_auth": self.f_auth,
                "pt": self.pt
            }

            # 可选参数
            if self.area:
                params["area"] = self.area
            if self.ip_protocol:
                params["ip_protocol"] = self.ip_protocol
            if self.detail:
                params["detail"] = self.detail
            if self.scene:
                params["scene"] = self.scene
            if self.time_valid:
                params["time_valid"] = self.time_valid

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
                    for p in proxies:
                        logger.debug(f"  - {p.host}:{p.port}")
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
        stats = {
            "total_proxies": len(self._current_proxies),
            "current_index": self._current_index,
            "last_refresh": self._last_refresh.isoformat() if self._last_refresh else None,
            "auto_refresh": self.auto_refresh,
            "refresh_interval": self.refresh_interval
        }
        # 添加 Token 状态
        stats["token"] = self.token_manager.get_stats()
        return stats


# 便捷函数
async def get_kdl_proxy_v2(secret_id: str, secret_key: str) -> Optional[str]:
    """获取 KDL 代理的便捷函数"""
    manager = KDLProxyManagerV2(secret_id=secret_id, secret_key=secret_key)
    await manager.start()
    proxy = await manager.get_proxy()
    await manager.close()
    return proxy.proxy_url if proxy else None


# 上下文管理器
class AsyncKDLProxyManagerV2:
    """异步上下文管理器版本"""

    def __init__(self, *args, **kwargs):
        self._manager = KDLProxyManagerV2(*args, **kwargs)

    async def __aenter__(self):
        await self._manager.start()
        return self._manager

    async def __aexit__(self, *args):
        await self._manager.close()


# 测试代码
if __name__ == "__main__":
    async def main():
        print("=" * 60)
        print("KDL 代理管理器 v2 测试")
        print("=" * 60)

        # 使用您提供的凭证
        SECRET_ID = os.environ.get("KDL_SECRET_ID", "")
        SECRET_KEY = os.environ.get("KDL_SECRET_KEY", "")

        async with AsyncKDLProxyManagerV2(
            secret_id=SECRET_ID,
            secret_key=SECRET_KEY,
            num=3,  # 提取3个代理
            auto_refresh=True,
            refresh_interval=300,
            token_validity=600
        ) as manager:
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
            print(f"Token状态: {stats['token']}")

    asyncio.run(main())

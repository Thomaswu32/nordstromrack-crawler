"""Clash 代理管理模块 - 自动选择低延迟节点，故障自动切换

使用方法:
    from nordstromrack.rpc.clash_proxy import ClashProxyManager

    manager = ClashProxyManager()
    await manager.start()

    # 获取最佳节点
    best_proxy = await manager.get_best_proxy()

    # 测试节点并自动切换
    result = await manager.test_and_switch()

    await manager.close()

配置:
    在 nordstromrack/config.py 或环境变量中配置:
    - CLASH_API_URL: Clash API 地址 (默认: http://127.0.0.1:9090)
    - CLASH_PROXY_GROUP: 代理组名称 (默认: PROXY)
    - CLASH_SOCKS_PORT: SOCKS5 代理端口 (默认: 7897)
"""
import asyncio
import aiohttp
import logging
from typing import Optional, List, Dict, Any
from datetime import datetime, timedelta
from dataclasses import dataclass, field
from enum import Enum
import socket

logger = logging.getLogger(__name__)


class ProxyType(Enum):
    """代理类型"""
    SHADOWSOCKS = "Shadowsocks"
    VMess = "VMess"
    VLESS = "VLESS"
    TROJAN = "Trojan"
    SNELL = "Snell"
    SOCKS5 = "Socks5"
    HTTP = "Http"
    UNKNOWN = "Unknown"


@dataclass
class ProxyNode:
    """代理节点信息"""
    name: str
    type: ProxyType
    latency: Optional[int] = None  # 延迟（毫秒）
    alive: bool = True
    last_check: Optional[datetime] = None
    fail_count: int = 0
    success_count: int = 0

    @property
    def total_count(self) -> int:
        return self.fail_count + self.success_count

    @property
    def success_rate(self) -> float:
        if self.total_count == 0:
            return 1.0
        return self.success_count / self.total_count

    @property
    def score(self) -> float:
        """综合评分 (0-100), 用于节点排序"""
        # 延迟权重 60%, 成功率权重 40%
        latency_score = max(0, 100 - (self.latency or 1000) / 10)
        success_score = self.success_rate * 100
        return latency_score * 0.6 + success_score * 0.4

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "type": self.type.value,
            "latency": self.latency,
            "alive": self.alive,
            "last_check": self.last_check.isoformat() if self.last_check else None,
            "fail_count": self.fail_count,
            "success_count": self.success_count,
            "success_rate": f"{self.success_rate:.1%}",
            "score": f"{self.score:.1f}"
        }


@dataclass
class HealthCheckResult:
    """健康检查结果"""
    success: bool
    latency: Optional[int] = None
    error: Optional[str] = None


class ClashProxyManager:
    """Clash 代理管理器 - 自动选择和切换节点"""

    # 默认配置
    DEFAULT_API_URL = "http://127.0.0.1:9090"
    DEFAULT_PROXY_GROUP = "PROXY"
    DEFAULT_SOCKS_PORT = 7897

    # 健康检查配置
    CHECK_TIMEOUT = 10  # 秒
    MAX_LATENCY = 3000  # 最大可接受延迟 (毫秒)
    UNHEALTHY_THRESHOLD = 3  # 连续失败多少次标记为不健康

    # 测试 URL
    TEST_URLS = [
        "https://www.google.com",
        "https://www.youtube.com",
        "https://www.github.com",
    ]

    def __init__(
        self,
        api_url: str = None,
        proxy_group: str = None,
        socks_port: int = None,
        auto_check_interval: int = 60
    ):
        """
        初始化 Clash 代理管理器

        Args:
            api_url: Clash API 地址
            proxy_group: 代理组名称
            socks_port: SOCKS5 代理端口
            auto_check_interval: 自动健康检查间隔（秒）
        """
        # 尝试从配置导入
        try:
            from nordstromrack.config import default_config
            self.api_url = api_url or getattr(default_config, 'clash_api_url', self.DEFAULT_API_URL)
            self.proxy_group = proxy_group or getattr(default_config, 'clash_proxy_group', self.DEFAULT_PROXY_GROUP)
            self.socks_port = socks_port or getattr(default_config, 'clash_socks_port', self.DEFAULT_SOCKS_PORT)
        except ImportError:
            self.api_url = api_url or self.DEFAULT_API_URL
            self.proxy_group = proxy_group or self.DEFAULT_PROXY_GROUP
            self.socks_port = socks_port or self.DEFAULT_SOCKS_PORT

        self.auto_check_interval = auto_check_interval

        # 状态
        self._session: Optional[aiohttp.ClientSession] = None
        self._proxies: Dict[str, ProxyNode] = {}
        self._current_proxy: Optional[str] = None
        self._group_proxies: List[str] = []
        self._running = False
        self._check_task: Optional[asyncio.Task] = None

    async def start(self):
        """启动代理管理器"""
        if self._running:
            return

        self._session = aiohttp.ClientSession()

        # 获取初始代理列表
        await self._fetch_proxies()

        # 启动健康检查任务
        if self.auto_check_interval > 0:
            self._check_task = asyncio.create_task(self._auto_check_loop())

        self._running = True
        logger.info(f"[Clash] 代理管理器已启动 (API: {self.api_url}, 组: {self.proxy_group})")

    async def close(self):
        """关闭代理管理器"""
        self._running = False

        if self._check_task:
            self._check_task.cancel()
            try:
                await self._check_task
            except asyncio.CancelledError:
                pass

        if self._session:
            await self._session.close()

        logger.info("[Clash] 代理管理器已关闭")

    async def _request(self, method: str, path: str, **kwargs) -> Any:
        """发送请求到 Clash API"""
        url = f"{self.api_url}{path}"

        try:
            async with self._session.request(method, url, **kwargs) as resp:
                if resp.status == 200:
                    return await resp.json()
                else:
                    text = await resp.text()
                    logger.error(f"[Clash] API 请求失败: {resp.status} - {text}")
                    return None
        except Exception as e:
            logger.error(f"[Clash] API 请求异常: {e}")
            return None

    async def _fetch_proxies(self) -> bool:
        """从 Clash 获取代理列表"""
        data = await self._request("GET", "/proxies")

        if not data:
            return False

        # 获取当前使用的代理
        self._current_proxy = data.get(self.proxy_group, {}).get("now")

        # 获取代理组中的所有节点
        group_data = data.get(self.proxy_group, {})
        all_data = data.get("proxies", {})
        self._group_proxies = group_data.get("all", [])

        # 解析节点信息
        for name in self._group_proxies:
            proxy_data = all_data.get(name, {})
            proxy_type = proxy_data.get("type", "UNKNOWN")

            try:
                proxy_type_enum = ProxyType(proxy_type.capitalize())
            except (ValueError, AttributeError):
                proxy_type_enum = ProxyType.UNKNOWN

            # 获取历史延迟信息
            history = proxy_data.get("history", [])
            latency = None
            if history:
                # 获取最新的延迟记录
                for record in reversed(history):
                    if record.get("type") == "HealthCheck":
                        latency = record.get("delay")
                        break

            # 更新或创建节点
            if name in self._proxies:
                self._proxies[name].latency = latency
            else:
                self._proxies[name] = ProxyNode(
                    name=name,
                    type=proxy_type_enum,
                    latency=latency,
                    last_check=datetime.now()
                )

        logger.info(f"[Clash] 已加载 {len(self._group_proxies)} 个代理节点, 当前: {self._current_proxy}")
        return True

    async def get_current_proxy(self) -> Optional[str]:
        """获取当前使用的代理节点"""
        if not self._current_proxy:
            await self._fetch_proxies()
        return self._current_proxy

    async def get_proxy_list(self) -> List[ProxyNode]:
        """获取所有代理节点列表"""
        if not self._proxies:
            await self._fetch_proxies()
        return list(self._proxies.values())

    async def get_best_proxy(self, exclude: List[str] = None) -> Optional[ProxyNode]:
        """获取最佳代理节点（根据延迟和成功率）"""
        proxies = await self.get_proxy_list()

        # 过滤排除的节点
        if exclude:
            proxies = [p for p in proxies if p.name not in exclude]

        # 过滤不健康的节点
        healthy_proxies = [p for p in proxies if p.alive]

        if not healthy_proxies:
            logger.warning("[Clash] 没有健康的代理节点")
            return None

        # 按评分排序，返回最佳节点
        best = max(healthy_proxies, key=lambda p: p.score)

        logger.info(f"[Clash] 最佳节点: {best.name} (延迟: {best.latency}ms, 评分: {best.score:.1f})")
        return best

    async def switch_proxy(self, proxy_name: str) -> bool:
        """切换到指定代理节点"""
        logger.info(f"[Clash] 切换到节点: {proxy_name}")

        payload = {"name": proxy_name}
        result = await self._request("PUT", f"/proxies/{self.proxy_group}", json=payload)

        if result is not None:
            self._current_proxy = proxy_name
            logger.info(f"[Clash] 成功切换到: {proxy_name}")
            return True
        else:
            logger.error(f"[Clash] 切换失败: {proxy_name}")
            return False

    async def health_check(self, proxy_name: str) -> HealthCheckResult:
        """检查单个节点的健康状态"""
        # 方法1: 通过 Clash API 获取延迟
        await self._fetch_proxies()
        proxy = self._proxies.get(proxy_name)

        if proxy and proxy.latency is not None:
            return HealthCheckResult(success=True, latency=proxy.latency)

        # 方法2: 直接测试连接
        return await self._direct_health_check()

    async def _direct_health_check(self) -> HealthCheckResult:
        """直接测试代理连接"""
        proxy_url = f"socks5://127.0.0.1:{self.socks_port}"

        start_time = datetime.now()

        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    "https://www.google.com",
                    proxy=proxy_url,
                    timeout=aiohttp.ClientTimeout(total=self.CHECK_TIMEOUT)
                ) as resp:
                    latency = int((datetime.now() - start_time).total_seconds() * 1000)

                    if resp.status == 200:
                        return HealthCheckResult(success=True, latency=latency)
                    else:
                        return HealthCheckResult(
                            success=False,
                            error=f"HTTP {resp.status}"
                        )
        except asyncio.TimeoutError:
            return HealthCheckResult(success=False, error="超时")
        except Exception as e:
            return HealthCheckResult(success=False, error=str(e))

    async def test_and_switch(self, exclude: List[str] = None) -> Dict[str, Any]:
        """测试所有节点并自动切换到最佳节点

        Returns:
            包含切换结果的字典
        """
        logger.info("[Clash] 开始测试所有节点...")

        # 刷新代理列表
        await self._fetch_proxies()

        # 获取最佳节点
        best = await self.get_best_proxy(exclude=exclude)

        if not best:
            return {
                "success": False,
                "error": "没有可用的代理节点"
            }

        # 如果已经是最佳节点，不需要切换
        current = await self.get_current_proxy()
        if current == best.name:
            return {
                "success": True,
                "action": "already_best",
                "proxy": best.to_dict()
            }

        # 切换到最佳节点
        switched = await self.switch_proxy(best.name)

        return {
            "success": switched,
            "action": "switched" if switched else "switch_failed",
            "proxy": best.to_dict()
        }

    async def record_failure(self, proxy_name: str = None):
        """记录节点失败"""
        name = proxy_name or await self.get_current_proxy()

        if name and name in self._proxies:
            proxy = self._proxies[name]
            proxy.fail_count += 1

            if proxy.fail_count >= self.UNHEALTHY_THRESHOLD:
                proxy.alive = False
                logger.warning(f"[Clash] 节点 {name} 被标记为不健康 (失败次数: {proxy.fail_count})")

    async def record_success(self, proxy_name: str = None):
        """记录节点成功"""
        name = proxy_name or await self.get_current_proxy()

        if name and name in self._proxies:
            proxy = self._proxies[name]
            proxy.success_count += 1

            # 如果之前不健康，现在恢复了
            if not proxy.alive:
                proxy.alive = True
                proxy.fail_count = 0
                logger.info(f"[Clash] 节点 {name} 已恢复健康")

    async def auto_failover(self) -> bool:
        """自动故障转移 - 切换到其他健康节点"""
        current = await self.get_current_proxy()

        if current:
            # 记录当前节点失败
            await self.record_failure(current)

            # 切换到其他节点
            result = await self.test_and_switch(exclude=[current])

            return result.get("success", False)

        return False

    async def _auto_check_loop(self):
        """自动健康检查循环"""
        while self._running:
            try:
                await asyncio.sleep(self.auto_check_interval)

                if not self._running:
                    break

                logger.debug("[Clash] 执行定期健康检查...")
                await self._fetch_proxies()

                # 检查当前节点是否健康
                current = await self.get_current_proxy()
                if current:
                    proxy = self._proxies.get(current)
                    if proxy and not proxy.alive:
                        logger.warning(f"[Clash] 当前节点 {current} 不健康，自动切换...")
                        await self.auto_failover()

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[Clash] 健康检查异常: {e}")

    def get_stats(self) -> dict:
        """获取统计信息"""
        return {
            "api_url": self.api_url,
            "proxy_group": self.proxy_group,
            "socks_port": self.socks_port,
            "current_proxy": self._current_proxy,
            "total_proxies": len(self._proxies),
            "healthy_proxies": sum(1 for p in self._proxies.values() if p.alive),
            "proxies": [p.to_dict() for p in sorted(self._proxies.values(), key=lambda x: -x.score)]
        }


# 上下文管理器支持
class AsyncClashProxyManager:
    """异步上下文管理器版本"""

    def __init__(self, *args, **kwargs):
        self._manager = ClashProxyManager(*args, **kwargs)

    async def __aenter__(self):
        await self._manager.start()
        return self._manager

    async def __aexit__(self, *args):
        await self._manager.close()


# 便捷函数
async def get_best_proxy_with_fallback(
    api_url: str = None,
    proxy_group: str = None
) -> Optional[str]:
    """获取最佳代理节点的便捷函数"""
    async with AsyncClashProxyManager(api_url=api_url, proxy_group=proxy_group) as manager:
        best = await manager.get_best_proxy()
        if best:
            await manager.switch_proxy(best.name)
            return best.name
        return None


# 测试代码
if __name__ == "__main__":
    async def main():
        print("=" * 60)
        print("Clash 代理管理器测试")
        print("=" * 60)

        async with AsyncClashProxyManager() as manager:
            # 获取所有节点
            print("\n[1] 获取代理列表...")
            proxies = await manager.get_proxy_list()
            print(f"共 {len(proxies)} 个节点:")

            for p in proxies[:10]:
                print(f"  - {p.name} ({p.type.value}) - 延迟: {p.latency}ms")

            # 获取最佳节点
            print("\n[2] 获取最佳节点...")
            best = await manager.get_best_proxy()
            if best:
                print(f"最佳节点: {best.name}")
                print(f"  延迟: {best.latency}ms")
                print(f"  评分: {best.score:.1f}")

            # 测试并切换
            print("\n[3] 测试并切换...")
            result = await manager.test_and_switch()
            print(f"结果: {result}")

            # 健康检查
            print("\n[4] 健康检查...")
            health = await manager.health_check(best.name if best else "")
            print(f"健康状态: {health}")

            # 统计信息
            print("\n[5] 统计信息...")
            stats = manager.get_stats()
            print(f"当前节点: {stats['current_proxy']}")
            print(f"健康节点: {stats['healthy_proxies']}/{stats['total_proxies']}")

    asyncio.run(main())

"""
Bright Data 代理管理器
使用Bright Data的Datacenter代理网络

代理格式：
- 主机: brd.superproxy.io
- 端口: 33335
- 用户名: brd-customer-<customer_id>-zone-<zone_name>
- 密码: <zone_password>
"""

import asyncio
import aiohttp
import os
from dotenv import load_dotenv
from typing import Optional, Dict, Any
from dataclasses import dataclass
import logging

load_dotenv()

logger = logging.getLogger(__name__)


@dataclass
class BrightDataConfig:
    """Bright Data代理配置"""
    host: str = "brd.superproxy.io"
    port: int = 33335
    customer_id: str = ""
    zone_name: str = ""
    zone_password: str = ""

    @property
    def username(self) -> str:
        """生成代理用户名"""
        return f"brd-customer-{self.customer_id}-zone-{self.zone_name}"

    @property
    def proxy_url(self) -> str:
        """生成代理URL"""
        return f"http://{self.username}:{self.zone_password}@{self.host}:{self.port}"

    def to_playwright_proxy(self) -> Dict[str, str]:
        """转换为Playwright代理格式"""
        return {
            "server": f"http://{self.host}:{self.port}",
            "username": self.username,
            "password": self.zone_password
        }


class BrightDataProxyManager:
    """
    Bright Data代理管理器

    特点：
    - 简单的HTTP代理认证
    - 无需Token管理（相比KDL）
    - 支持会话控制
    - 支持IP地理定位
    """

    def __init__(
        self,
        customer_id: str,
        zone_name: str,
        zone_password: str,
        host: str = "brd.superproxy.io",
        port: int = 33335
    ):
        """
        初始化Bright Data代理管理器

        Args:
            customer_id: Bright Data客户ID
            zone_name: 代理区域名称（如：datacenter_proxy1）
            zone_password: 区域密码
            host: 代理主机（默认：brd.superproxy.io）
            port: 代理端口（默认：33335）
        """
        self.config = BrightDataConfig(
            host=host,
            port=port,
            customer_id=customer_id,
            zone_name=zone_name,
            zone_password=zone_password
        )
        self._test_result: Optional[bool] = None

    def get_playwright_proxy(self, **kwargs) -> Dict[str, Any]:
        """
        获取Playwright代理配置

        Args:
            **kwargs: 额外的代理配置选项
                - country: 国家代码（如：us, cn, uk）
                - city: 城市名称
                - session: 会话ID（保持同一IP）

        Returns:
            Playwright代理配置字典
        """
        proxy_config = self.config.to_playwright_proxy()

        # Bright Data支持通过用户名传递额外参数
        if kwargs:
            extra_params = []
            if 'country' in kwargs:
                extra_params.append(f"-country-{kwargs['country']}")
            if 'city' in kwargs:
                extra_params.append(f"-city-{kwargs['city'].replace(' ', '_')}")
            if 'session' in kwargs:
                extra_params.append(f"-session-{kwargs['session']}")

            if extra_params:
                base_username = proxy_config['username']
                proxy_config['username'] = base_username + ''.join(extra_params)

        return proxy_config

    def get_proxy_url(self, **kwargs) -> str:
        """
        获取代理URL（用于requests等库）

        Args:
            **kwargs: 额外的代理配置选项

        Returns:
            完整的代理URL
        """
        proxy_config = self.get_playwright_proxy(**kwargs)
        return (
            f"http://{proxy_config['username']}:"
            f"{proxy_config['password']}@"
            f"{self.config.host}:{self.config.port}"
        )

    async def test_proxy(self) -> bool:
        """
        测试代理连接

        Returns:
            代理是否可用
        """
        test_url = "https://geo.brdtest.com/welcome.txt?product=dc&method=native"

        try:
            proxy_url = self.get_proxy_url()

            async with aiohttp.ClientSession() as session:
                async with session.get(
                    test_url,
                    proxy=proxy_url,
                    timeout=aiohttp.ClientTimeout(total=30)
                ) as response:
                    if response.status == 200:
                        content = await response.text()
                        logger.info(f"Bright Data代理测试成功: {content[:100]}")
                        self._test_result = True
                        return True
                    else:
                        logger.error(f"Bright Data代理测试失败: HTTP {response.status}")
                        self._test_result = False
                        return False

        except asyncio.TimeoutError:
            logger.error("Bright Data代理测试超时")
            self._test_result = False
            return False
        except Exception as e:
            logger.error(f"Bright Data代理测试错误: {e}")
            self._test_result = False
            return False

    def get_proxy_info(self) -> Dict[str, Any]:
        """
        获取代理信息

        Returns:
            代理信息字典
        """
        return {
            "provider": "Bright Data",
            "type": "Data Center Proxy",
            "host": self.config.host,
            "port": self.config.port,
            "customer_id": self.config.customer_id,
            "zone": self.config.zone_name,
            "test_result": self._test_result
        }


# 用于与browser_pool_v2兼容的接口
class BrightDataProxyAdapter:
    """
    Bright Data代理适配器
    提供与KDL代理v2兼容的接口
    """

    def __init__(
        self,
        customer_id: str,
        zone_name: str,
        zone_password: str,
        host: str = "brd.superproxy.io",
        port: int = 33335
    ):
        self.manager = BrightDataProxyManager(
            customer_id=customer_id,
            zone_name=zone_name,
            zone_password=zone_password,
            host=host,
            port=port
        )

    def get_proxy_config(self, **kwargs) -> Dict[str, Any]:
        """
        获取代理配置（兼容接口）

        Args:
            **kwargs: 额外的代理配置选项

        Returns:
            代理配置字典
        """
        return self.manager.get_playwright_proxy(**kwargs)

    async def test(self) -> bool:
        """测试代理连接"""
        return await self.manager.test_proxy()

    def get_info(self) -> Dict[str, Any]:
        """获取代理信息"""
        return self.manager.get_proxy_info()


# 便捷函数
async def create_brightdata_proxy(
    customer_id: str,
    zone_name: str,
    zone_password: str
) -> BrightDataProxyAdapter:
    """
    创建并测试Bright Data代理

    Args:
        customer_id: Bright Data客户ID
        zone_name: 代理区域名称
        zone_password: 区域密码

    Returns:
        Bright Data代理适配器
    """
    proxy = BrightDataProxyAdapter(
        customer_id=customer_id,
        zone_name=zone_name,
        zone_password=zone_password
    )

    # 测试代理
    if await proxy.test():
        logger.info("Bright Data代理初始化成功")
    else:
        logger.warning("Bright Data代理初始化测试失败，但将继续使用")

    return proxy


if __name__ == "__main__":
    # 测试代码
    async def main():
        # 示例配置
        proxy = await create_brightdata_proxy(
            customer_id=os.environ.get("BRIGHTDATA_CUSTOMER_ID", ""),
            zone_name=os.environ.get("BRIGHTDATA_ZONE_NAME", ""),
            zone_password=os.environ.get("BRIGHTDATA_ZONE_PASSWORD", "")
        )

        # 获取代理配置
        config = proxy.get_proxy_config()
        print(f"代理配置: {config}")

        # 获取代理信息
        info = proxy.get_info()
        print(f"代理信息: {info}")

        # 带会话的代理配置
        session_config = proxy.get_proxy_config(session="my_session_1")
        print(f"会话代理配置: {session_config}")

    asyncio.run(main())

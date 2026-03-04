"""配置模块"""
from dataclasses import dataclass
from typing import Optional


@dataclass
class Config:
    """爬虫配置"""
    headless: bool = True
    timeout: int = 30000
    pool_size: int = 2
    base_url: str = "https://www.nordstromrack.com"

    # Clash 代理配置
    use_clash_proxy: bool = False  # 是否启用 Clash 代理
    clash_api_url: str = "http://127.0.0.1:9090"  # Clash API 地址
    clash_proxy_group: str = "PROXY"  # 代理组名称
    clash_socks_port: int = 7897  # SOCKS5 代理端口
    clash_auto_check_interval: int = 60  # 自动健康检查间隔（秒）
    clash_auto_failover: bool = True  # 是否启用自动故障转移


default_config = Config()

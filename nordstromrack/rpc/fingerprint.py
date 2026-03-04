"""浏览器指纹随机化模块 - 用于避免反爬检测

提供多种浏览器指纹随机化策略：
1. User-Agent 随机化
2. 屏幕分辨率随机化
3. 时区随机化
4. 语言随机化
5. WebGL 指纹随机化
6. Canvas 指纹随机化
7. 音频上下文随机化
8. 权限随机化

使用方法:
    from nordstromrack.rpc.fingerprint import FingerprintManager

    fingerprint = FingerprintManager()
    context_config = fingerprint.get_random_context_config()
    browser_context = await browser.new_context(**context_config)

    # 注入反检测脚本
    page = await context.new_page()
    await fingerprint.add_stealth_scripts(page)
"""
import random
from typing import Dict, List, Optional
from datetime import datetime
import logging

logger = logging.getLogger(__name__)


class FingerprintManager:
    """浏览器指纹管理器"""

    # 常见的 User-Agent 列表（Chrome、Firefox、Edge、Safari）
    USER_AGENTS = [
        # Chrome on Windows
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Windows NT 11.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        # Firefox on Windows
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:121.0) Gecko/20100101 Firefox/121.0",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:120.0) Gecko/20100101 Firefox/120.0",
        # Edge on Windows
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36 Edg/120.0.0.0",
        # Safari on macOS
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.1 Safari/605.1.15",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_1) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.1 Safari/605.1.15",
        # Chrome on macOS
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        # Chrome on Linux
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    ]

    # 常见的屏幕分辨率
    SCREEN_SIZES = [
        {"width": 1920, "height": 1080},
        {"width": 1366, "height": 768},
        {"width": 1536, "height": 864},
        {"width": 1440, "height": 900},
        {"width": 2560, "height": 1440},
        {"width": 1280, "height": 720},
        {"width": 1600, "height": 900},
    ]

    # 常见的语言设置
    LANGUAGES = [
        "en-US",
        "en-GB",
        "en-CA",
        "en-AU",
        "en-NZ",
    ]

    # 常见的时区
    TIMEZONES = [
        "America/New_York",
        "America/Los_Angeles",
        "America/Chicago",
        "America/Phoenix",
        "America/Denver",
        "Europe/London",
        "Europe/Paris",
        "Europe/Berlin",
        "Asia/Tokyo",
    ]

    # 常见的地理位置
    GEOLOCATIONS = [
        {"latitude": 40.7128, "longitude": -74.0060},  # New York
        {"latitude": 34.0522, "longitude": -118.2437},  # Los Angeles
        {"latitude": 41.8781, "longitude": -87.6298},  # Chicago
        {"latitude": 33.4484, "longitude": -112.0740},  # Phoenix
        {"latitude": 51.5074, "longitude": -0.1278},    # London
        {"latitude": 48.8566, "longitude": 2.3522},     # Paris
    ]

    # 常见的权限
    PERMISSIONS = [
        "geolocation",
        "notifications",
    ]

    # 颜色深度
    COLOR_SCHEMES = ["light", "dark"]

    def __init__(self, seed: Optional[int] = None):
        """
        初始化指纹管理器

        Args:
            seed: 随机种子（用于可重复的指纹）
        """
        if seed is not None:
            random.seed(seed)
        self._current_user_agent = None
        self._current_screen_size = None

    def get_random_user_agent(self) -> str:
        """获取随机 User-Agent"""
        self._current_user_agent = random.choice(self.USER_AGENTS)
        return self._current_user_agent

    def get_random_screen_size(self) -> Dict[str, int]:
        """获取随机屏幕尺寸"""
        self._current_screen_size = random.choice(self.SCREEN_SIZES)
        return self._current_screen_size.copy()

    def get_random_language(self) -> str:
        """获取随机语言"""
        return random.choice(self.LANGUAGES)

    def get_random_timezone(self) -> str:
        """获取随机时区"""
        return random.choice(self.TIMEZONES)

    def get_random_geolocation(self) -> Dict[str, float]:
        """获取随机地理位置"""
        geo = random.choice(self.GEOLOCATIONS)
        return geo.copy()

    def get_random_locale(self) -> str:
        """获取随机区域设置"""
        return random.choice(self.LANGUAGES)

    def get_random_color_scheme(self) -> str:
        """获取随机颜色方案"""
        return random.choice(self.COLOR_SCHEMES)

    def get_random_context_config(self) -> Dict:
        """
        获取随机化的浏览器上下文配置

        Returns:
            可用于 browser.new_context() 的配置字典
        """
        screen_size = self.get_random_screen_size()
        user_agent = self.get_random_user_agent()
        locale = self.get_random_locale()

        # 根据语言选择合适的时区
        timezone = self.get_random_timezone()

        config = {
            "viewport": screen_size,
            "user_agent": user_agent,
            "locale": locale,
            "timezone_id": timezone,
            "color_scheme": self.get_random_color_scheme(),
            # 权限
            "permissions": self.PERMISSIONS,
            # 设备参数
            "device_scale_factor": 1.0,
            "has_touch": False,
            "is_mobile": False,
        }

        logger.debug(f"[Fingerprint] 生成随机配置:")
        logger.debug(f"  User-Agent: {user_agent[:50]}...")
        logger.debug(f"  屏幕尺寸: {screen_size}")
        logger.debug(f"  语言: {locale}")
        logger.debug(f"  时区: {timezone}")

        return config

    def get_stealth_scripts(self) -> List[str]:
        """
        获取反检测脚本列表

        Returns:
            需要注入的 JavaScript 脚本列表
        """
        scripts = []

        # 1. 伪装 navigator.webdriver
        scripts.append("""
            () => {
                Object.defineProperty(navigator, 'webdriver', {
                    get: () => undefined
                });
            }
        """)

        # 2. 伪装 chrome 对象
        scripts.append("""
            () => {
                window.chrome = {
                    runtime: {}
                };
            }
        """)

        # 3. 伪装 permissions
        scripts.append("""
            () => {
                const originalQuery = window.navigator.permissions.query;
                window.navigator.permissions.query = (parameters) => (
                    parameters.name === 'notifications' ?
                        Promise.resolve({ state: Notification.permission }) :
                        originalQuery(parameters)
                );
            }
        """)

        # 4. 伪装 plugins
        scripts.append("""
            () => {
                Object.defineProperty(navigator, 'plugins', {
                    get: () => [1, 2, 3, 4, 5]
                });
            }
        """)

        # 5. 伪装 languages
        scripts.append("""
            () => {
                Object.defineProperty(navigator, 'languages', {
                    get: () => ['en-US', 'en']
                });
            }
        """)

        # 6. 添加 WebGL 噪声
        scripts.append("""
            () => {
                const getParameter = WebGLRenderingContext.prototype.getParameter;
                WebGLRenderingContext.prototype.getParameter = function(parameter) {
                    if (parameter === 37445) {
                        return 'Intel Inc.';
                    }
                    if (parameter === 37446) {
                        return 'Intel Iris OpenGL Engine';
                    }
                    return getParameter.call(this, parameter);
                };
            }
        """)

        # 7. Canvas 指纹随机化（添加噪声）
        scripts.append("""
            () => {
                const originalToDataURL = HTMLCanvasElement.prototype.toDataURL;
                HTMLCanvasElement.prototype.toDataURL = function(type) {
                    const context = this.getContext('2d');
                    if (context) {
                        const imageData = context.getImageData(0, 0, this.width, this.height);
                        for (let i = 0; i < imageData.data.length; i += 4) {
                            imageData.data[i] = Math.min(255, imageData.data[i] + Math.random() * 2 - 1);
                            imageData.data[i + 1] = Math.min(255, imageData.data[i + 1] + Math.random() * 2 - 1);
                            imageData.data[i + 2] = Math.min(255, imageData.data[i + 2] + Math.random() * 2 - 1);
                        }
                        context.putImageData(imageData, 0, 0);
                    }
                    return originalToDataURL.apply(this, arguments);
                };
            }
        """)

        # 8. 伪装 navigator.platform
        scripts.append("""
            () => {
                Object.defineProperty(navigator, 'platform', {
                    get: () => 'Win32'
                });
            }
        """)

        # 9. 伪装 hardwareConcurrency
        scripts.append("""
            () => {
                Object.defineProperty(navigator, 'hardwareConcurrency', {
                    get: () => 8
                });
            }
        """)

        # 10. 伪装 deviceMemory
        scripts.append("""
            () => {
                Object.defineProperty(navigator, 'deviceMemory', {
                    get: () => 8
                });
            }
        """)

        # 11. 伪装 connection
        scripts.append("""
            () => {
                navigator.connection = {
                    effectiveType: '4g',
                    rtt: 50,
                    downlink: 10
                };
            }
        """)

        return scripts

    async def add_stealth_scripts(self, page):
        """
        向页面添加反检测脚本

        Args:
            page: Playwright Page 对象
        """
        scripts = self.get_stealth_scripts()

        for i, script in enumerate(scripts, 1):
            try:
                await page.add_init_script(script)
                logger.debug(f"[Fingerprint] 注入反检测脚本 {i}/{len(scripts)}")
            except Exception as e:
                logger.warning(f"[Fingerprint] 注入脚本 {i} 失败: {e}")

        logger.info(f"[Fingerprint] 已注入 {len(scripts)} 个反检测脚本")

    def generate_session_id(self) -> str:
        """生成唯一的会话 ID"""
        import uuid
        return str(uuid.uuid4())

    def get_fingerprint_summary(self) -> Dict:
        """获取当前指纹摘要"""
        return {
            "user_agent": self._current_user_agent,
            "screen_size": self._current_screen_size,
            "timestamp": datetime.now().isoformat()
        }


class FingerprintPool:
    """指纹池 - 管理多个预定义的指纹配置"""

    def __init__(self, size: int = 10):
        """
        初始化指纹池

        Args:
            size: 池大小
        """
        self.size = size
        self.fingerprints = []
        self.current_index = 0

        # 预生成指纹
        for _ in range(size):
            manager = FingerprintManager()
            config = manager.get_random_context_config()
            self.fingerprints.append({
                "config": config,
                "manager": manager
            })

        logger.info(f"[FingerprintPool] 已生成 {size} 个预定义指纹")

    def get_next_fingerprint(self) -> Dict:
        """获取下一个指纹配置"""
        fingerprint = self.fingerprints[self.current_index]
        self.current_index = (self.current_index + 1) % self.size
        return fingerprint["config"].copy()

    def get_random_fingerprint(self) -> Dict:
        """获取随机指纹配置"""
        return random.choice(self.fingerprints)["config"].copy()

    def get_fingerprint_manager(self, index: int) -> FingerprintManager:
        """获取指定索引的指纹管理器"""
        return self.fingerprints[index % self.size]["manager"]


# 便捷函数
def get_random_context_config() -> Dict:
    """获取随机浏览器上下文配置的便捷函数"""
    manager = FingerprintManager()
    return manager.get_random_context_config()


# 测试代码
if __name__ == "__main__":
    print("=" * 60)
    print("浏览器指纹管理器测试")
    print("=" * 60)

    # 测试单个指纹
    print("\n[1] 生成单个随机指纹:")
    manager = FingerprintManager()
    config = manager.get_random_context_config()
    print(f"配置: {config}")

    # 测试指纹池
    print("\n[2] 生成指纹池:")
    pool = FingerprintPool(size=5)
    for i in range(3):
        fp = pool.get_next_fingerprint()
        print(f"指纹 {i+1}: 屏幕={fp['viewport']}, 语言={fp['locale']}")

    # 测试反检测脚本
    print("\n[3] 生成反检测脚本:")
    scripts = manager.get_stealth_scripts()
    print(f"生成了 {len(scripts)} 个反检测脚本")

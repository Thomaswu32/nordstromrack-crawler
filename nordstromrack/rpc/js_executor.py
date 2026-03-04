"""JS执行器 - 在浏览器环境执行网站的加密函数"""
from playwright.async_api import Page
import logging

logger = logging.getLogger(__name__)


class JSExecutor:
    """JS代码执行器"""

    def __init__(self, page: Page):
        self.page = page

    async def execute(self, js_code: str):
        """执行JS代码"""
        try:
            result = await self.page.evaluate(js_code)
            return result
        except Exception as e:
            logger.error(f"JS执行失败: {e}")
            return None

    async def get_crypto_tokens(self) -> dict:
        """提取所有加密Token"""
        tokens = await self.execute("""
            (() => {
                const result = {};
                for (let i = 0; i < localStorage.length; i++) {
                    const key = localStorage.key(i);
                    result['ls_' + key] = localStorage.getItem(key);
                }
                return result;
            })()
        """)
        return tokens or {}

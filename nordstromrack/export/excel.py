"""Excel导出模块"""
from openpyxl import Workbook


class ExcelExporter:
    """导出商品数据到Excel"""

    def export(self, products, filename: str):
        """导出商品列表到Excel文件"""
        wb = Workbook()
        ws = wb.active
        headers = ["商品ID", "标题", "品牌", "价格"]
        ws.append(headers)
        for p in products:
            ws.append([
                getattr(p, "product_id", ""),
                getattr(p, "title", ""),
                getattr(p, "brand", ""),
                getattr(p, "markdown_price", "")
            ])
        wb.save(filename)
        return filename

"""数据模型定义"""
from dataclasses import dataclass, field
from typing import Optional, List
from datetime import datetime


@dataclass
class ProductData:
    """商品数据模型（24个字段）"""
    product_id: str = ""
    image: Optional[str] = None
    image_url: str = ""
    title: str = ""
    brand: str = ""
    original_price: str = ""
    markdown_price: str = ""
    percent_off: str = ""
    average_rating: float = 0.0
    total_reviews: int = 0
    viewing_count: int = 0
    badges: List[str] = field(default_factory=list)
    placement: str = ""
    source_pdp_id: str = ""
    category: str = ""
    source_category: str = ""
    product_url: str = ""
    timestamp: Optional[datetime] = None
    description: str = ""
    features: List[str] = field(default_factory=list)
    size_detail: str = ""
    available_sizes: List[str] = field(default_factory=list)

    def to_dict(self):
        """转换为字典"""
        return {
            "product_id": self.product_id,
            "title": self.title,
            "brand": self.brand,
            "markdown_price": self.markdown_price,
            "original_price": self.original_price,
            "description": self.description,
        }

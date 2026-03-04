"""Nordstrom Rack 爬虫库"""
from nordstromrack.models.schemas import ProductData
from nordstromrack.config import Config, default_config

__version__ = "2.0.0"
__all__ = ["ProductData", "Config", "default_config"]

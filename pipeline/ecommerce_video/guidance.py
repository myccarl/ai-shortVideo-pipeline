"""Explicit action text. Only the legacy commerce flow supplies shopping defaults."""
from __future__ import annotations

import re
import unicodedata
from typing import Literal

Mode = Literal["commerce", "local_store", "none"]
CART = "点击下方小黄车"
_SHOPPING = re.compile(r"小黄车|购物车|商品橱窗|点(?:击)?下方|下单|点击购买|商品链接|购物链接|[↓↘↙⬇👇→↑←]|shoppingcart|addtocart", re.I)


def shopping_prompt(text: str) -> bool:
    return bool(_SHOPPING.search("".join(unicodedata.normalize("NFKC", text).split())))


def action_text(mode: Mode, text: str, *, overlay: bool = False) -> str:
    text = text.strip()
    if mode == "commerce":
        return (text or CART) + (" ↓" if overlay else "")
    if mode == "none":
        return ""
    if mode != "local_store":
        raise ValueError("未知引导方式")
    if shopping_prompt(text):
        raise ValueError("到店模式请去掉购物引导和方向箭头")
    return text

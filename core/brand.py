"""品牌唯一来源：名字只在这里定义一次，页面、封面、成品全部取用同一份。

优先级：环境变量 XRS_BRAND_NAME > 数据库 settings.brand_name > 默认值。
改名后不需要改任何页面或代码，所有新成品自动用新名字；
已完成的作品会在服务启动时按品牌签名自动重新合成。
"""
import os

DEFAULT_NAME = "小人书坊"
SIGNATURE_VERSION = "v1"


def name():
    v = os.environ.get("XRS_BRAND_NAME", "").strip()
    if v:
        return v
    try:
        from core import store

        row = store.row("SELECT value FROM settings WHERE key='brand_name'")
        if row and (row["value"] or "").strip():
            return row["value"].strip()
    except Exception:
        pass
    return DEFAULT_NAME


def main_part():
    n = name()
    return n[:-1] if len(n) > 1 else n


def last_part():
    n = name()
    return n[-1:] if len(n) > 1 else ""


def signature():
    """名字变了签名就变，用来判断是否需要重合成已有成品。"""
    return f"{name()}|{SIGNATURE_VERSION}"

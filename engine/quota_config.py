# -*- coding: utf-8 -*-
"""额度服务配置：换服务器/分享码时只改这里。"""

QUOTA_SERVICE = {
    "base_url": "https://migaogl-quota.app.workbuddy.host",
    "sharecode": "CCPURTXUDS",
    "paths": {"checkin": "/api/checkin", "health": "/health",
              "version": "/api/version", "key": "/api/key"},
}


def checkin_url(cfg=None):
    c = cfg or QUOTA_SERVICE
    return "{}{}?sharecode={}".format(
        c["base_url"].rstrip("/"), c["paths"]["checkin"], c["sharecode"])


def version_url(cfg=None):
    c = cfg or QUOTA_SERVICE
    return "{}{}?sharecode={}".format(
        c["base_url"].rstrip("/"), c["paths"]["version"], c["sharecode"])


def key_url(cfg=None):
    c = cfg or QUOTA_SERVICE
    return "{}{}?sharecode={}".format(
        c["base_url"].rstrip("/"), c["paths"]["key"], c["sharecode"])


def health_url(cfg=None):
    c = cfg or QUOTA_SERVICE
    return "{}{}?sharecode={}".format(
        c["base_url"].rstrip("/"), c["paths"]["health"], c["sharecode"])

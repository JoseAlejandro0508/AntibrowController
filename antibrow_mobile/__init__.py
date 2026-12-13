"""antibrow_mobile — identidades moviles coherentes sobre el kernel de AntiBrow.

    from antibrow_mobile import MobileAntiBrow

    mobile = MobileAntiBrow(proxy="http://user:pass@host:port", ua_mode="webview")
    browser = mobile.new_session()
    page = browser.new_page()
    page.goto("https://example.com")
    browser.close()

Dependencias: ``antibrow`` (PyPI) + stdlib. Cero acoplamiento al entorno.
"""

from .devices import (
    ANDROID_DEVICES,
    COUNTRY_REGIONAL_DATA,
    FB_APP_VERSIONS,
    FakeDevice,
    GPU_FAMILIES,
    space_summary,
)
from .engine import MobileAntiBrow

__version__ = "1.0.0"

__all__ = [
    "MobileAntiBrow",
    "FakeDevice",
    "ANDROID_DEVICES",
    "GPU_FAMILIES",
    "COUNTRY_REGIONAL_DATA",
    "FB_APP_VERSIONS",
    "space_summary",
]

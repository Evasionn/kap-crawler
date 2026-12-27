# pylint: disable=unused-import
# pylint: disable=import-outside-toplevel
# pylint: disable=redefined-outer-name

__version__ = "0.1.0"
__all__ = ["Crawler", "KapApiError", "__version__"]


def __getattr__(name):
    # PEP-562: Lazy loaded attributes on python modules
    if name == "Crawler":
        from kap.crawler import Crawler

        return Crawler
    if name == "KapApiError":
        from kap.crawler import KapApiError

        return KapApiError

    raise AttributeError(f"module {__name__} has no attribute {name}")


# static checker hack
STATIC_CHECKER_HACK = False
if STATIC_CHECKER_HACK:
    from kap.crawler import Crawler

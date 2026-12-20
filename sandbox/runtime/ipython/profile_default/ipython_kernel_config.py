c = get_config()  # noqa: F821
c.HistoryManager.enabled = False
c.InlineBackend.figure_formats = {"png"}
c.InlineBackend.rc = {"figure.dpi": 110, "savefig.bbox": "tight"}

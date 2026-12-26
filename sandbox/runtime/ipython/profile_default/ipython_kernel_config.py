c = get_config()  # noqa: F821
c.HistoryManager.enabled = False
c.InlineBackend.figure_formats = {"png"}
c.InlineBackend.rc = {"figure.dpi": 200, "savefig.bbox": "tight"}

"""Report serializers (layer L1, pure): produce bytes from a Report; writing files is done by
adapters.fs.

``json_report``, ``csv_report``, ``diff``, ``sarif`` (with ``sarif_validate``), ``bib_exports``,
``suggestions`` and ``html_report`` each turn a Report into the bytes of one export format.
"""
